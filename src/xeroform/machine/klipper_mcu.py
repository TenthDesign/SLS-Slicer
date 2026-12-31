"""Tenth's host talking to STOCK Klipper firmware on the BTT Octopus: dictionary, codec, link, clocks and adapter.

What this is for: the Octopus runs Klipper's own MCU firmware, unmodified (it is mature and handles the STM32F446,
TMC2209 UART, ADC range checks and output time limits). Klipper's host program (klippy), Moonraker and printer.cfg
macros are NOT used. This module is the part of Tenth's host that replaces klippy's link to the board, the same way
SLS4All's C# host does (it ships only Klipper's MCU firmware and speaks its protocol itself).

Nothing in this file has talked to a real board. Every test runs against a data dictionary written by hand from
Klipper's documented formats and against a small fake board in the tests. A real board can differ; the connect
checks below exist so that a difference stops the connection instead of moving a motor wrongly.

Pieces, bottom up:

``KlipperDictionary``
    The board's own data dictionary: zlib-compressed JSON read in chunks with ``identify offset=%u count=%c``
    (Protocol.html: "The identify_response response id is 0, the identify command id is 1"). Holds the command and
    response formats with their ids, enumerations (pin names, shutdown strings), constants (``CLOCK_FREQ``,
    ``MCU``, ``ADC_MAX``, ``PWM_MAX``, ``RESERVE_PINS_*``), ``version``, ``build_versions``, ``app`` and, on recent
    builds, ``kconfig`` (the build's saved ``make menuconfig`` choices). ``encode`` / ``decode`` are driven entirely
    by those formats, using ``protocol.encode_vlq`` / ``decode_vlq``. Types: ``%u %i %hu %hi %c`` are VLQ integers,
    ``%s %.*s %*s`` are a VLQ length then raw bytes (Protocol.html, "Variable length strings").
``IdentifyReader``
    Requests 40-byte chunks from offset 0 and stops on an empty chunk, which is how Klipper's host reads it
    (klippy/serialhdl.py); the firmware clips the last chunk and answers an offset past the end with no data.
``KlipperHostLink``
    The block layer as Klipper's FIRMWARE expects it, which is not ``protocol.Link`` (that one is Tenth-to-Tenth and
    reliable both ways). Here only host->board blocks are reliable. The board acks every good block with an empty
    block whose sequence is the next one it expects, naks a bad or out-of-order block the same way, and every block
    it sends carries that same "next expected" number (Protocol.html, "Message flow"). Board->host messages are never
    resent, so callers retry requests themselves. At start the host does not know the board's sequence; it learns it
    from an ack to an empty probe and confirms it with a second probe before it sends anything real.
``ClockWidener`` / ``ClockEstimator``
    The board's clock is 32 bits (wraps every 23.86 s at 180 MHz). Clocks are widened to 64 bits near a known 64-bit
    clock (Code_Overview.html: "no message from the mcu is ever more than 2^31 clock ticks in the future or past").
    The estimator fits ``clock = c0 + f * (t - t0)`` to ``get_clock`` samples by weighted least squares (recent and
    fast round trips weigh more, outliers are dropped). It is Tenth's own method, not a port of clocksync.py; it
    also checks the measured frequency against ``CLOCK_FREQ`` (a wrong crystal setting shows up here).
``Requirements`` / ``check_dictionary``
    Every assumption about the firmware, written down: each command and response format this host uses (with the
    known variants between Klipper versions), the constants and enumerations, and the soft checks on version and
    build settings. Connecting is refused if any hard check fails.
``MotionLayout`` / ``KlipperMotionAdapter``
    Maps Tenth's MOTION messages (``motion.Plan.messages()``, ``thermal.HeaterChannel`` configs) to the board's real
    Klipper commands with its ids, builds the configuration (``allocate_oids``, ``config_stepper`` with the Octopus
    pins from ``job/boards.py``, ``config_endstop`` + ``config_trsync``, ``config_analog_in`` + ``query_analog_in``
    with the ADC window from ``Thermistor.adc_window``, outputs with ``max_duration``, TMC2209 UART setup,
    ``finalize_config`` with a CRC) and turns the board's responses back into MOTION responses.
``MotionBoardSession``
    Runs the whole connect: link sync, identify, checks, uptime, config (or confirms an earlier one by CRC), clock
    sync, ADC start, TMC setup. Then it forwards MOTION messages. Driven by ``poll(now)`` and ``receive(data, now)``.

Sources (behaviour re-implemented from documentation; Klipper is GPLv3 and none of its code is copied here):
https://www.klipper3d.org/Protocol.html, https://www.klipper3d.org/MCU_Commands.html,
https://www.klipper3d.org/Code_Overview.html, https://www.klipper3d.org/Config_Reference.html. Each format string was
checked against the command declarations in Klipper's source at master of 2026-12-26 (release 0.14.0 era) and the
older ADC form against a 2024 build; format strings are interface facts, and no code was taken. TMC2209 register
layout and CRC8: the Trinamic TMC2209 datasheet (section "UART interface"). The SLS4All approach (C# host + stock
Klipper MCU firmware): https://github.com/sls4all/SLS4All.Compact.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import operator
import re
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .commands import MOTION_HZ
from .protocol import (
    MAX_PAYLOAD,
    SEQ_MASK,
    SYNC,
    Deframer,
    ProtocolError,
    decode_vlq,
    encode_vlq,
    frame,
)

__all__ = [
    "IDENTIFY_CHUNK",
    "IDENTIFY_FORMAT",
    "IDENTIFY_RESPONSE_FORMAT",
    "REASON_COMMS_TIMEOUT",
    "REASON_ENDSTOP_HIT",
    "REASON_HOST_REQUEST",
    "REASON_PAST_END_TIME",
    "REQUIREMENTS",
    "SHUTDOWN_REASONS",
    "ClockError",
    "ClockEstimator",
    "ClockWidener",
    "DictionaryMismatch",
    "DictionaryReport",
    "IdentifyReader",
    "KlipperConfig",
    "KlipperDictionary",
    "KlipperError",
    "KlipperHostLink",
    "KlipperMotionAdapter",
    "MessageFormat",
    "MotionBoardSession",
    "MotionLayout",
    "MoveQueue",
    "PinSpec",
    "Requirement",
    "TmcSetup",
    "bootstrap_dictionary",
    "check_dictionary",
    "layout_from_profile",
    "check_schedule",
    "parse_format",
    "tmc_crc8",
    "tmc_read_request",
    "tmc_read_reply",
    "tmc_write_datagram",
    "uart_frame_bits",
    "uart_unframe_bits",
]

MASK32 = 0xFFFF_FFFF
HALF32 = 1 << 31

# Hard-coded in both firmware and host (Protocol.html, "Data Dictionary").
IDENTIFY_ID = 1
IDENTIFY_RESPONSE_ID = 0
IDENTIFY_FORMAT = "identify offset=%u count=%c"
IDENTIFY_RESPONSE_FORMAT = "identify_response offset=%u data=%.*s"
IDENTIFY_CHUNK = 40  # bytes per identify request, as Klipper's host asks
MAX_DICTIONARY_BYTES = 1 << 20  # compressed; real Klipper dictionaries are a few KiB
MAX_DICTIONARY_JSON = 8 << 20

# trsync reasons. The firmware only echoes these numbers back; these are the values Klipper's host uses.
REASON_ENDSTOP_HIT = 1
REASON_HOST_REQUEST = 2
REASON_PAST_END_TIME = 3
REASON_COMMS_TIMEOUT = 4

# Tenth's own shutdown reason codes (MOTION ``shutdown.reason`` is a u8) for Klipper's shutdown strings.
# 255 = anything else; the text is always kept alongside.
SHUTDOWN_REASONS: dict[str, int] = {
    "Command request": 1,  # emergency_stop
    "ADC out of range": 2,  # a thermistor left its window: the heater safety net fired
    "Scheduled digital out event will exceed max_duration": 3,  # host went quiet on a timed output
    "Missed scheduling of next digital out event": 3,
    "Scheduled pwm event will exceed max_duration": 3,
    "Missed scheduling of next hard pwm event": 3,
    "Timer too close": 4,  # a command arrived too late for its clock
    "Rescheduled timer in the past": 4,
    "Stepper too far in past": 4,
    "Move queue overflow": 5,  # host sent more timed moves than the board has slots
    "Can't reset time when stepper active": 6,
    "Invalid count parameter": 6,
    "Not a valid pin": 7,  # a configuration the board can't carry out
    "Not a valid ADC pin": 7,
    "Not a valid PWM pin": 7,
    "Can't assign oid": 7,
    "Invalid oid type": 7,
    "oids already allocated": 7,
    "Already finalized": 7,
    "tmcuart data too large": 7,
    "Invalid analog_in bytes_per_report": 7,
    "Command parser error": 8,  # the board couldn't parse what the host sent
    "Invalid command": 8,
    "Message encode error": 8,
}


class KlipperError(ProtocolError):
    """Anything wrong between this host and a Klipper board. The message says what, in plain words."""


class DictionaryMismatch(KlipperError):
    """The board's firmware lacks something this host needs, or has it in a different form. ``problems`` lists all."""

    def __init__(self, problems: Sequence[str]):
        self.problems = tuple(problems)
        super().__init__("The motion board's firmware doesn't match what Tenth needs:\n- " + "\n- ".join(self.problems))


class ClockError(KlipperError):
    """The board's clock can't be trusted (wrong rate, no samples, or a time outside the 32-bit window)."""


# ---------------------------------------------------------------------------------------------------------------------
# Formats and values

# code -> (kind, min, max). Ranges are those of the C types the firmware casts to.
TYPE_CODES: dict[str, tuple[str, int, int]] = {
    "%u": ("int", 0, MASK32),
    "%i": ("int", -(2**31), 2**31 - 1),
    "%hu": ("int", 0, 0xFFFF),
    "%hi": ("int", -(2**15), 2**15 - 1),
    "%c": ("int", 0, 0xFF),
    "%s": ("bytes", 0, MAX_PAYLOAD),
    "%.*s": ("bytes", 0, MAX_PAYLOAD),
    "%*s": ("bytes", 0, MAX_PAYLOAD),
}
_UNSIGNED = {"%u", "%hu", "%c"}
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_format(fmt: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """``"queue_step oid=%c interval=%u"`` -> ``("queue_step", (("oid", "%c"), ("interval", "%u")))``."""
    if not isinstance(fmt, str):
        raise KlipperError(f"message format must be text, got {type(fmt).__name__}")
    parts = fmt.split()
    if not parts or not _NAME_RE.match(parts[0]):
        raise KlipperError(f"bad message format {fmt!r}")
    params = []
    seen = set()
    for part in parts[1:]:
        name, eq, code = part.partition("=")
        if not eq or not _NAME_RE.match(name) or code not in TYPE_CODES or name in seen:
            raise KlipperError(f"bad parameter {part!r} in message format {fmt!r}")
        seen.add(name)
        params.append((name, code))
    return parts[0], tuple(params)


def _output_codes(fmt: str) -> tuple[str, ...]:
    """Types in a printf-style ``output()`` debug format (``%%`` is a literal percent)."""
    codes, i = [], 0
    while True:
        i = fmt.find("%", i)
        if i < 0:
            return tuple(codes)
        if fmt.startswith("%%", i):
            i += 2
            continue
        for n in (4, 3, 2):
            if fmt[i : i + n] in TYPE_CODES:
                codes.append(fmt[i : i + n])
                i += n
                break
        else:
            raise KlipperError(f"bad output format {fmt!r}")


def _enum_for(param: str, enumerations: Mapping[str, Mapping[str, int]]) -> str | None:
    """Klipper's rule: a param uses enumeration E if it is named E or ends in ``_E``. Exact name wins, then the
    longest matching suffix (so the choice doesn't depend on dictionary order)."""
    if param in enumerations:
        return param
    hits = [e for e in enumerations if param.endswith("_" + e)]
    return max(hits, key=len) if hits else None


def _encode_int(code: str, value, where: str) -> bytes:
    try:
        v = operator.index(value)
    except TypeError:
        raise KlipperError(f"{where}: expected a whole number, got {value!r}") from None
    _, lo, hi = TYPE_CODES[code]
    if not lo <= v <= hi:
        raise KlipperError(f"{where}={v} is outside {code} ({lo}..{hi})")
    return encode_vlq(v)


def _decode_int(code: str, buf: bytes, pos: int, where: str) -> tuple[int, int]:
    v, pos = decode_vlq(buf, pos, signed=code not in _UNSIGNED)
    _, lo, hi = TYPE_CODES[code]
    if not lo <= v <= hi:
        raise KlipperError(f"{where}={v} decoded outside {code} ({lo}..{hi}): damaged or wrong dictionary")
    return v, pos


def _encode_bytes(code: str, value, where: str) -> bytes:
    if isinstance(value, str) and code == "%s":
        value = value.encode("ascii")
    if not isinstance(value, bytes | bytearray | memoryview):
        raise KlipperError(f"{where}: expected bytes, got {type(value).__name__}")
    value = bytes(value)
    if len(value) > MAX_PAYLOAD:
        raise KlipperError(f"{where}: {len(value)} bytes can't fit a block")
    return encode_vlq(len(value)) + value


def _decode_bytes(buf: bytes, pos: int, where: str) -> tuple[bytes, int]:
    n, pos = decode_vlq(buf, pos)
    if not 0 <= n <= len(buf) - pos:
        raise KlipperError(f"{where}: length {n} runs past the end of the block")
    return buf[pos : pos + n], pos + n


@dataclass(frozen=True)
class MessageFormat:
    """One command (host->board) or response (board->host) as the board's dictionary describes it."""

    msgid: int
    format: str
    kind: str  # "command", "response" or "output"
    name: str = field(init=False)
    params: tuple[tuple[str, str], ...] = field(init=False)
    id_bytes: bytes = field(init=False, repr=False)

    def __post_init__(self):
        if self.kind == "output":
            name, params = "#output", tuple((f"arg{i}", c) for i, c in enumerate(_output_codes(self.format)))
        else:
            name, params = parse_format(self.format)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "params", params)
        object.__setattr__(self, "id_bytes", encode_vlq(self.msgid))

    @property
    def signature(self) -> dict[str, str]:
        """``{param: type code}``: what a format must match (param order is free; the codec follows the board's)."""
        return dict(self.params)

    def encode(self, values: Mapping, enumerations: Mapping[str, Mapping[str, int]]) -> bytes:
        extra = set(values) - {p for p, _ in self.params}
        if extra:
            raise KlipperError(f"{self.name}: unknown param(s) {sorted(extra)}")
        out = bytearray(self.id_bytes)
        for pname, code in self.params:
            where = f"{self.name}.{pname}"
            if pname not in values:
                raise KlipperError(f"{self.name}: missing param {pname!r}")
            v = values[pname]
            if TYPE_CODES[code][0] == "bytes":
                out += _encode_bytes(code, v, where)
                continue
            enum = _enum_for(pname, enumerations)
            if enum is not None:
                table = enumerations[enum]
                if isinstance(v, str):
                    if v not in table:
                        raise KlipperError(f"{where}: {v!r} isn't in the board's {enum!r} list")
                    v = table[v]
                elif operator.index(v) not in table.values():
                    raise KlipperError(f"{where}: {v!r} isn't a value of the board's {enum!r} list")
            out += _encode_int(code, v, where)
        if len(out) > MAX_PAYLOAD:
            raise KlipperError(f"{self.name}: {len(out)} bytes is more than one block holds ({MAX_PAYLOAD})")
        return bytes(out)

    def decode(self, buf: bytes, pos: int, reverse: Mapping[str, Mapping[int, str]]) -> tuple[dict, int]:
        values: dict = {}
        for pname, code in self.params:
            where = f"{self.name}.{pname}"
            if TYPE_CODES[code][0] == "bytes":
                values[pname], pos = _decode_bytes(buf, pos, where)
                continue
            v, pos = _decode_int(code, buf, pos, where)
            enum = _enum_for(pname, reverse) if self.kind != "output" else None
            values[pname] = reverse[enum].get(v, v) if enum is not None else v
        return values, pos

    def render(self, values: Mapping, order: Sequence[str] | None = None) -> str:
        """Text form, e.g. ``"config_stepper oid=0 step_pin=PF13 ..."`` (used for the config CRC)."""
        names = order if order is not None else [p for p, _ in self.params]
        return " ".join([self.name] + [f"{p}={_text(values[p])}" for p in names])


def _text(v) -> str:
    if isinstance(v, bytes | bytearray):
        return bytes(v).hex()
    return str(v)


def expand_enumerations(raw: Mapping) -> dict[str, dict[str, int]]:
    """Klipper enumerations: ``{"pin": {"PA0": [0, 16], "PB0": [16, 16]}}`` -> PA0..PA15, PB0..PB15, etc.

    A ``[start, count]`` value names ``count`` entries: the name's trailing digits are the first index and each
    next name adds one (msgproto behaviour described in Protocol.html's "enumerations"). Plain ints map one name.
    """
    out: dict[str, dict[str, int]] = {}
    if not isinstance(raw, Mapping):
        raise KlipperError("dictionary 'enumerations' must be an object")
    for ename, entries in raw.items():
        if not isinstance(entries, Mapping):
            raise KlipperError(f"enumeration {ename!r} must be an object")
        table: dict[str, int] = {}

        def put(name: str, value: int, ename=ename, table=table):
            if name in table and table[name] != value:
                raise KlipperError(f"enumeration {ename!r} gives {name!r} two values")
            table[name] = value

        for name, value in entries.items():
            if isinstance(value, bool):
                raise KlipperError(f"enumeration {ename}.{name} has a bad value")
            if isinstance(value, int):
                put(str(name), value)
                continue
            if not (isinstance(value, list | tuple) and len(value) == 2 and all(type(x) is int for x in value)):
                raise KlipperError(f"enumeration {ename}.{name} must be an int or [start, count]")
            start, count = value
            if not 0 <= count <= 4096:
                raise KlipperError(f"enumeration {ename}.{name} has an unreasonable count {count}")
            root = str(name).rstrip("0123456789")
            first = int(str(name)[len(root) :]) if len(root) != len(str(name)) else 0
            for i in range(count):
                put(f"{root}{first + i}", start + i)
        out[str(ename)] = table
    return out


def parse_kconfig(text: str) -> dict[str, str]:
    """``CONFIG_X=y`` lines of a saved defconfig -> ``{"CONFIG_X": "y"}`` (quotes stripped, comments skipped)."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"')
    return out


class KlipperDictionary:
    """A board's data dictionary (the decompressed JSON from ``identify``), ready to encode and decode.

    Strict on purpose: unknown top-level shapes, duplicate names or ids, ids that don't fit two VLQ bytes, or an
    identify/identify_response that isn't the hard-coded pair all raise KlipperError.
    """

    def __init__(self, data: Mapping, raw_json: bytes | None = None):
        if not isinstance(data, Mapping):
            raise KlipperError("data dictionary must be a JSON object")
        self.data = data
        self.raw_json = raw_json if raw_json is not None else json.dumps(data, sort_keys=True).encode()
        self.sha256 = hashlib.sha256(self.raw_json).hexdigest()
        self.enumerations = expand_enumerations(data.get("enumerations", {}))
        self._reverse = {e: {v: k for k, v in t.items()} for e, t in self.enumerations.items()}
        self.constants: dict = dict(data.get("config", {}) or {})
        self.version = str(data.get("version", ""))
        self.build_versions = str(data.get("build_versions", ""))
        self.app = str(data.get("app", ""))
        self.license = str(data.get("license", ""))
        self.kconfig_text = str(data.get("kconfig", "") or "")
        self.kconfig = parse_kconfig(self.kconfig_text)
        self.commands: dict[str, MessageFormat] = {}
        self.responses: dict[str, MessageFormat] = {}
        self.by_id: dict[int, MessageFormat] = {}
        for key, kind, into in (("commands", "command", self.commands), ("responses", "response", self.responses)):
            table = data.get(key)
            if not isinstance(table, Mapping):
                raise KlipperError(f"data dictionary has no {key!r} table")
            for fmt, msgid in table.items():
                self._add(MessageFormat(self._id(msgid, fmt), fmt, kind), into)
        outputs = data.get("output", {}) or {}
        if not isinstance(outputs, Mapping):
            raise KlipperError("data dictionary 'output' must be an object")
        for fmt, msgid in outputs.items():
            self._add(MessageFormat(self._id(msgid, fmt), fmt, "output"), None)
        ident = self.commands.get("identify")
        resp = self.responses.get("identify_response")
        if ident is None or ident.msgid != IDENTIFY_ID or ident.format != IDENTIFY_FORMAT:
            raise KlipperError(f"identify must be id {IDENTIFY_ID} with format {IDENTIFY_FORMAT!r}")
        if resp is None or resp.msgid != IDENTIFY_RESPONSE_ID or resp.format != IDENTIFY_RESPONSE_FORMAT:
            raise KlipperError(f"identify_response must be id {IDENTIFY_RESPONSE_ID} with {IDENTIFY_RESPONSE_FORMAT!r}")

    @staticmethod
    def _id(msgid, fmt) -> int:
        if type(msgid) is not int or not -4096 <= msgid <= 12287:  # 1 or 2 VLQ bytes, as the firmware assumes
            raise KlipperError(f"message {fmt!r} has id {msgid!r}, not a 1- or 2-byte VLQ")
        return msgid

    def _add(self, mf: MessageFormat, into: dict | None) -> None:
        if mf.msgid in self.by_id:
            raise KlipperError(f"id {mf.msgid} is used by {self.by_id[mf.msgid].format!r} and {mf.format!r}")
        if into is not None:
            if mf.name in self.commands or mf.name in self.responses:
                raise KlipperError(f"message name {mf.name!r} appears twice")
            into[mf.name] = mf
        self.by_id[mf.msgid] = mf

    # -- construction -----------------------------------------------------------------------------------------------

    @classmethod
    def from_json(cls, text: bytes | str) -> KlipperDictionary:
        raw = text.encode() if isinstance(text, str) else bytes(text)
        if len(raw) > MAX_DICTIONARY_JSON:
            raise KlipperError("data dictionary is too large")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise KlipperError(f"data dictionary isn't valid JSON: {exc}") from None
        return cls(data, raw)

    @classmethod
    def from_compressed(cls, blob: bytes) -> KlipperDictionary:
        """What ``identify`` delivers: a zlib stream of the JSON. Refuses anything that inflates past 8 MiB."""
        if len(blob) > MAX_DICTIONARY_BYTES:
            raise KlipperError("compressed data dictionary is too large")
        d = zlib.decompressobj()
        try:
            raw = d.decompress(bytes(blob), MAX_DICTIONARY_JSON + 1)
        except zlib.error as exc:
            raise KlipperError(f"data dictionary doesn't decompress: {exc}") from None
        if len(raw) > MAX_DICTIONARY_JSON or d.unconsumed_tail:
            raise KlipperError("data dictionary inflates to more than 8 MiB")
        if not d.eof:
            raise KlipperError("data dictionary is cut short (zlib stream not complete)")
        return cls.from_json(raw)

    # -- lookups ----------------------------------------------------------------------------------------------------

    def message(self, name: str) -> MessageFormat:
        mf = self.commands.get(name) or self.responses.get(name)
        if mf is None:
            raise KlipperError(f"the board's dictionary has no message {name!r}")
        return mf

    def constant(self, name: str, kind: type = int):
        if name not in self.constants:
            raise KlipperError(f"the board's dictionary has no constant {name!r}")
        try:
            return kind(self.constants[name])
        except (TypeError, ValueError):
            raise KlipperError(f"constant {name}={self.constants[name]!r} isn't a {kind.__name__}") from None

    def reserved_pins(self) -> dict[str, str]:
        """``{pin: why}`` from ``RESERVE_PINS_*`` constants (USB, crystal, serial...): the host must not use them."""
        out = {}
        for key, value in self.constants.items():
            if str(key).startswith("RESERVE_PINS_"):
                for pin in str(value).split(","):
                    if pin.strip():
                        out[pin.strip()] = str(key)[len("RESERVE_PINS_") :]
        return out

    # -- codec ------------------------------------------------------------------------------------------------------

    def encode(self, name: str, **values) -> bytes:
        mf = self.commands.get(name)
        if mf is None:
            if name in self.responses:
                mf = self.responses[name]  # a fake board in the tests encodes responses
            else:
                raise KlipperError(f"the board's dictionary has no command {name!r}")
        return mf.encode(values, self.enumerations)

    def decode(self, payload: bytes | bytearray | memoryview) -> list[tuple[str, dict]]:
        """Every message in a block payload. Output (debug printf) messages come as ``("#output", {...})``."""
        buf = bytes(payload)
        pos, out = 0, []
        while pos < len(buf):
            msgid, pos = decode_vlq(buf, pos)
            mf = self.by_id.get(msgid)
            if mf is None:
                raise KlipperError(f"unknown message id {msgid} from the board")
            values, pos = mf.decode(buf, pos, self._reverse)
            if mf.kind == "output":
                values = {"format": mf.format, "args": [values[p] for p, _ in mf.params]}
            out.append((mf.name, values))
        return out


def bootstrap_dictionary() -> KlipperDictionary:
    """The two hard-coded messages, enough to fetch the real dictionary."""
    return KlipperDictionary(
        {
            "commands": {IDENTIFY_FORMAT: IDENTIFY_ID},
            "responses": {IDENTIFY_RESPONSE_FORMAT: IDENTIFY_RESPONSE_ID},
        }
    )


class IdentifyReader:
    """Collects ``identify_response`` chunks in order, then inflates and parses the dictionary.

    ``request()`` gives the next ``identify`` fields. ``feed(offset, data)`` takes a response; one for another
    offset (a late or repeated answer) is ignored. An empty chunk at the current offset ends it, as Klipper's host
    does. Raises KlipperError if the data grows past ``max_bytes`` (a board that never ends).
    """

    def __init__(self, chunk: int = IDENTIFY_CHUNK, max_bytes: int = MAX_DICTIONARY_BYTES):
        if not 1 <= chunk <= 255:
            raise KlipperError("identify chunk must be 1..255 bytes (count is a %c)")
        self.chunk = chunk
        self.max_bytes = max_bytes
        self.data = bytearray()
        self.done = False
        self.ignored = 0

    def request(self) -> dict:
        return {"offset": len(self.data), "count": self.chunk}

    def feed(self, offset: int, data: bytes) -> bool:
        if self.done:
            return True
        if offset != len(self.data):
            self.ignored += 1
            return False
        if len(data) > self.chunk:
            raise KlipperError(f"identify_response gave {len(data)} bytes for a {self.chunk}-byte request")
        if not data:
            self.done = True
            return True
        self.data += data
        if len(self.data) > self.max_bytes:
            raise KlipperError("the board's data dictionary never ended (over 1 MiB)")
        return False

    def dictionary(self) -> KlipperDictionary:
        if not self.done:
            raise KlipperError("identify isn't finished")
        return KlipperDictionary.from_compressed(bytes(self.data))


# ---------------------------------------------------------------------------------------------------------------------
# What this host needs from the firmware


@dataclass(frozen=True)
class Requirement:
    """One message this host uses. ``variants``: accepted formats, newest first (param order doesn't matter).
    ``feature``: only needed when the layout uses it ("" = always)."""

    name: str
    kind: str  # "command" or "response"
    variants: tuple[str, ...]
    feature: str = ""
    why: str = ""


def _req(kind: str, why: str, *variants: str, feature: str = "") -> Requirement:
    return Requirement(parse_format(variants[0])[0], kind, tuple(variants), feature, why)


# Every Klipper format this host relies on. Variants are the forms known to have shipped (oldest last).
REQUIREMENTS: tuple[Requirement, ...] = (
    _req("command", "fetch the data dictionary", IDENTIFY_FORMAT),
    _req("command", "is the board configured, with which CRC", "get_config"),
    _req("command", "reserve object ids", "allocate_oids count=%c"),
    _req("command", "end configuration", "finalize_config crc=%u"),
    _req("command", "clock samples for sync", "get_clock"),
    _req("command", "full 64-bit clock at connect", "get_uptime"),
    _req("command", "stop everything now", "emergency_stop"),
    _req("command", "steppers", "config_stepper oid=%c step_pin=%c dir_pin=%c invert_step=%c step_pulse_ticks=%u"),
    _req("command", "timed steps", "queue_step oid=%c interval=%u count=%hu add=%hi"),
    _req("command", "direction for the next steps", "set_next_step_dir oid=%c dir=%c"),
    _req("command", "start a step sequence at a clock", "reset_step_clock oid=%c clock=%u"),
    _req("command", "read a stepper's step count", "stepper_get_position oid=%c"),
    _req("command", "stop a stepper when a trsync fires", "stepper_stop_on_trigger oid=%c trsync_oid=%c"),
    _req("command", "endstop inputs", "config_endstop oid=%c pin=%c pull_up=%c"),
    _req(
        "command",
        "home onto an endstop",
        "endstop_home oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u pin_value=%c trsync_oid=%c"
        " trigger_reason=%c",
    ),
    _req("command", "when exactly an endstop triggered", "endstop_query_state oid=%c"),
    _req("command", "trigger sync object for homing", "config_trsync oid=%c"),
    _req(
        "command",
        "arm a trsync with a deadman timeout",
        "trsync_start oid=%c report_clock=%u report_ticks=%u expire_reason=%c",
    ),  # fmt: skip
    _req("command", "keep a homing trsync alive", "trsync_set_timeout oid=%c clock=%u"),
    _req("command", "stop homing from the host", "trsync_trigger oid=%c reason=%c"),
    _req("command", "thermistor inputs", "config_analog_in oid=%c pin=%u"),
    _req(
        "command",
        "periodic ADC with a hard min/max window",
        "query_analog_in oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u bytes_per_report=%c"
        " min_value=%hu max_value=%hu range_check_count=%c",
        "query_analog_in oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u min_value=%hu max_value=%hu"
        " range_check_count=%c",
    ),
    _req(
        "command",
        "timed outputs with a max_duration deadman",
        "config_digital_out oid=%c pin=%u value=%c default_value=%c max_duration=%u",
    ),  # fmt: skip
    _req("command", "schedule an output change", "queue_digital_out oid=%c clock=%u on_ticks=%u"),
    _req("command", "software PWM heaters", "set_digital_out_pwm_cycle oid=%c cycle_ticks=%u", feature="soft_pwm"),
    _req(
        "command",
        "hardware PWM outputs",
        "config_pwm_out oid=%c pin=%u cycle_ticks=%u value=%hu default_value=%hu max_duration=%u",
        feature="hard_pwm",
    ),  # fmt: skip
    _req("command", "schedule a hardware PWM change", "queue_pwm_out oid=%c clock=%u value=%hu", feature="hard_pwm"),
    _req(
        "command",
        "TMC2209 single-wire UART",
        "config_tmcuart oid=%c rx_pin=%u pull_up=%c tx_pin=%u bit_time=%u",
        feature="tmc",
    ),  # fmt: skip
    _req("command", "TMC2209 register access", "tmcuart_send oid=%c write=%*s read=%c", feature="tmc"),
    _req("response", "dictionary chunks", IDENTIFY_RESPONSE_FORMAT),
    _req("response", "configuration state", "config is_config=%c crc=%u is_shutdown=%c move_count=%hu"),
    _req("response", "clock samples", "clock clock=%u"),
    _req("response", "64-bit clock", "uptime high=%u clock=%u"),
    _req("response", "the board stopped itself", "shutdown clock=%u static_string_id=%hu"),
    _req("response", "the board is in shutdown", "is_shutdown static_string_id=%hu"),
    _req("response", "stepper step count", "stepper_position oid=%c pos=%i"),
    _req("response", "endstop trigger time", "endstop_state oid=%c homing=%c next_clock=%u pin_value=%c"),
    _req("response", "homing progress", "trsync_state oid=%c can_trigger=%c trigger_reason=%c clock=%u"),
    _req(
        "response",
        "thermistor readings",
        "analog_in_state oid=%c next_clock=%u values=%*s",
        "analog_in_state oid=%c next_clock=%u value=%hu",
    ),
    _req("response", "TMC2209 replies", "tmcuart_response oid=%c read=%*s", feature="tmc"),
)

# Optional commands: used if present, never required.
OPTIONAL_COMMANDS = ("clear_shutdown", "reset")  # leave a shutdown; reboot the MCU (armcm "reset")

EXPECTED_MCU = "stm32f446xx"
KNOWN_MIN_VERSION = (0, 12)  # formats above were checked against 0.14-era firmware; 0.12+ shares them except the ADC


@dataclass
class DictionaryReport:
    """Result of ``check_dictionary``: ``problems`` stop the connection; ``warnings`` are shown to the person."""

    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    chosen: dict[str, str] = field(default_factory=dict)  # message name -> the variant this board has
    version: tuple[int, int, int] | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``"v0.14.0-12-g57330fa"`` -> ``(0, 14, 0)``; None if it doesn't look like a Klipper release tag."""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def check_dictionary(
    kd: KlipperDictionary,
    features: Iterable[str] = ("soft_pwm", "tmc"),
    pins: Iterable[str] = (),
    *,
    clock_hz: int = MOTION_HZ,
    mcu: str = EXPECTED_MCU,
) -> DictionaryReport:
    """Check every assumption this host makes about the firmware against the board's own dictionary.

    Hard (problems): app is Klipper; each required message exists in one known form; CLOCK_FREQ equals the clock
    Tenth plans at; MCU is the STM32F446; ADC_MAX (and PWM_MAX with hardware PWM) are usable; every pin the layout
    uses is in the board's pin list and not reserved (USB etc.). Soft (warnings): version, build settings from the
    embedded kconfig (32 KiB bootloader, 12 MHz crystal, USB), and missing optional commands.
    """
    rep = DictionaryReport()
    feats = set(features)
    if kd.app != "Klipper":
        rep.problems.append(f"the firmware says it is {kd.app or 'unnamed'!r}, not 'Klipper'")
    for r in REQUIREMENTS:
        if r.feature and r.feature not in feats:
            continue
        table = kd.commands if r.kind == "command" else kd.responses
        have = table.get(r.name)
        if have is None:
            rep.problems.append(f"no {r.kind} {r.name!r} (needed for: {r.why}); expected {r.variants[0]!r}")
            continue
        for v in r.variants:
            if dict(parse_format(v)[1]) == have.signature:
                rep.chosen[r.name] = v
                break
        else:
            rep.problems.append(
                f"{r.kind} {r.name!r} has the form {have.format!r}; this host knows only "
                + " or ".join(repr(v) for v in r.variants)
            )
    for name in OPTIONAL_COMMANDS:
        if name not in kd.commands:
            rep.warnings.append(f"optional command {name!r} is missing: recovering from a shutdown needs a reset")
    try:
        hz = kd.constant("CLOCK_FREQ", int)
        if hz != clock_hz:
            rep.problems.append(f"CLOCK_FREQ is {hz}, Tenth plans at {clock_hz}: firmware built for another chip")
    except KlipperError as exc:
        rep.problems.append(str(exc))
    got_mcu = str(kd.constants.get("MCU", ""))
    if got_mcu != mcu:
        rep.problems.append(f"MCU is {got_mcu or 'missing'!r}, expected {mcu!r} (BTT Octopus V1.1)")
    try:
        if kd.constant("ADC_MAX", int) <= 0:
            rep.problems.append("ADC_MAX must be above 0")
    except KlipperError as exc:
        rep.problems.append(str(exc))
    if "hard_pwm" in feats:
        try:
            if kd.constant("PWM_MAX", int) <= 0:
                rep.problems.append("PWM_MAX must be above 0")
        except KlipperError as exc:
            rep.problems.append(str(exc))
    pin_table = kd.enumerations.get("pin", {})
    reserved = kd.reserved_pins()
    for pin in sorted(set(pins)):
        if pin not in pin_table:
            rep.problems.append(f"pin {pin} isn't in the board's pin list")
        if pin in reserved:
            rep.problems.append(f"pin {pin} is reserved by the firmware for {reserved[pin]}")
    if "static_string_id" not in kd.enumerations:
        rep.warnings.append("no static_string_id list: shutdown reasons will show as numbers")
    rep.version = parse_version(kd.version)
    if rep.version is None:
        rep.warnings.append(f"firmware version {kd.version!r} isn't a release tag; formats were still checked")
    elif rep.version[:2] < KNOWN_MIN_VERSION:
        rep.warnings.append(f"firmware {kd.version} is older than any version this host was checked against")
    if kd.kconfig:
        k = kd.kconfig
        if k.get("CONFIG_MACH_STM32F446") != "y":
            rep.problems.append("the build wasn't made for the STM32F446 (kconfig)")
        if k.get("CONFIG_STM32_CLOCK_REF_12M") != "y":
            rep.problems.append("the build doesn't use the 12 MHz crystal the Octopus has (kconfig)")
        boot = [key for key, v in k.items() if key.startswith("CONFIG_STM32_FLASH_START_") and v == "y"]
        if boot and boot != ["CONFIG_STM32_FLASH_START_8000"]:
            rep.problems.append(
                f"bootloader offset is {boot[0][len('CONFIG_STM32_FLASH_START_') :]}, not 8000 (32 KiB)"
            )
        comm = [key for key, v in k.items() if key.startswith("CONFIG_STM32_") and "USB" in key and v == "y"]
        serial = [key for key, v in k.items() if key.startswith("CONFIG_STM32_SERIAL") and v == "y"]
        if serial or (comm and comm != ["CONFIG_STM32_USB_PA11_PA12"]):
            rep.warnings.append("the build doesn't use USB on PA11/PA12; Tenth expects the Octopus's USB-C port")
    else:
        rep.warnings.append("no kconfig in the dictionary (older Klipper): build settings can't be checked here")
    return rep


# ---------------------------------------------------------------------------------------------------------------------
# Link: host side of Klipper's block layer


@dataclass
class _Block:
    seq: int  # full sequence number
    block: bytes
    first_sent: float
    tickets: tuple[int, ...]
    resent: bool = False


@dataclass
class HostLinkStats:
    blocks_sent: int = 0
    retransmits: int = 0
    fast_retransmits: int = 0
    timeouts: int = 0
    acks: int = 0
    naks: int = 0
    stale: int = 0
    probes: int = 0
    messages_received: int = 0
    undecoded: int = 0


class KlipperHostLink:
    """Host side of Klipper's link: sequence numbers, a window of unacked blocks, retransmission, and sync at start.

    ``start(now)`` begins the sync: it sends sync bytes and an empty probe block. The board answers any good block
    with an ack carrying the next sequence it expects (an out-of-order block gets the same number back as a nak).
    A second empty probe sent with that number must come back acked one higher; then ``synced`` is True and queued
    messages flow. Until then nothing but probes is written, so no real command can be lost to a wrong guess.

    ``send(name, **values)`` encodes with the current dictionary and returns a ticket; ``sent_time(ticket)`` says
    when the block carrying it was first written and whether it was ever resent (a clock sample from a resent block
    is ambiguous). ``receive(data, now)`` returns decoded board messages (board messages are never resent: a lost
    response is the caller's to retry). ``poll(now)`` handles retransmit timeouts. Never blocks; one thread only.
    """

    def __init__(
        self,
        write: Callable[[bytes], None],
        dictionary: KlipperDictionary | None = None,
        *,
        window: int = 12,
        retransmit_s: float = 0.025,
        max_retransmit_s: float = 5.0,
        receive_window: int | None = None,
        max_probes: int = 50,
    ):
        if not 1 <= window <= SEQ_MASK:
            raise KlipperError(f"window must be 1..{SEQ_MASK} blocks")
        self._write = write
        self._bootstrap = dictionary is None
        self.dictionary = dictionary or bootstrap_dictionary()
        self.window = window
        self.retransmit_s = retransmit_s
        self.max_retransmit_s = max_retransmit_s
        self.receive_window = receive_window
        self.max_probes = max_probes
        self.stats = HostLinkStats()
        self._deframer = Deframer()
        self._queue: deque[tuple[int, bytes]] = deque()
        self._inflight: deque[_Block] = deque()
        self._next_seq = 0
        self._ticket = 0
        self._sent: dict[int, tuple[float, int]] = {}  # ticket -> (first write time, block seq)
        self._resent_seqs: set[int] = set()
        self._now = 0.0
        self._rto = retransmit_s
        self._deadline: float | None = None
        self._fast_base: int | None = None
        self.synced = False
        self._probe_seq: int | None = None
        self._probe_stage = 0  # 0 = not started, 1 = learning, 2 = confirming
        self._probe_deadline: float | None = None
        self._probes_left = max_probes

    # -- state ------------------------------------------------------------------------------------------------------

    @property
    def in_flight(self) -> int:
        return len(self._inflight)

    @property
    def queued(self) -> int:
        return len(self._queue)

    @property
    def idle(self) -> bool:
        return not self._queue and not self._inflight

    def set_dictionary(self, kd: KlipperDictionary) -> None:
        self.dictionary = kd
        self._bootstrap = False

    def sent_time(self, ticket: int) -> tuple[float, bool] | None:
        """(first write time, ever resent) for a ticket's block, or None if not written yet."""
        if ticket not in self._sent:
            return None
        t, seq = self._sent[ticket]
        return t, seq in self._resent_seqs

    # -- sync -------------------------------------------------------------------------------------------------------

    def start(self, now: float) -> None:
        self._now = max(self._now, now)
        self.synced = False
        self._probe_stage = 1
        self._probes_left = self.max_probes
        self._send_probe(0)

    def _send_probe(self, seq: int) -> None:
        if self._probes_left <= 0:
            raise KlipperError("the motion board never answered the link probe: check the USB cable and power")
        self._probes_left -= 1
        self._probe_seq = seq
        self._write(bytes((SYNC, SYNC)) + frame(seq, b""))
        self.stats.probes += 1
        self._probe_deadline = self._now + self._rto
        self._rto = min(self._rto * 2, self.max_retransmit_s)

    def _on_probe_reply(self, seq4: int) -> None:
        if self._probe_stage == 1:
            self._probe_stage = 2
            self._rto = self.retransmit_s
            self._send_probe(seq4)  # the board's next expected number; it must come back one higher
            return
        assert self._probe_seq is not None
        if seq4 == (self._probe_seq + 1) & SEQ_MASK:
            self.synced = True
            self._probe_stage = 0
            self._probe_deadline = None
            self._next_seq = self._probe_seq + 1
            self._rto = self.retransmit_s
            self.flush()
        else:  # our first answer was stale (or a probe crossed a nak): confirm the new number
            self._send_probe(seq4)

    # -- sending ----------------------------------------------------------------------------------------------------

    def send(self, name: str, **values) -> int:
        payload = self.dictionary.encode(name, **values)
        return self.send_raw(payload)

    def send_raw(self, payload: bytes) -> int:
        if len(payload) > MAX_PAYLOAD:
            raise KlipperError("a message can't be longer than one block")
        self._ticket += 1
        self._queue.append((self._ticket, bytes(payload)))
        self.flush()
        return self._ticket

    def _bytes_in_flight(self) -> int:
        return sum(len(b.block) for b in self._inflight)

    def flush(self, now: float | None = None) -> int:
        if now is not None:
            self._now = max(self._now, now)
        if not self.synced:
            return 0
        written = 0
        while self._queue and len(self._inflight) < self.window:
            size, k = 0, 0
            for _t, p in self._queue:
                if size + len(p) > MAX_PAYLOAD:
                    break
                size, k = size + len(p), k + 1
            if self.receive_window and self._inflight and self._bytes_in_flight() + size + 5 > self.receive_window:
                break  # the board's receive buffer (RECEIVE_WINDOW) would overflow: wait for acks
            payload, tickets = bytearray(), []
            for _ in range(k):
                t, p = self._queue.popleft()
                payload += p
                tickets.append(t)
            block = frame(self._next_seq, bytes(payload))
            if not self._inflight:
                self._deadline = self._now + self._rto
            self._inflight.append(_Block(self._next_seq, block, self._now, tuple(tickets)))
            for t in tickets:
                self._sent[t] = (self._now, self._next_seq)
            self._next_seq += 1
            self._write(block)
            self.stats.blocks_sent += 1
            written += 1
        return written

    def _retransmit(self) -> None:
        for i, b in enumerate(self._inflight):
            self._write(bytes((SYNC,)) + b.block if i == 0 else b.block)
            b.resent = True
            self._resent_seqs.add(b.seq)
        self.stats.retransmits += len(self._inflight)

    def poll(self, now: float) -> None:
        self._now = max(self._now, now)
        if not self.synced:
            if self._probe_stage and self._probe_deadline is not None and self._now >= self._probe_deadline:
                self._send_probe(self._probe_seq if self._probe_seq is not None else 0)
            return
        if self._inflight and self._deadline is not None and self._now >= self._deadline:
            self.stats.timeouts += 1
            self._retransmit()
            self._rto = min(self._rto * 2, self.max_retransmit_s)
            self._deadline = self._now + self._rto
            self._fast_base = None
        self.flush()

    # -- receiving --------------------------------------------------------------------------------------------------

    def _on_seq(self, seq4: int, empty: bool) -> None:
        base = self._inflight[0].seq if self._inflight else self._next_seq
        delta = (seq4 - base) & SEQ_MASK
        if 0 < delta <= len(self._inflight):
            for _ in range(delta):
                self._inflight.popleft()
            self.stats.acks += 1
            self._rto = self.retransmit_s
            self._fast_base = None
            self._deadline = self._now + self._rto if self._inflight else None
        elif delta == 0:
            if empty and self._inflight:  # a repeated "next expected" on an empty block is a nak
                self.stats.naks += 1
                if self._fast_base != base:
                    self._fast_base = base
                    self.stats.fast_retransmits += 1
                    self._retransmit()
                    self._deadline = self._now + self._rto
        else:
            self.stats.stale += 1  # acks a block never sent: stale or damaged; ignore

    def _decode(self, payload: bytes) -> list[tuple[str, dict]]:
        if not self._bootstrap:
            return self.dictionary.decode(payload)
        # Before the real dictionary is known only identify_response can be read; skip anything else.
        try:
            return self.dictionary.decode(payload)
        except (KlipperError, ProtocolError):
            self.stats.undecoded += 1
            return []

    def receive(self, data: bytes, now: float) -> list[tuple[str, dict]]:
        self._now = max(self._now, now)
        out: list[tuple[str, dict]] = []
        for seq4, payload in self._deframer.feed(data):
            if not self.synced:
                if not payload and self._probe_stage:
                    self._on_probe_reply(seq4)
                elif payload:
                    out.extend(self._decode(payload))
                continue
            self._on_seq(seq4, not payload)
            if payload:
                out.extend(self._decode(payload))
        self.stats.messages_received += len(out)
        self.flush()
        return out


# ---------------------------------------------------------------------------------------------------------------------
# Clocks


class ClockWidener:
    """32-bit board clocks to 64-bit host clocks, valid while within 2**31 ticks of the reference (Code_Overview)."""

    def __init__(self, reference64: int = 0):
        self.reference = int(reference64)

    def set_reference(self, clock64: int) -> None:
        self.reference = int(clock64)

    def widen(self, clock32: int, near: int | None = None) -> int:
        ref = self.reference if near is None else int(near)
        diff = (int(clock32) - ref) & MASK32
        if diff >= HALF32:
            diff -= 1 << 32
        return ref + diff

    @staticmethod
    def narrow(clock64: int) -> int:
        return int(clock64) & MASK32


@dataclass(frozen=True)
class _Sample:
    t: float  # host time of the sample (midpoint of send and receive)
    half_rtt: float
    clock: int  # 64-bit board clock


class ClockEstimator:
    """Board clock as a function of host time, from ``get_clock`` samples, with drift.

    Each sample is (host send time, host receive time, 64-bit clock). The clock was read somewhere between send and
    receive, so the sample sits at their midpoint with an uncertainty of half the round trip. The fit is weighted
    least squares over the last ``window`` samples: weight = exp(-age / decay_s) / (half_rtt**2 + floor**2), so old
    samples fade (the crystal drifts with temperature) and slow round trips count little. Samples whose residual is
    more than ``reject_sigma`` x the weighted spread plus their own half round trip are dropped as outliers.

    ``ready`` needs ``min_samples`` over at least ``min_span_s``. ``ppm`` is the measured rate against nominal;
    ``check_rate()`` raises ClockError beyond ``max_ppm`` (crystals are tens of ppm off; a wrong crystal setting in
    the build is tens of percent off). Tenth's own method; it is not a port of Klipper's clocksync.py.
    """

    def __init__(
        self,
        nominal_hz: float = MOTION_HZ,
        *,
        window: int = 48,
        decay_s: float = 60.0,
        floor_s: float = 20e-6,
        reject_sigma: float = 4.0,
        min_samples: int = 4,
        min_span_s: float = 1.0,
        max_ppm: float = 1000.0,
    ):
        if nominal_hz <= 0:
            raise ClockError("nominal clock rate must be above 0")
        self.nominal_hz = float(nominal_hz)
        self.window, self.decay_s, self.floor_s = window, decay_s, floor_s
        self.reject_sigma, self.min_samples, self.min_span_s, self.max_ppm = (
            reject_sigma,
            min_samples,
            min_span_s,
            max_ppm,
        )
        self.samples: deque[_Sample] = deque(maxlen=window)
        self.rejected = 0
        self.freq = self.nominal_hz
        self._t0 = 0.0
        self._c0 = 0.0  # clock at t0 minus self._ref
        self._ref = 0
        self.sigma_s = math.inf

    def add_sample(self, sent_s: float, received_s: float, clock64: int) -> bool:
        """Add one sample; returns False if it was rejected (bad times or an outlier)."""
        if not (math.isfinite(sent_s) and math.isfinite(received_s)) or received_s < sent_s:
            self.rejected += 1
            return False
        s = _Sample(0.5 * (sent_s + received_s), 0.5 * (received_s - sent_s), int(clock64))
        if len(self.samples) >= self.min_samples and self.sigma_s < math.inf:
            resid = (s.clock - self.clock_at_float(s.t)) / self.freq
            if abs(resid) > self.reject_sigma * self.sigma_s + s.half_rtt + 10 * self.floor_s:
                self.rejected += 1
                return False
        self.samples.append(s)
        self._fit()
        return True

    def _fit(self) -> None:
        pts = list(self.samples)
        self._ref = pts[0].clock
        for _ in range(3):
            if not pts:
                return
            latest = max(p.t for p in pts)
            w = [math.exp(-(latest - p.t) / self.decay_s) / (p.half_rtt**2 + self.floor_s**2) for p in pts]
            sw = sum(w)
            tm = sum(wi * p.t for wi, p in zip(w, pts)) / sw
            cm = sum(wi * (p.clock - self._ref) for wi, p in zip(w, pts)) / sw
            vt = sum(wi * (p.t - tm) ** 2 for wi, p in zip(w, pts)) / sw
            span = max(p.t for p in pts) - min(p.t for p in pts)
            if len(pts) >= 2 and span >= 0.2 and vt > 0:
                freq = sum(wi * (p.t - tm) * (p.clock - self._ref - cm) for wi, p in zip(w, pts)) / sw / vt
            else:
                freq = self.nominal_hz
            res = [(p.clock - self._ref - cm - freq * (p.t - tm)) / freq for p in pts]
            sigma = math.sqrt(sum(wi * r * r for wi, r in zip(w, res)) / sw)
            self._t0, self._c0, self.freq = tm, cm, freq
            self.sigma_s = max(sigma, self.floor_s) if len(pts) >= 3 else math.inf
            keep = [p for p, r in zip(pts, res) if abs(r) <= self.reject_sigma * max(sigma, self.floor_s) + p.half_rtt]
            if len(keep) == len(pts) or len(keep) < max(2, len(pts) // 2):
                return
            self.rejected += len(pts) - len(keep)
            self.samples = deque(keep, maxlen=self.window)
            pts = keep
            self._ref = pts[0].clock

    @property
    def ready(self) -> bool:
        if len(self.samples) < self.min_samples:
            return False
        return self.samples[-1].t - self.samples[0].t >= self.min_span_s

    @property
    def ppm(self) -> float:
        return (self.freq / self.nominal_hz - 1.0) * 1e6

    def check_rate(self) -> None:
        if not self.ready:
            raise ClockError("not enough clock samples yet")
        if abs(self.ppm) > self.max_ppm:
            raise ClockError(
                f"the board's clock runs {self.ppm:+.0f} ppm from {self.nominal_hz:.0f} Hz: wrong crystal setting "
                "in the firmware build, or a different board"
            )

    def clock_at_float(self, t: float) -> float:
        if not self.samples:
            raise ClockError("no clock samples yet")
        return self._ref + self._c0 + self.freq * (t - self._t0)

    def clock_at(self, t: float) -> int:
        """Best estimate of the 64-bit board clock at host time ``t``."""
        return int(round(self.clock_at_float(t)))

    def time_at(self, clock64: int) -> float:
        """Host time at which the board clock reads ``clock64``."""
        if not self.samples:
            raise ClockError("no clock samples yet")
        return self._t0 + (int(clock64) - self._ref - self._c0) / self.freq

    def uncertainty_ticks(self) -> int:
        """Three times the samples' spread around the fit, in ticks: a cautious margin for scheduling (the estimate
        itself is better than this, since it averages many samples)."""
        if self.sigma_s == math.inf:
            return 1 << 30
        return int(math.ceil(3 * self.sigma_s * self.freq))


def check_schedule(clock64: int, now64: int, hz: float, min_lead_s: float = 0.1, margin_s: float = 1.0) -> None:
    """A timed command must reach the board before its clock and within 2**31 ticks of now (or the 32-bit clock
    is ambiguous). Klipper queues commands at least 100 ms ahead (Code_Overview); ``min_lead_s`` defaults to that."""
    ahead = int(clock64) - int(now64)
    if ahead < min_lead_s * hz:
        raise ClockError(
            f"command for clock {clock64} is only {ahead / hz * 1e3:.1f} ms ahead (need {min_lead_s * 1e3:.0f})"
        )
    if ahead > HALF32 - margin_s * hz:
        raise ClockError(f"command for clock {clock64} is {ahead / hz:.1f} s ahead: past the 32-bit clock window")


class MoveQueue:
    """The board's move queue: each ``queue_step``, ``queue_digital_out`` and ``queue_pwm_out`` holds one slot from
    when it is sent until its clock passes (MCU_Commands.html, "Move queue": the host must make sure a slot is
    free). ``move_count`` comes from the board's ``config`` response."""

    def __init__(self, move_count: int):
        if move_count <= 0:
            raise KlipperError("the board reported no move queue slots")
        self.move_count = move_count
        self._free_at: list[int] = []

    def release(self, now64: int) -> None:
        while self._free_at and self._free_at[0] <= now64:
            heapq.heappop(self._free_at)

    def used(self, now64: int) -> int:
        self.release(now64)
        return len(self._free_at)

    def free(self, now64: int) -> int:
        return self.move_count - self.used(now64)

    def take(self, free_clock64: int, now64: int) -> None:
        if self.free(now64) <= 0:
            raise KlipperError(f"all {self.move_count} move queue slots are in use: wait before sending more moves")
        heapq.heappush(self._free_at, int(free_clock64))


# ---------------------------------------------------------------------------------------------------------------------
# TMC2209 single-wire UART (register layout and CRC from the Trinamic TMC2209 datasheet, "UART interface")

TMC_SYNC = 0x05
TMC_GCONF, TMC_IFCNT, TMC_IHOLD_IRUN, TMC_CHOPCONF = 0x00, 0x02, 0x10, 0x6C
TMC_BAUD = 40_000  # the bit-banged UART rate Klipper uses on fast MCUs
TMC_VFS = {0: 0.325, 1: 0.180}  # full-scale sense voltage for vsense 0 / 1 (datasheet)
TMC_MRES = {256: 0, 128: 1, 64: 2, 32: 3, 16: 4, 8: 5, 4: 6, 2: 7, 1: 8}


def tmc_crc8(data: bytes) -> int:
    """The TMC UART CRC: polynomial x^8+x^2+x+1, bytes fed LSB first, starting at 0 (datasheet C code)."""
    crc = 0
    for byte in data:
        for _ in range(8):
            if ((crc >> 7) ^ (byte & 1)) & 1:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
            byte >>= 1
    return crc


def tmc_write_datagram(addr: int, reg: int, value: int) -> bytes:
    """8-byte write: sync, slave address, register | 0x80, 32-bit value high byte first, CRC."""
    if not (0 <= addr <= 3 and 0 <= reg <= 0x7F and 0 <= value <= MASK32):
        raise KlipperError("TMC write needs address 0..3, register 0..0x7f and a 32-bit value")
    body = bytes((TMC_SYNC, addr, reg | 0x80)) + value.to_bytes(4, "big")
    return body + bytes((tmc_crc8(body),))


def tmc_read_request(addr: int, reg: int) -> bytes:
    """4-byte read request: sync, slave address, register, CRC. The driver answers with 8 bytes."""
    if not (0 <= addr <= 3 and 0 <= reg <= 0x7F):
        raise KlipperError("TMC read needs address 0..3 and register 0..0x7f")
    body = bytes((TMC_SYNC, addr, reg))
    return body + bytes((tmc_crc8(body),))


def tmc_read_reply(datagram: bytes, reg: int) -> int:
    """Check an 8-byte reply (sync, master address 0xff, register, value, CRC) and return the value."""
    if len(datagram) != 8 or datagram[0] & 0x0F != TMC_SYNC or datagram[1] != 0xFF or datagram[2] != reg:
        raise KlipperError("TMC reply has the wrong shape (no driver, no motor power, or wrong register)")
    if tmc_crc8(datagram[:7]) != datagram[7]:
        raise KlipperError("TMC reply failed its CRC")
    return int.from_bytes(datagram[3:7], "big")


def uart_frame_bits(data: bytes) -> bytes:
    """Bytes as the board's bit-banged UART shifts them out: per byte a 0 start bit, 8 data bits LSB first and a 1
    stop bit, all bits packed LSB first into bytes (the ``write`` field of ``tmcuart_send``)."""
    acc, nbits = 0, 0
    for b in data:
        acc |= ((b << 1) | 0x200) << nbits
        nbits += 10
    return acc.to_bytes((nbits + 7) // 8, "little")


def uart_unframe_bits(raw: bytes, nbytes: int) -> bytes:
    """Undo ``uart_frame_bits`` for ``nbytes`` bytes; raises if a start or stop bit is wrong."""
    acc = int.from_bytes(raw, "little")
    if len(raw) * 8 < nbytes * 10:
        raise KlipperError("TMC reply is too short")
    out = bytearray()
    for i in range(nbytes):
        word = (acc >> (10 * i)) & 0x3FF
        if word & 1 or not word & 0x200:
            raise KlipperError("TMC reply has a bad start or stop bit")
        out.append((word >> 1) & 0xFF)
    return bytes(out)


@dataclass(frozen=True)
class TmcSetup:
    """TMC2209 settings for one driver. Matches what Tenth's printer.cfg asked Klipper for: spreadCycle, no
    interpolation, hold current = run current. ``sense_ohms`` 0.110 is the usual BTT TMC2209 module value: check
    the module. Register values are computed here; none of this has been tried on a driver."""

    run_current: float
    microsteps: int = 16
    sense_ohms: float = 0.110
    hold_current: float | None = None
    addr: int = 0

    def _cs(self, amps: float, vsense: int) -> int:
        return round(32 * math.sqrt(2) * amps * (self.sense_ohms + 0.02) / TMC_VFS[vsense]) - 1

    def current_bits(self, amps: float) -> tuple[int, int]:
        """(vsense, CS) for an RMS current: I = (CS+1)/32 * Vfs/(R+0.02) / sqrt(2) (datasheet). vsense=1 (lower
        full scale, finer steps) is used whenever the current fits in it."""
        if not (math.isfinite(amps) and 0 < amps <= 2.0):
            raise KlipperError(f"TMC2209 current {amps!r} A is outside 0..2 A RMS")
        for vsense in (1, 0):
            cs = self._cs(amps, vsense)
            if cs <= 31:
                return vsense, max(0, cs)
        raise KlipperError(f"{amps} A is more than this driver and sense resistor can give")

    def amps(self, vsense: int, cs: int) -> float:
        """The RMS current a (vsense, CS) pair gives."""
        return (cs + 1) / 32 * TMC_VFS[vsense] / (self.sense_ohms + 0.02) / math.sqrt(2)

    def registers(self) -> list[tuple[int, int]]:
        if self.microsteps not in TMC_MRES:
            raise KlipperError(f"TMC2209 microsteps must be one of {sorted(TMC_MRES)}")
        vsense, irun = self.current_bits(self.run_current)
        hold = self.run_current if self.hold_current is None else self.hold_current
        if not (math.isfinite(hold) and 0 <= hold <= self.run_current):
            raise KlipperError("TMC2209 hold current must be from 0 to the run current")
        ihold = min(31, max(0, self._cs(hold, vsense)))  # one vsense bit serves both currents
        gconf = (1 << 2) | (1 << 6) | (1 << 7) | (1 << 8)  # en_spreadcycle, pdn_disable, mstep_reg_select, filt
        chop = 3 | (5 << 4) | (0 << 7) | (2 << 15) | (vsense << 17) | (TMC_MRES[self.microsteps] << 24)  # intpol off
        ihold_irun = ihold | (irun << 8) | (8 << 16)
        return [(TMC_GCONF, gconf), (TMC_CHOPCONF, chop), (TMC_IHOLD_IRUN, ihold_irun)]


# ---------------------------------------------------------------------------------------------------------------------
# Layout: which Tenth object is which pin


@dataclass(frozen=True)
class PinSpec:
    """A pin as Klipper configs write it: ``!`` inverts, ``^`` pull-up (``~`` pull-down is not supported here)."""

    name: str
    invert: bool = False
    pull_up: bool = False

    @classmethod
    def parse(cls, text: str) -> PinSpec:
        s, inv, pu = str(text).strip(), False, False
        while s and s[0] in "!^~":
            if s[0] == "~":
                raise KlipperError(f"pin {text!r}: pull-down isn't supported by config_endstop")
            inv |= s[0] == "!"
            pu |= s[0] == "^"
            s = s[1:]
        if not re.match(r"^P[A-K][0-9]{1,2}$", s):
            raise KlipperError(f"pin {text!r} isn't an STM32 pin name like PA1")
        return cls(s, inv, pu)


@dataclass(frozen=True)
class StepperLine:
    tenth_oid: int
    name: str
    step: PinSpec
    dir: PinSpec
    tmc: TmcSetup | None = None
    uart: PinSpec | None = None


@dataclass(frozen=True)
class EndstopLine:
    tenth_oid: int
    name: str
    pin: PinSpec
    stepper_oid: int  # Tenth stepper oid it stops


@dataclass(frozen=True)
class PwmLine:
    tenth_oid: int
    name: str
    pin: PinSpec
    hardware: bool = False  # False = Klipper's software PWM (its heater default; works on any pin)
    cycle_s: float = 0.100  # Klipper's default heater pwm_cycle_time


@dataclass(frozen=True)
class AnalogLine:
    tenth_oid: int
    name: str
    pin: PinSpec


@dataclass(frozen=True)
class DigitalLine:
    tenth_oid: int
    name: str
    pin: PinSpec
    max_duration_s: float = 0.0  # 0 = no deadman (stepper enables); >0: host must refresh within this


@dataclass(frozen=True)
class MotionLayout:
    """Which Tenth MOTION oid is which pin on the board. Tenth oids are per message kind (a stepper oid and a
    heater oid may both be 0); Klipper oids are one shared list, given out by the adapter."""

    steppers: tuple[StepperLine, ...]
    endstops: tuple[EndstopLine, ...] = ()
    pwm: tuple[PwmLine, ...] = ()
    analog: tuple[AnalogLine, ...] = ()
    digital: tuple[DigitalLine, ...] = ()
    step_pulse_s: float = 2e-6
    adc_sample_s: float = 0.001  # time between oversamples (Klipper's thermistor default)
    adc_sample_count: int = 8
    homing_rest_s: float = 100e-6  # endstop check period while homing
    trsync_expire_s: float = 0.25  # homing deadman: steppers stop if the host doesn't renew in this time
    trsync_report_s: float = 0.075

    def __post_init__(self):
        for kind, lines in (
            ("stepper", self.steppers),
            ("endstop", self.endstops),
            ("pwm", self.pwm),
            ("analog", self.analog),
            ("digital", self.digital),
        ):
            oids = [ln.tenth_oid for ln in lines]
            if len(set(oids)) != len(oids):
                raise KlipperError(f"two {kind} lines share a Tenth oid")
        pins = [p for p in self.pins_used()]
        dup = {p for p in pins if pins.count(p) > 1}
        if dup:
            raise KlipperError(f"pin(s) used twice: {', '.join(sorted(dup))}")
        stepper_oids = {s.tenth_oid for s in self.steppers}
        for e in self.endstops:
            if e.stepper_oid not in stepper_oids:
                raise KlipperError(f"endstop {e.name} stops stepper oid {e.stepper_oid}, which isn't in the layout")
        if not 1 <= self.adc_sample_count <= 255:
            raise KlipperError("adc_sample_count must be 1..255")

    def pins_used(self) -> list[str]:
        out = []
        for s in self.steppers:
            out += [s.step.name, s.dir.name] + ([s.uart.name] if s.uart else [])
        out += [e.pin.name for e in self.endstops]
        out += [p.pin.name for p in self.pwm] + [a.pin.name for a in self.analog] + [d.pin.name for d in self.digital]
        return out

    def features(self) -> set[str]:
        f = set()
        if any(p.hardware for p in self.pwm):
            f.add("hard_pwm")
        if any(not p.hardware for p in self.pwm):
            f.add("soft_pwm")
        if any(s.tmc for s in self.steppers):
            f.add("tmc")
        return f


def layout_from_profile(machine=None, *, tmc: bool = True) -> MotionLayout:
    """The Octopus layout Tenth's printer.cfg already used (job/klipper.py), from job/boards.py pins.

    Tenth oids: steppers 0 build bed, 1 feed bed, 2 recoater left, 3 recoater right (motion.axes_from_profile);
    endstops share their stepper's oid; pwm and analog oids follow ``machine.heaters`` order (analog oids for
    heaters with a sensor, then the chamber sensor); digital oids are one enable per stepper (0..3 with two
    recoater motors), then bed_ready (EXP1_1), then permit (EXP1_3). bed_ready and permit get a 1 s deadman.
    These choices are Tenth's own, to be agreed with the service that sends the MOTION messages.
    """
    from ..job.boards import BOARDS
    from ..job.profile import MachineProfile

    m = machine if machine is not None else MachineProfile()
    b = BOARDS[m.board]
    if m.board != "octopus-v1.1":
        raise KlipperError(f"only the BTT Octopus V1.1 is set up for stock Klipper here, not {b.name}")
    names = ["build_bed", "feed_bed", "recoater_left", "recoater_right"][: 2 + m.recoater.motors]
    currents = [m.build.current, m.feed.current] + [m.recoater.current] * m.recoater.motors
    usteps = [m.build.microsteps, m.feed.microsteps] + [m.recoater.microsteps] * m.recoater.motors
    steppers, endstops, digital = [], [], []
    for i, name in enumerate(names):
        mot = b.motors[i]
        setup = TmcSetup(currents[i], usteps[i]) if tmc else None
        steppers.append(StepperLine(i, name, PinSpec.parse(mot.step), PinSpec.parse(mot.dir), setup,
                                    PinSpec.parse(mot.uart) if tmc else None))  # fmt: skip
        endstops.append(EndstopLine(i, name, PinSpec.parse("^" + b.inputs[i]), i))
        digital.append(DigitalLine(i, f"{name}_enable", PinSpec.parse(mot.enable)))
    digital.append(DigitalLine(len(names), "bed_ready", PinSpec.parse(b.gpio[0]), 1.0))
    digital.append(DigitalLine(len(names) + 1, "permit", PinSpec.parse(b.gpio[2]), 1.0))
    pwm, analog = [], []
    for i, h in enumerate(m.heaters):
        pwm.append(PwmLine(i, h.name, PinSpec.parse(b.heaters[h.output])))
    for h in m.heaters:
        if h.sensor:
            analog.append(AnalogLine(len(analog), h.name, PinSpec.parse(b.temps[h.sensor])))
    if m.chamber_sensor:
        analog.append(AnalogLine(len(analog), "chamber", PinSpec.parse(b.temps[m.chamber_sensor])))
    return MotionLayout(tuple(steppers), tuple(endstops), tuple(pwm), tuple(analog), tuple(digital))


# ---------------------------------------------------------------------------------------------------------------------
# Adapter


@dataclass
class KlipperConfig:
    """What goes to the board: ``commands`` (allocate_oids .. config_*), then ``finalize_config(crc)``; after it,
    ``init`` commands that carry clocks or talk to drivers and are not part of the CRC."""

    commands: list[tuple[str, dict]]
    crc: int
    text: list[str]
    oid_count: int

    @property
    def finalize(self) -> tuple[str, dict]:
        return ("finalize_config", {"crc": self.crc})


@dataclass
class _Out:
    """Runtime state of one Klipper output."""

    kind: str  # "soft", "hard", "digital"
    koid: int
    invert: bool = False
    cycle_ticks: int = 0
    max_duration: int = 0
    default: int = 0  # MOTION-level default (shutdown) value
    value: int = 0  # last MOTION-level value sent
    last_clock: int | None = None  # 64-bit clock of the last scheduled change


@dataclass
class _Homing:
    endstop: EndstopLine
    koid: int
    trsync: int
    rest_ticks: int
    expire_ticks: int
    active: bool = True
    triggered: bool = False


@dataclass
class Translated:
    """Result of handling one board message: MOTION responses for Tenth, replies to send back to the board,
    and plain events (text) for the log."""

    motion: list[tuple[str, dict]] = field(default_factory=list)
    replies: list[tuple[str, dict]] = field(default_factory=list)
    events: list[str] = field(default_factory=list)


class KlipperMotionAdapter:
    """Tenth MOTION messages <-> the board's real Klipper commands, for one connected board.

    Build it from the board's dictionary and a MotionLayout; it refuses (DictionaryMismatch) if the firmware lacks
    anything the layout needs. ``build_config(tenth_config)`` takes Tenth's config messages (``config_stepper``,
    ``config_pwm``, ``config_analog_in``, ``config_digital_out``) and returns the Klipper configuration with its
    CRC. ``translate(name, fields)`` turns one runtime MOTION message into Klipper commands; ``handle(name, fields)``
    turns one board message into MOTION responses plus any replies the board needs (homing keep-alive).
    ``widen`` (a callable 32->64 clock) must be set before handling clocked responses or timed sends.
    """

    def __init__(self, kd: KlipperDictionary, layout: MotionLayout, *, hz: int = MOTION_HZ):
        self.kd = kd
        self.layout = layout
        self.hz = hz
        self.report = check_dictionary(kd, layout.features(), layout.pins_used(), clock_hz=hz)
        if not self.report.ok:
            raise DictionaryMismatch(self.report.problems)
        self.adc_max = kd.constant("ADC_MAX", int)
        self.pwm_max = kd.constant("PWM_MAX", int) if "hard_pwm" in layout.features() else None
        self.adc_batched = "bytes_per_report" in kd.commands["query_analog_in"].signature
        self.widen: Callable[[int], int] = lambda c: c
        self.move_queue: MoveQueue | None = None
        self.now: Callable[[], int] | None = None  # estimated 64-bit board clock now, for slot accounting
        self._assign_oids()
        self._invert: dict[int, int] = {}
        self._outs: dict[tuple[str, int], _Out] = {}
        self._analog: dict[int, dict] = {}  # koid -> {tenth_oid, rest_ticks, scale}
        self._homing: dict[int, _Homing] = {}  # trsync koid -> homing
        self._step_clock: dict[int, int] = {}  # tenth stepper oid -> 64-bit clock of its last step
        self._drain_reported = True

    # -- oids -------------------------------------------------------------------------------------------------------

    def _assign_oids(self) -> None:
        n = 0
        self.k_stepper: dict[int, int] = {}
        self.k_endstop: dict[int, int] = {}
        self.k_trsync: dict[int, int] = {}
        self.k_tmc: dict[int, int] = {}
        self.k_pwm: dict[int, int] = {}
        self.k_analog: dict[int, int] = {}
        self.k_digital: dict[int, int] = {}
        for table, lines in (
            (self.k_stepper, self.layout.steppers),
            (self.k_endstop, self.layout.endstops),
            (self.k_trsync, self.layout.endstops),
            (self.k_tmc, [s for s in self.layout.steppers if s.tmc]),
            (self.k_analog, self.layout.analog),
            (self.k_pwm, self.layout.pwm),
            (self.k_digital, self.layout.digital),
        ):
            for ln in lines:
                table[ln.tenth_oid] = n
                n += 1
        if n > 255:
            raise KlipperError("more than 255 objects: allocate_oids count is a %c")
        self.oid_count = n

    def _line(self, kind: str, oid: int):
        lines = {"stepper": self.layout.steppers, "pwm": self.layout.pwm, "analog": self.layout.analog,
                 "digital": self.layout.digital, "endstop": self.layout.endstops}[kind]  # fmt: skip
        for ln in lines:
            if ln.tenth_oid == oid:
                return ln
        raise KlipperError(f"no {kind} with Tenth oid {oid} in the layout")

    def _ticks(self, seconds: float) -> int:
        return max(1, int(round(seconds * self.hz)))

    # -- configuration ----------------------------------------------------------------------------------------------

    def build_config(self, tenth_config: Iterable[tuple[str, Mapping]]) -> KlipperConfig:
        """Klipper configuration for these Tenth config messages. Every layout object must be configured once."""
        given: dict[tuple[str, int], Mapping] = {}
        kinds = {"config_stepper": "stepper", "config_pwm": "pwm", "config_analog_in": "analog",
                 "config_digital_out": "digital"}  # fmt: skip
        for name, f in tenth_config:
            if name not in kinds:
                raise KlipperError(f"{name!r} isn't a MOTION config message")
            key = (kinds[name], int(f["oid"]))
            if key in given:
                raise KlipperError(f"{name} for oid {key[1]} given twice")
            self._line(*key)
            given[key] = f
        for kind, lines in (("stepper", self.layout.steppers), ("pwm", self.layout.pwm),
                            ("analog", self.layout.analog), ("digital", self.layout.digital)):  # fmt: skip
            for ln in lines:
                if (kind, ln.tenth_oid) not in given:
                    raise KlipperError(f"{kind} {ln.name} (oid {ln.tenth_oid}) has no MOTION config message")
        cmds: list[tuple[str, dict]] = [("allocate_oids", {"count": self.oid_count})]
        self._invert, self._outs, self._analog = {}, {}, {}
        for s in self.layout.steppers:
            f = given[("stepper", s.tenth_oid)]
            inv = int(f["invert_dir"]) & 1
            self._invert[s.tenth_oid] = inv ^ int(s.dir.invert)
            if s.step.invert:
                raise KlipperError(f"{s.name}: an inverted step pin isn't supported")
            cmds.append(("config_stepper", {"oid": self.k_stepper[s.tenth_oid], "step_pin": s.step.name,
                         "dir_pin": s.dir.name, "invert_step": 0,
                         "step_pulse_ticks": self._ticks(self.layout.step_pulse_s)}))  # fmt: skip
        for e in self.layout.endstops:
            cmds.append(("config_endstop", {"oid": self.k_endstop[e.tenth_oid], "pin": e.pin.name,
                                            "pull_up": int(e.pin.pull_up)}))  # fmt: skip
            cmds.append(("config_trsync", {"oid": self.k_trsync[e.tenth_oid]}))
        bit_time = self._ticks(1.0 / TMC_BAUD)
        for s in self.layout.steppers:
            if s.tmc:
                if s.uart is None:
                    raise KlipperError(f"{s.name}: TMC setup needs a uart pin")
                cmds.append(("config_tmcuart", {"oid": self.k_tmc[s.tenth_oid], "rx_pin": s.uart.name,
                             "pull_up": int(s.uart.pull_up), "tx_pin": s.uart.name, "bit_time": bit_time}))  # fmt: skip
        for a in self.layout.analog:
            f = given[("analog", a.tenth_oid)]
            koid = self.k_analog[a.tenth_oid]
            cmds.append(("config_analog_in", {"oid": koid, "pin": a.pin.name}))
            count = self.layout.adc_sample_count
            scale = count * self.adc_max / 65535.0  # Tenth readings are 16-bit; Klipper's are a sum of samples
            lo16, hi16 = int(f["min_value"]), int(f["max_value"])
            if not 0 <= lo16 <= hi16 <= 65535:
                raise KlipperError(f"{a.name}: ADC window {lo16}..{hi16} isn't a 16-bit window")
            lo, hi = math.ceil(lo16 * scale), math.floor(hi16 * scale)  # never wider than the Tenth window
            if lo > hi or hi > 0xFFFF:
                raise KlipperError(f"{a.name}: ADC window {lo16}..{hi16} doesn't fit the board's ADC")
            rest = int(f["sample_ticks"])
            if rest < count * self._ticks(self.layout.adc_sample_s) * 2:
                raise KlipperError(f"{a.name}: report period too short for {count} oversamples")
            self._analog[koid] = {"tenth_oid": a.tenth_oid, "rest": rest, "scale": scale, "min": lo, "max": hi,
                                  "range": int(f["range_check_count"]), "count": count}  # fmt: skip
        for p in self.layout.pwm:
            f = given[("pwm", p.tenth_oid)]
            koid = self.k_pwm[p.tenth_oid]
            maxd, shut = int(f["max_duration"]), int(f["shutdown_value"])
            if maxd >= HALF32:
                raise KlipperError(f"{p.name}: max_duration must be under 2**31 ticks")
            if p.hardware:
                cycle = self._ticks(p.cycle_s)
                dv = self._pwm_value(65535 - shut if p.pin.invert else shut)
                cmds.append(("config_pwm_out", {"oid": koid, "pin": p.pin.name, "cycle_ticks": cycle, "value": dv,
                                                "default_value": dv, "max_duration": maxd}))  # fmt: skip
                self._outs[("pwm", p.tenth_oid)] = _Out("hard", koid, p.pin.invert, cycle, maxd, shut, shut)
            else:
                cycle = self._ticks(p.cycle_s)
                if shut not in (0, 65535):
                    raise KlipperError(f"{p.name}: software PWM can only shut down fully off or fully on")
                on = int(shut > 0) ^ int(p.pin.invert)
                cmds.append(("config_digital_out", {"oid": koid, "pin": p.pin.name, "value": on, "default_value": on,
                                                    "max_duration": maxd}))  # fmt: skip
                cmds.append(("set_digital_out_pwm_cycle", {"oid": koid, "cycle_ticks": cycle}))
                self._outs[("pwm", p.tenth_oid)] = _Out("soft", koid, p.pin.invert, cycle, maxd, shut, shut)
        for d in self.layout.digital:
            f = given[("digital", d.tenth_oid)]
            koid = self.k_digital[d.tenth_oid]
            v = int(f["value"]) & 1
            maxd = self._ticks(d.max_duration_s) if d.max_duration_s > 0 else 0
            pin_v = v ^ int(d.pin.invert)
            cmds.append(("config_digital_out", {"oid": koid, "pin": d.pin.name, "value": pin_v,
                                                "default_value": pin_v, "max_duration": maxd}))  # fmt: skip
            self._outs[("digital", d.tenth_oid)] = _Out("digital", koid, d.pin.invert, 0, maxd, v, v)
        text = [self._render(n, f) for n, f in cmds]
        crc = zlib.crc32("\n".join(text).encode()) & MASK32
        return KlipperConfig(cmds, crc, text, self.oid_count)

    def _render(self, name: str, fields: Mapping) -> str:
        """Text in this host's canonical param order (the requirement's first variant), so the CRC depends on what
        is configured, not on the order the firmware lists params in."""
        req = next(r for r in REQUIREMENTS if r.name == name)
        order = [p for p, _ in parse_format(req.variants[0])[1]]
        order += [p for p in fields if p not in order]
        return self.kd.message(name).render(fields, order)

    def _pwm_value(self, v16: int) -> int:
        assert self.pwm_max is not None
        return int(round(v16 * self.pwm_max / 65535))

    def init_commands(self, start_clock64: int, tmc: bool = False) -> list[tuple[str, dict]]:
        """After finalize: start the ADC reports at ``start_clock64`` (staggered so reports don't bunch up)."""
        out = []
        sample = self._ticks(self.layout.adc_sample_s)
        for i, (koid, a) in enumerate(sorted(self._analog.items())):
            clock = (start_clock64 + i * sample * a["count"] * 2) & MASK32
            fields = {"oid": koid, "clock": clock, "sample_ticks": sample, "sample_count": a["count"],
                      "rest_ticks": a["rest"], "min_value": a["min"], "max_value": a["max"],
                      "range_check_count": a["range"]}  # fmt: skip
            if self.adc_batched:
                fields["bytes_per_report"] = 2  # one reading per report, like Tenth's analog_in_state
            out.append(("query_analog_in", fields))
        return out

    def tmc_commands(self) -> list[tuple[int, list[tuple[str, dict]]]]:
        """Per TMC stepper: (tenth oid, [read IFCNT, three register writes, read IFCNT]). The session checks that
        IFCNT went up by exactly 3 (the driver counts good writes)."""
        out = []
        for s in self.layout.steppers:
            if not s.tmc:
                continue
            koid = self.k_tmc[s.tenth_oid]
            read = ("tmcuart_send", {"oid": koid, "write": uart_frame_bits(tmc_read_request(s.tmc.addr, TMC_IFCNT)),
                                     "read": 10})  # fmt: skip
            writes = [
                (
                    "tmcuart_send",
                    {"oid": koid, "write": uart_frame_bits(tmc_write_datagram(s.tmc.addr, r, v)), "read": 0},
                )  # fmt: skip
                for r, v in s.tmc.registers()
            ]
            out.append((s.tenth_oid, [read, *writes, read]))
        return out

    # -- MOTION -> Klipper ------------------------------------------------------------------------------------------

    def translate(self, name: str, fields: Mapping | None = None) -> list[tuple[str, dict]]:
        """One runtime MOTION message as the board's Klipper commands (names and fields; encode with ``kd``)."""
        f = dict(fields or {})
        if name.startswith("config_"):
            raise KlipperError(f"{name} goes through build_config(), before finalize_config")
        if name == "identify":
            return [("identify", {"offset": 0, "count": IDENTIFY_CHUNK})]
        if name == "get_clock":
            return [("get_clock", {})]
        if name == "heartbeat":
            return [("get_clock", {})] + self.keepalive(self.widen(int(f["clock"])))
        if name == "emergency_stop":
            return [("emergency_stop", {})]
        if name in ("set_next_step_dir", "reset_step_clock", "queue_step", "query_stepper"):
            oid = int(f["oid"])
            if oid not in self.k_stepper:
                raise KlipperError(f"{name}: no stepper with Tenth oid {oid}")
            koid = self.k_stepper[oid]
            if name == "set_next_step_dir":
                return [("set_next_step_dir", {"oid": koid, "dir": (int(f["dir"]) & 1) ^ self._invert[oid]})]
            if name == "reset_step_clock":
                self._step_clock[oid] = self.widen(int(f["clock"]))
                return [("reset_step_clock", {"oid": koid, "clock": int(f["clock"]) & MASK32})]
            if name == "query_stepper":
                return [("stepper_get_position", {"oid": koid})]
            interval, count, add = int(f["interval"]), int(f["count"]), int(f["add"])
            if count <= 0:
                raise KlipperError("queue_step count must be at least 1 (the firmware shuts down on 0)")
            if oid in self._step_clock:
                last = self._step_clock[oid] + count * interval + add * (count * (count - 1) // 2)
                self._step_clock[oid] = last
                self._take_slot(last)
                self._drain_reported = False
            return [("queue_step", {"oid": koid, "interval": interval, "count": count, "add": add})]
        if name == "endstop_home":
            return self._home(f)
        if name == "set_pwm":
            return [self._schedule(("pwm", int(f["oid"])), int(f["clock"]), int(f["value"]))]
        if name == "set_digital_out":
            return [self._schedule(("digital", int(f["oid"])), int(f["clock"]), int(f["value"]) & 1)]
        raise KlipperError(f"no Klipper translation for MOTION message {name!r}")

    def moves_done(self, now64: int) -> list[tuple[str, dict]]:
        """MOTION ``moves_done``, made on the host: Klipper's firmware sends nothing when a step queue empties, but
        the host knows each stepper's last step clock. Returns one message once every queued step is past."""
        if self._drain_reported or not self._step_clock:
            return []
        last = max(self._step_clock.values())
        if last > now64:
            return []
        self._drain_reported = True
        return [("moves_done", {"clock": last & MASK32})]

    def _take_slot(self, free_clock64: int) -> None:
        if self.move_queue is not None and self.now is not None:
            self.move_queue.take(free_clock64, self.now())

    def _schedule(self, key: tuple[str, int], clock32: int, value: int) -> tuple[str, dict]:
        out = self._outs.get(key)
        if out is None:
            raise KlipperError(f"no {key[0]} output with Tenth oid {key[1]} configured")
        clock64 = self.widen(clock32)
        if out.last_clock is not None and clock64 <= out.last_clock:
            raise KlipperError(f"{key[0]} oid {key[1]}: changes must be scheduled in time order")
        out.value, out.last_clock = value, clock64
        self._take_slot(clock64)
        return self._out_cmd(out, clock64, value)

    def _out_cmd(self, out: _Out, clock64: int, value: int) -> tuple[str, dict]:
        clock = clock64 & MASK32
        if out.kind == "hard":
            if not 0 <= value <= 65535:
                raise KlipperError("set_pwm value must be 0..65535")
            return ("queue_pwm_out", {"oid": out.koid, "clock": clock,
                                      "value": self._pwm_value(65535 - value if out.invert else value)})  # fmt: skip
        if out.kind == "soft":
            if not 0 <= value <= 65535:
                raise KlipperError("set_pwm value must be 0..65535")
            on = int(round(value * out.cycle_ticks / 65535))
            if out.invert:
                on = out.cycle_ticks - on
            return ("queue_digital_out", {"oid": out.koid, "clock": clock, "on_ticks": on})
        return ("queue_digital_out", {"oid": out.koid, "clock": clock, "on_ticks": (value & 1) ^ int(out.invert)})

    def keepalive(self, clock64: int) -> list[tuple[str, dict]]:
        """Re-send the current value of every output with a max_duration that is away from its default, at
        ``clock64`` (Klipper has no heartbeat: each such output must hear again within its max_duration)."""
        out = []
        for _key, o in sorted(self._outs.items()):
            if not o.max_duration or o.value == o.default:
                continue
            clock = clock64 if o.last_clock is None else max(clock64, o.last_clock + 1)
            o.last_clock = clock
            self._take_slot(clock)
            out.append(self._out_cmd(o, clock, o.value))
        return out

    def _home(self, f: Mapping) -> list[tuple[str, dict]]:
        oid = int(f["oid"])
        e = self._line("endstop", oid)
        koid, tr = self.k_endstop[oid], self.k_trsync[oid]
        if int(f["sample_count"]) == 0:
            h = self._homing.get(tr)
            if h is not None:
                h.active = False
            return [
                ("trsync_trigger", {"oid": tr, "reason": REASON_HOST_REQUEST}),
                (
                    "endstop_home",
                    {
                        "oid": koid,
                        "clock": 0,
                        "sample_ticks": 0,
                        "sample_count": 0,
                        "rest_ticks": 0,
                        "pin_value": 0,
                        "trsync_oid": tr,
                        "trigger_reason": 0,
                    },
                ),  # fmt: skip
            ]
        if int(f["stepper_oid"]) != e.stepper_oid:
            raise KlipperError(f"endstop {e.name} is wired to stop stepper {e.stepper_oid}, not {f['stepper_oid']}")
        clock32 = int(f["clock"]) & MASK32
        clock64 = self.widen(clock32)
        rest = self._ticks(self.layout.homing_rest_s)
        expire = self._ticks(self.layout.trsync_expire_s)
        report = self._ticks(self.layout.trsync_report_s)
        self._homing[tr] = _Homing(e, koid, tr, rest, expire)
        return [
            (
                "trsync_start",
                {"oid": tr, "report_clock": clock32, "report_ticks": report, "expire_reason": REASON_COMMS_TIMEOUT},
            ),  # fmt: skip
            ("stepper_stop_on_trigger", {"oid": self.k_stepper[e.stepper_oid], "trsync_oid": tr}),
            ("trsync_set_timeout", {"oid": tr, "clock": (clock64 + expire) & MASK32}),
            (
                "endstop_home",
                {
                    "oid": koid,
                    "clock": clock32,
                    "sample_ticks": int(f["sample_ticks"]),
                    "sample_count": int(f["sample_count"]),
                    "rest_ticks": rest,
                    "pin_value": (int(f["pin_value"]) & 1) ^ int(e.pin.invert),
                    "trsync_oid": tr,
                    "trigger_reason": REASON_ENDSTOP_HIT,
                },
            ),  # fmt: skip
        ]

    # -- Klipper -> MOTION ------------------------------------------------------------------------------------------

    def handle(self, name: str, f: Mapping) -> Translated:
        """One board message. Unknown or session-level messages pass as events."""
        r = Translated()
        if name == "clock":
            r.motion.append(("clock", {"clock": int(f["clock"])}))
        elif name == "stepper_position":
            oid = self._tenth("stepper", int(f["oid"]))
            pos = int(f["pos"])
            r.motion.append(("stepper_position", {"oid": oid, "pos": -pos if self._invert.get(oid) else pos}))
        elif name == "analog_in_state":
            a = self._analog.get(int(f["oid"]))
            if a is None:
                r.events.append(f"analog_in_state for unknown oid {f['oid']}")
                return r
            if "values" in f:
                raw = bytes(f["values"])
                sums = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw) - 1, 2)]
            else:
                sums = [int(f["value"])]
            n = len(sums)
            for i, s in enumerate(sums):
                clock = (int(f["next_clock"]) - (n - i) * a["rest"]) & MASK32
                value = min(65535, int(round(s / a["scale"])))
                r.motion.append(("analog_in_state", {"oid": a["tenth_oid"], "clock": clock, "value": value}))
        elif name == "trsync_state":
            self._trsync(f, r)
        elif name == "endstop_state":
            koid = int(f["oid"])
            h = next((h for h in self._homing.values() if h.koid == koid), None)
            if h is not None and h.triggered:
                clock = (int(f["next_clock"]) - h.rest_ticks) & MASK32
                r.motion.append(("endstop_state", {"oid": h.endstop.tenth_oid, "triggered": 1, "clock": clock}))
                h.triggered = False
            else:
                e = self._tenth("endstop", koid)
                line = self._line("endstop", e)
                pin = int(f["pin_value"]) ^ int(line.pin.invert)
                r.motion.append(("endstop_state", {"oid": e, "triggered": pin, "clock": int(f["next_clock"])}))
        elif name in ("shutdown", "is_shutdown"):
            text = f["static_string_id"]
            text = text if isinstance(text, str) else f"shutdown string {text}"
            code = SHUTDOWN_REASONS.get(text, 255)
            r.motion.append(("shutdown", {"clock": int(f.get("clock", 0)), "reason": code}))
            r.events.append(f"motion board shutdown: {text}")
            for h in self._homing.values():
                h.active = False
            self._step_clock.clear()  # every queue is gone; the next plan must reset its step clock
        else:
            r.events.append(f"{name} {dict(f)}")
        return r

    def _tenth(self, kind: str, koid: int) -> int:
        table = {"stepper": self.k_stepper, "endstop": self.k_endstop}[kind]
        for t, k in table.items():
            if k == koid:
                return t
        raise KlipperError(f"board sent a {kind} message for oid {koid}, which this host never configured")

    def _trsync(self, f: Mapping, r: Translated) -> None:
        h = self._homing.get(int(f["oid"]))
        if h is None:
            r.events.append(f"trsync_state for oid {f['oid']} with no homing")
            return
        clock64 = self.widen(int(f["clock"]))
        if int(f["can_trigger"]):
            if h.active:  # renew the deadman; if the host stops doing this, the board stops the stepper itself
                r.replies.append(
                    ("trsync_set_timeout", {"oid": h.trsync, "clock": (clock64 + h.expire_ticks) & MASK32})
                )
            return
        if not h.active and int(f["trigger_reason"]) == REASON_HOST_REQUEST:
            return
        h.active = False
        reason = int(f["trigger_reason"])
        so = h.endstop.stepper_oid
        if so in self._step_clock:  # the board dropped the rest of that stepper's queue
            self._step_clock[so] = min(self._step_clock[so], clock64)
        r.replies.append(("endstop_query_state", {"oid": h.koid}))
        r.replies.append(("endstop_home", {"oid": h.koid, "clock": 0, "sample_ticks": 0, "sample_count": 0,
                                          "rest_ticks": 0, "pin_value": 0, "trsync_oid": h.trsync,
                                          "trigger_reason": 0}))  # fmt: skip
        if reason == REASON_ENDSTOP_HIT:
            h.triggered = True  # the exact time comes with endstop_state
        else:
            why = {
                REASON_COMMS_TIMEOUT: "the host stopped renewing the homing deadman",
                REASON_PAST_END_TIME: "the move ended before the switch",
            }.get(reason, f"reason {reason}")
            r.events.append(f"homing {h.endstop.name} stopped without a trigger: {why}")
            r.motion.append(("endstop_state", {"oid": h.endstop.tenth_oid, "triggered": 0, "clock": int(f["clock"])}))

    # -- Klipper -> MOTION for host commands (the inverse, to prove nothing is lost) ---------------------------------

    def untranslate(self, name: str, f: Mapping) -> tuple[str, dict] | None:
        """The MOTION message a runtime Klipper command came from, or None for helper commands (trsync setup)."""

        def tenth(table: Mapping[int, int], koid: int) -> int:
            return next(t for t, k in table.items() if k == koid)

        if name in ("get_clock", "emergency_stop"):
            return (name, {})
        if name == "set_next_step_dir":
            oid = tenth(self.k_stepper, int(f["oid"]))
            return (name, {"oid": oid, "dir": int(f["dir"]) ^ self._invert[oid]})
        if name in ("reset_step_clock", "queue_step"):
            return (name, {**f, "oid": tenth(self.k_stepper, int(f["oid"]))})
        if name == "stepper_get_position":
            return ("query_stepper", {"oid": tenth(self.k_stepper, int(f["oid"]))})
        if name == "endstop_home":
            oid = tenth(self.k_endstop, int(f["oid"]))
            e = self._line("endstop", oid)
            if int(f["sample_count"]) == 0:
                return None
            return ("endstop_home", {"oid": oid, "stepper_oid": e.stepper_oid, "clock": int(f["clock"]),
                                     "sample_ticks": int(f["sample_ticks"]), "sample_count": int(f["sample_count"]),
                                     "pin_value": int(f["pin_value"]) ^ int(e.pin.invert)})  # fmt: skip
        if name in ("queue_pwm_out", "queue_digital_out"):
            for key, o in self._outs.items():
                if o.koid == int(f["oid"]):
                    if o.kind == "hard":
                        v = int(round(int(f["value"]) * 65535 / self.pwm_max))
                        v = 65535 - v if o.invert else v
                    elif o.kind == "soft":
                        on = int(f["on_ticks"])
                        on = o.cycle_ticks - on if o.invert else on
                        v = int(round(on * 65535 / o.cycle_ticks))
                    else:
                        v = int(f["on_ticks"]) ^ int(o.invert)
                    msg = "set_pwm" if key[0] == "pwm" else "set_digital_out"
                    return (msg, {"oid": key[1], "clock": int(f["clock"]), "value": v})
            raise KlipperError(f"no output with Klipper oid {f['oid']}")
        return None


# ---------------------------------------------------------------------------------------------------------------------
# Session: the whole connect, then forwarding


@dataclass
class _Request:
    name: str
    fields: dict
    reply: str  # response name to wait for
    match: Callable[[dict], bool] | None = None
    timeout_s: float = 0.25
    tries: int = 8
    sent: int = 0  # times it went out (each is delivered: host->board is reliable)


class MotionBoardSession:
    """Connect to a stock-Klipper motion board and keep it running. One thread; call ``poll(now)`` every few ms and
    ``receive(data, now)`` with bytes from the USB serial port; bytes to the board go to ``write``.

    States: "link" -> "identify" -> "uptime" -> "config" -> "clock" -> "init" -> "ready"; or "error" with
    ``error`` set (DictionaryMismatch, ClockError, or KlipperError, all with plain messages). Nothing is configured
    on a board whose firmware failed the checks. An already-configured board is accepted only if its config CRC
    equals the one this host would send (otherwise it must be reset first, as Klipper also requires).

    In "ready": ``send_motion(name, fields)`` translates and sends a MOTION message; ``motion`` collects MOTION
    responses from the board; ``events`` collects log lines. Clock samples continue every ``clock_period_s``.
    Only one ``get_clock`` is out at a time, and a sample whose block was resent is not used. The session owns
    clock sync: a MOTION ``get_clock`` is answered at once from the estimate, and a MOTION ``heartbeat`` sends only
    the output refreshes (send heartbeats more often than the shortest output deadman, 1 s in the default layout).
    """

    QUIET = frozenset({"stats", "config", "uptime", "identify_response", "tmcuart_response", "starting", "clock"})

    def __init__(
        self,
        write: Callable[[bytes], None],
        layout: MotionLayout,
        tenth_config: Sequence[tuple[str, Mapping]],
        *,
        hz: int = MOTION_HZ,
        clock_period_s: float = 1.0,
        fast_clock_samples: int = 8,
        clock_ready_timeout_s: float = 20.0,
        adc_start_s: float = 0.2,
        tmc_setup: bool = True,
        link_window: int = 12,
        min_lead_s: float = 0.025,
    ):
        self.layout = layout
        self.tenth_config = list(tenth_config)
        self.hz = hz
        self.clock_period_s = clock_period_s
        self.fast_clock_samples = fast_clock_samples
        self.clock_ready_timeout_s = clock_ready_timeout_s
        self.adc_start_s = adc_start_s
        self.tmc_setup = tmc_setup
        self.min_lead_s = min_lead_s
        self.link = KlipperHostLink(write, window=link_window)
        self.clock = ClockEstimator(hz)
        self.widener = ClockWidener()
        self.state = "link"
        self.error: Exception | None = None
        self.kd: KlipperDictionary | None = None
        self.adapter: KlipperMotionAdapter | None = None
        self.config: KlipperConfig | None = None
        self.report: DictionaryReport | None = None
        self.move_count = 0
        self.reconfigured = False
        self.motion: list[tuple[str, dict]] = []
        self.events: list[str] = []
        self._now = 0.0
        self._pending: _Request | None = None
        self._pending_deadline = 0.0
        self._clock_req: tuple[int, float] | None = None  # (ticket, give-up time)
        self._next_clock_at = 0.0
        self._clock_samples = 0
        self._clock_deadline = math.inf
        self._has_uptime = False
        self._started = False
        self._flow = self._run()
        self._waiting = next(self._flow)

    # -- driving ----------------------------------------------------------------------------------------------------

    def poll(self, now: float) -> None:
        self._now = max(self._now, now)
        if self.state == "error":
            return
        try:
            if not self._started:
                self._started = True
                self.link.start(self._now)
            self.link.poll(self._now)
            if self.state == "link":
                if self.link.synced:
                    self._advance(None)
                return
            self._poll_clock()
            if self.state == "ready" and self.adapter is not None and self.clock.samples:
                self.motion.extend(self.adapter.moves_done(self.clock_now()))
            if self._waiting == "wait_clock":
                if self.clock.ready:
                    self._advance(None)
                elif self._now > self._clock_deadline:
                    raise ClockError("the board's clock never settled: too few clean get_clock samples")
            if self._pending is not None and self._now >= self._pending_deadline:
                req = self._pending
                req.tries -= 1
                if req.tries <= 0:
                    raise KlipperError(f"the motion board didn't answer {req.name} (waiting for {req.reply})")
                self._send_request(req)
        except Exception as exc:  # any failure stops the session with its reason
            self._fail(exc)

    def receive(self, data: bytes, now: float) -> None:
        self._now = max(self._now, now)
        if self.state == "error":
            return
        try:
            for name, f in self.link.receive(data, self._now):
                self._on_message(name, f)
            if self.state == "link" and self.link.synced:
                self._advance(None)
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        self.state = "error"
        self.error = exc
        self.events.append(f"motion board session stopped: {exc}")

    # -- messages ---------------------------------------------------------------------------------------------------

    def _on_message(self, name: str, f: dict) -> None:
        if name == "clock":
            self._on_clock(f)
        if self.state == "ready" and self.adapter is not None and name not in self.QUIET:
            r = self.adapter.handle(name, f)
            self.motion.extend(r.motion)
            self.events.extend(r.events)
            for rn, rf in r.replies:
                self.link.send(rn, **rf)
        elif name in ("shutdown", "is_shutdown"):
            self.events.append(f"motion board is shut down: {f.get('static_string_id')}")
        req = self._pending
        if req is not None and name == req.reply and (req.match is None or req.match(f)):
            self._pending = None
            self._advance(f)

    def _on_clock(self, f: dict) -> None:
        if self._clock_req is None:
            return
        ticket, _ = self._clock_req
        self._clock_req = None
        info = self.link.sent_time(ticket)
        if info is None or info[1]:
            return  # not written yet (a late answer to an older request) or resent: the time is ambiguous
        near = self.clock.clock_at(self._now) if self.clock.samples else self.widener.reference
        c64 = self.widener.widen(int(f["clock"]), near)
        if self.clock.add_sample(info[0], self._now, c64):
            self.widener.set_reference(c64)
            self._clock_samples += 1

    def _poll_clock(self) -> None:
        if not self._has_uptime:
            return
        if self._clock_req is not None and self._now >= self._clock_req[1]:
            self._clock_req = None  # its answer was lost: ask again
        if self._clock_req is None and self._now >= self._next_clock_at:
            ticket = self.link.send("get_clock")
            self._clock_req = (ticket, self._now + 0.5)
            fast = self._clock_samples < self.fast_clock_samples
            self._next_clock_at = self._now + (self.clock_period_s / 5 if fast else self.clock_period_s)

    def _send_request(self, req: _Request) -> None:
        self._pending = req
        req.sent += 1
        self.link.send(req.name, **req.fields)
        self._pending_deadline = self._now + req.timeout_s

    def _advance(self, response) -> None:
        self._waiting = self._flow.send(response)
        if isinstance(self._waiting, _Request):
            self._send_request(self._waiting)

    # -- the connect flow -------------------------------------------------------------------------------------------

    def _run(self):
        yield "start"  # primed in __init__; resumes once the link is synced
        self.state = "identify"
        reader = IdentifyReader()
        while not reader.done:
            req = reader.request()
            resp = yield _Request("identify", req, "identify_response", lambda f, o=req["offset"]: f["offset"] == o)
            reader.feed(int(resp["offset"]), bytes(resp["data"]))
        self.kd = reader.dictionary()
        self.link.set_dictionary(self.kd)
        self.adapter = KlipperMotionAdapter(self.kd, self.layout, hz=self.hz)  # raises DictionaryMismatch
        self.report = self.adapter.report
        self.events.extend(f"firmware warning: {w}" for w in self.report.warnings)
        self.config = self.adapter.build_config(self.tenth_config)
        self.state = "uptime"
        up = yield _Request("get_uptime", {}, "uptime")
        self.widener.set_reference((int(up["high"]) << 32) | int(up["clock"]))
        self._has_uptime = True
        self.adapter.widen = self._widen
        self.state = "config"
        cfg = yield _Request("get_config", {}, "config")
        if int(cfg["is_shutdown"]):
            raise KlipperError("the motion board is in shutdown from before: reset it (power or reset button)")
        if int(cfg["is_config"]):
            if int(cfg["crc"]) != self.config.crc:
                raise KlipperError("the motion board holds a different configuration: reset it so Tenth can set it up")
            self.events.append("motion board already configured with the same settings")
        else:
            for name, f in [*self.config.commands, self.config.finalize]:
                self.link.send(name, **f)
            self.reconfigured = True
            cfg = yield _Request("get_config", {}, "config", lambda f: int(f["is_config"]) == 1, timeout_s=0.5)
            if int(cfg["crc"]) != self.config.crc:
                raise KlipperError("the board's config CRC doesn't match after configuring: a config command was lost")
        self.move_count = int(cfg["move_count"])
        self.adapter.move_queue = MoveQueue(self.move_count)
        self.adapter.now = self.clock_now
        self.state = "clock"
        self._clock_deadline = self._now + self.clock_ready_timeout_s
        yield "wait_clock"
        self.clock.check_rate()
        self.state = "init"
        for name, f in self.adapter.init_commands(self.clock_now() + int(self.adc_start_s * self.hz)):
            self.link.send(name, **f)
        if self.tmc_setup:
            for oid, cmds in self.adapter.tmc_commands():
                before = yield _Request(*cmds[0], "tmcuart_response", timeout_s=0.3)
                writes = 0
                for name, f in cmds[1:-1]:
                    req = _Request(name, f, "tmcuart_response", timeout_s=0.3)
                    yield req
                    writes += req.sent  # a resent write (its answer was lost) is counted again by the driver
                after = yield _Request(*cmds[-1], "tmcuart_response", timeout_s=0.3)
                n0 = tmc_read_reply(uart_unframe_bits(bytes(before["read"]), 8), TMC_IFCNT) & 0xFF
                n1 = tmc_read_reply(uart_unframe_bits(bytes(after["read"]), 8), TMC_IFCNT) & 0xFF
                if (n1 - n0) & 0xFF != writes & 0xFF:
                    name = self.adapter._line("stepper", oid).name
                    raise KlipperError(f"TMC2209 on {name} didn't take its settings (is motor power on?)")
        self.state = "ready"
        self.events.append(f"motion board ready: {self.kd.version}, {self.move_count} move slots")
        while True:
            yield "ready"

    def _widen(self, clock32: int) -> int:
        near = self.clock.clock_at(self._now) if self.clock.samples else self.widener.reference
        return self.widener.widen(clock32, near)

    # -- ready ------------------------------------------------------------------------------------------------------

    TIMED = frozenset({"reset_step_clock", "endstop_home", "set_pwm", "set_digital_out", "heartbeat"})

    def send_motion(self, name: str, fields: Mapping | None = None) -> list[tuple[str, dict]]:
        """Translate and send one runtime MOTION message; returns the Klipper commands sent.

        A message with a clock must reach the board at least ``min_lead_s`` before it and within the 32-bit window,
        or the firmware would shut down ("Timer too close"); such a message raises ClockError and nothing is sent.
        """
        if self.state != "ready" or self.adapter is None:
            raise KlipperError(f"the motion board isn't ready (state {self.state})")
        f = dict(fields or {})
        if name in self.TIMED and not (name == "endstop_home" and int(f.get("sample_count", 1)) == 0):
            check_schedule(self._widen(int(f["clock"])), self.clock_now(), self.hz, self.min_lead_s)
        if name == "get_clock":  # the session runs clock sync itself; answer from the estimate
            self.motion.append(("clock", {"clock": self.clock_now() & MASK32}))
            return []
        cmds = [c for c in self.adapter.translate(name, f) if c[0] != "get_clock"]
        for n, f in cmds:
            self.link.send(n, **f)
        return cmds

    def clock_now(self) -> int:
        """Estimated 64-bit board clock now."""
        return self.clock.clock_at(self._now)
