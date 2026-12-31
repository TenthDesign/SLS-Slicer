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
    sync, ADC start, buttons, TMC setup. Then it forwards MOTION messages. Driven by ``poll(now)`` and
    ``receive(data, now)``. It also works out MOTION ``moves_done`` from the board itself: once the estimated board
    clock is past a stepper's last step, it asks ``stepper_get_position`` and reports the queue drained only when
    every stepper's answer equals the count it was sent (``drain`` below).
``KlipperMotionPort``
    The print service's motion port for a stock-Klipper board (``service.MessagePort``): takes whole MOTION messages,
    checks the service's config messages against its own (``boardmap.motion_config_messages``), applies the host
    interlocks (no bed-ready before a confirmed drain, no steps while bed-ready is on) and hands back MOTION
    responses. A command the adapter refuses is dropped if it would only have turned bed-ready on; any other refusal
    sends ``emergency_stop``.

Layout: ``layout_from_profile`` builds the ``MotionLayout`` from ``boardmap.BoardMap`` (the same oids the service
sends and the same pins the wiring uses). Homing switches are Klipper endstops (``config_endstop`` + ``trsync``,
read on demand with ``endstop_query_state``, which answers with a fresh pin read). The thirteen safety inputs are
Klipper ``buttons`` (``config_buttons``, ``buttons_add``, ``buttons_query``, ``buttons_ack``; at most 8 pins per
object): the board samples them every ``buttons_rest_s``, accepts a level seen on two samples in a row, and sends
``buttons_state`` with every unacknowledged state until the host acks it. ``buttons_query``'s last argument (named
``invert``) seeds the board's idea of the current state, so the board reports at once when the pins differ from the
seed; the host uses that as its "read the inputs now": it seeds with the opposite of what it believes, and if no
report comes it asks again with the opposite seed, which differs from the real state in every bit.

Shutdowns: ``SHUTDOWN_REASONS`` maps Klipper's own shutdown strings to ``boardmap.MotionShutdown``: "Command request"
is EMERGENCY_STOP, "ADC out of range" is ADC_OUT_OF_RANGE, "Missed scheduling of next digital out event" (an
output's max_duration ran out with nothing new from the host: how a lost host shows on stock Klipper, which has no
heartbeat) is OUTPUT_TIMEOUT, and "Scheduled ... will exceed max_duration" (the host scheduled a change too late)
is MAX_DURATION_EXCEEDED.

Sources (behaviour re-implemented from documentation; Klipper is GPLv3 and none of its code is copied here):
https://www.klipper3d.org/Protocol.html, https://www.klipper3d.org/MCU_Commands.html,
https://www.klipper3d.org/Code_Overview.html, https://www.klipper3d.org/Config_Reference.html. Behaviour of the
firmware's buttons, endstop, stepper and digital-out commands was read from Klipper's src/buttons.c, src/endstop.c,
src/stepper.c and src/gpiocmds.c (read through https://the-tk.com/cgit/kutter/, a mirror of Klipper) and of the
host's buttons handling from klippy/extras/buttons.py: only the documented behaviour and the format strings were
used, no code. Each format string was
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

from .boardmap import BoardMap, MotionShutdown, motion_config_messages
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
    "KlipperMotionPort",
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
    "shutdown_reason",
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

# trsync reasons: Tenth's own numbers. The firmware only stores the first one and echoes it back.
REASON_ENDSTOP_HIT = 1
REASON_HOST_REQUEST = 2
REASON_PAST_END_TIME = 3
REASON_COMMS_TIMEOUT = 4

# Klipper's shutdown strings (the static_string_id enumeration) as MOTION shutdown reasons. Anything else is
# MotionShutdown.UNKNOWN; the text is always kept alongside in the log. Strings from Klipper's src/*.c.
_S = MotionShutdown
SHUTDOWN_REASONS: dict[str, MotionShutdown] = {
    "Command request": _S.EMERGENCY_STOP,  # emergency_stop (the host's, or the port's own interlock)
    "ADC out of range": _S.ADC_OUT_OF_RANGE,  # a thermistor left its window: the heater safety net fired
    "Missed scheduling of next digital out event": _S.OUTPUT_TIMEOUT,  # max_duration ran out: host quiet or late
    "Missed scheduling of next hard pwm event": _S.OUTPUT_TIMEOUT,
    "Scheduled digital out event will exceed max_duration": _S.MAX_DURATION_EXCEEDED,  # change scheduled too late
    "Scheduled pwm event will exceed max_duration": _S.MAX_DURATION_EXCEEDED,
    "Timer too close": _S.TIMER_TOO_CLOSE,  # a command arrived too late for its clock
    "Rescheduled timer in the past": _S.TIMER_TOO_CLOSE,
    "Stepper too far in past": _S.STEP_IN_PAST,
    "Move queue overflow": _S.MOVE_QUEUE_OVERFLOW,  # host sent more timed moves than the board has slots
    "Can't reset time when stepper active": _S.RESET_WHILE_MOVING,
    "Invalid count parameter": _S.BAD_MESSAGE,
    "Command parser error": _S.BAD_MESSAGE,  # the board couldn't parse what the host sent
    "Invalid command": _S.BAD_MESSAGE,
    "Message encode error": _S.BAD_MESSAGE,
    "update_digital_out not valid with active queue": _S.BAD_MESSAGE,
    "Can not set soft pwm cycle ticks while updates pending": _S.BAD_MESSAGE,
    "Not a valid pin": _S.BAD_CONFIG,  # a configuration the board can't carry out
    "Not a valid ADC pin": _S.BAD_CONFIG,
    "Not a valid PWM pin": _S.BAD_CONFIG,
    "Can't assign oid": _S.BAD_CONFIG,
    "Invalid oid type": _S.BAD_CONFIG,
    "oids already allocated": _S.BAD_CONFIG,
    "Already finalized": _S.BAD_CONFIG,
    "tmcuart data too large": _S.BAD_CONFIG,
    "Invalid analog_in bytes_per_report": _S.BAD_CONFIG,
    "Max of 8 buttons": _S.BAD_CONFIG,
    "Set button past maximum button count": _S.BAD_CONFIG,
    "Invalid buttons retransmit count": _S.BAD_CONFIG,
}
del _S


def shutdown_reason(text) -> MotionShutdown:
    """MOTION shutdown reason for one of Klipper's shutdown strings (or a number it couldn't name)."""
    return SHUTDOWN_REASONS.get(text, MotionShutdown.UNKNOWN) if isinstance(text, str) else MotionShutdown.UNKNOWN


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
    _req("command", "safety inputs (up to 8 per object)", "config_buttons oid=%c button_count=%c", feature="buttons"),
    _req("command", "one pin of a buttons object", "buttons_add oid=%c pos=%c pin=%u pull_up=%c", feature="buttons"),
    _req(
        "command",
        "start sampling the safety inputs; its last argument seeds the board's idea of their state",
        "buttons_query oid=%c clock=%u rest_ticks=%u retransmit_count=%c invert=%c",
        feature="buttons",
    ),  # fmt: skip
    _req("command", "acknowledge safety-input reports", "buttons_ack oid=%c count=%c", feature="buttons"),
    _req("response", "safety-input changes", "buttons_state oid=%c ack_count=%c state=%*s", feature="buttons"),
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

    Which request a reply answers: the firmware moves its "next expected" number on as soon as it accepts a block,
    then runs the block's commands (each reply is its own block, carrying that number), then sends the ack
    (Klipper's src/command.c). So ``receive_tagged`` gives each message the full host sequence number its block
    carried: a reply tagged N came from running host block N - 1 (``ticket_seq``). ``ack_tag`` is the highest number
    seen on an empty block: every reply to a block below it has been sent, so one not received by then was lost.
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
        self.ack_tag = 0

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

    def ticket_seq(self, ticket: int) -> int | None:
        """Full sequence number of the block that carried ``ticket``, or None if it isn't written yet."""
        got = self._sent.get(ticket)
        return None if got is None else got[1]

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

    def _on_seq(self, seq4: int, empty: bool) -> int | None:
        """Apply the board's "next expected" number; returns it as a full sequence number (None if stale)."""
        base = self._inflight[0].seq if self._inflight else self._next_seq
        delta = (seq4 - base) & SEQ_MASK
        full = base + delta if delta <= len(self._inflight) else None
        if empty and full is not None:
            self.ack_tag = max(self.ack_tag, full)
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
        return full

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
        return [(name, f) for _tag, name, f in self.receive_tagged(data, now)]

    def receive_tagged(self, data: bytes, now: float) -> list[tuple[int | None, str, dict]]:
        """Like ``receive``, with each message's tag: the full host sequence number its block carried (see the
        class docstring), None before sync or when the number doesn't fit the blocks in flight."""
        self._now = max(self._now, now)
        out: list[tuple[int | None, str, dict]] = []
        for seq4, payload in self._deframer.feed(data):
            if not self.synced:
                if not payload and self._probe_stage:
                    self._on_probe_reply(seq4)
                elif payload:
                    out.extend((None, n, f) for n, f in self._decode(payload))
                continue
            tag = self._on_seq(seq4, not payload)
            if payload:
                out.extend((tag, n, f) for n, f in self._decode(payload))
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
    """A switch input. With ``stepper_oid`` it is a homing switch (Klipper endstop + trsync, stops that stepper);
    without, a safety input read through Klipper's buttons."""

    tenth_oid: int
    name: str
    pin: PinSpec
    stepper_oid: int | None  # Tenth stepper oid it stops when homing; None = a buttons input

    @property
    def homing(self) -> bool:
        return self.stepper_oid is not None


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
    buttons_rest_s: float = 0.002  # sample period of the safety inputs (klippy/extras/buttons.py QUERY_TIME)
    # samples before an unacked report is resent; Klipper's own host uses 50 (buttons.py RETRANSMIT_COUNT, 0.1 s),
    # Tenth 8 (16 ms): a lost relay-feedback report must arrive again inside the Supervisor's 50 ms relay check
    buttons_retransmit: int = 8
    buttons_lead_s: float = 0.5  # a buttons_query starts this far ahead (a late one would shut the board down)
    bed_ready: str = "bed_ready"  # name of the digital line the host interlocks guard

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
            if e.homing and e.stepper_oid not in stepper_oids:
                raise KlipperError(f"endstop {e.name} stops stepper oid {e.stepper_oid}, which isn't in the layout")
        if not 1 <= self.adc_sample_count <= 255:
            raise KlipperError("adc_sample_count must be 1..255")
        if not 1 <= self.buttons_retransmit < 128:
            raise KlipperError("buttons_retransmit must be 1..127 (the firmware refuses 128 and up)")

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
        if any(not e.homing for e in self.endstops):
            f.add("buttons")
        return f


def layout_from_profile(machine=None, *, tmc: bool = True, board_map: BoardMap | None = None) -> MotionLayout:
    """The Octopus layout, built from ``boardmap.BoardMap`` so its Tenth oids are exactly the ones the print service
    sends and its pins the ones the wiring uses (job/boards.py plus ``boardmap.OCTOPUS_SAFETY_PINS``).

    Steppers with their TMC2209 UART pins; homing switches (endstops 10-13) and safety inputs (14-26, buttons) as
    ``EndstopLine``; heater outputs as software PWM (``PwmLine``); thermistors (``AnalogLine``); bed-ready and permit
    with a 1 s ``max_duration``; stepper enables (active low, no deadman). The chamber thermistor isn't configured:
    the service doesn't read it.
    """
    from ..job.profile import MachineProfile

    m = machine if machine is not None else MachineProfile()
    bm = board_map or BoardMap.for_profile(m)
    if bm.board != "octopus-v1.1":
        raise KlipperError(f"only the BTT Octopus V1.1 is set up for stock Klipper here, not {bm.board}")
    currents = {bm.build_stepper: m.build.current, bm.feed_stepper: m.feed.current}
    usteps = {bm.build_stepper: m.build.microsteps, bm.feed_stepper: m.feed.microsteps}
    for oid in bm.recoater_steppers:
        currents[oid], usteps[oid] = m.recoater.current, m.recoater.microsteps
    steppers = []
    for w in bm.wires_of("stepper"):
        setup = TmcSetup(currents[w.oid], usteps[w.oid]) if tmc else None
        steppers.append(StepperLine(w.oid, w.name, PinSpec.parse(w.pin), PinSpec.parse(w.dir_pin), setup,
                                    PinSpec.parse(w.uart_pin) if tmc else None))  # fmt: skip
    endstops = [EndstopLine(w.oid, w.name, PinSpec.parse(w.pin), w.stepper_oid) for w in bm.wires_of("endstop")]
    endstops += [EndstopLine(w.oid, w.name, PinSpec.parse(w.pin), None) for w in bm.wires_of("input")]
    pwm = [PwmLine(w.oid, w.name, PinSpec.parse(w.pin)) for w in bm.wires_of("heater")]
    analog = [AnalogLine(w.oid, w.name, PinSpec.parse(w.pin)) for w in bm.wires_of("thermistor")]
    digital = [DigitalLine(w.oid, w.name, PinSpec.parse(w.pin), w.deadman_s) for w in bm.wires_of("output")]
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
    triggered: bool = False  # the trsync fired on the switch: the exact time comes with endstop_state
    past_end_at: float | None = None  # host time the "move is over" trigger went out (the session's)


@dataclass
class _Buttons:
    """One Klipper buttons object: up to 8 safety inputs, in ``pos`` order."""

    koid: int
    lines: tuple[EndstopLine, ...]
    invert: int  # bit i set: input i is active low ("!" pin)
    raw: int | None = None  # pin levels the board last reported; None = not known yet
    ack: int = 0  # reports acknowledged since the last buttons_query (not wrapped)
    seed: int = 0  # the state the last buttons_query seeded the board with
    clock: int = 0  # 64-bit clock that buttons_query starts sampling at
    query_ticket: int | None = None  # the link ticket of that buttons_query, until a report sent after it arrives
    awaiting: bool = False  # a buttons_query is out and no report after it has been taken yet
    report_all: bool = False  # the next report goes to the service for every input, changed or not
    want: bool = False  # a fresh read is due (the board's 8-slot report queue may have overflowed)

    @property
    def mask(self) -> int:
        return (1 << len(self.lines)) - 1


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
    turns one board message into MOTION responses plus any replies the board needs (homing keep-alive, buttons acks).
    ``widen`` (a callable 32->64 clock) must be set before handling clocked responses or timed sends; ``now`` (the
    estimated 64-bit board clock) is used for slot accounting, buttons queries and the time stamp of input reports.

    Host interlocks (stock Klipper has no bed-ready rule of its own; see docs/notes/machine-safety.md). ``translate``
    raises KlipperError, and sends nothing, for:

    - ``set_digital_out`` turning bed-ready on while any stepper has steps at or after that clock, while a homing is
      running, or before the board confirmed that every stepper's queue drained (``pending``, see below);
    - ``queue_step`` while bed-ready is (scheduled) on, or a move whose first step comes before bed-ready's last
      scheduled change.

    Drain: every stepper sent steps (or a homing) is ``pending`` until ``drain_reply`` gets a ``stepper_get_position``
    answer that the session asked for after that stepper's last step clock, and the count equals what was sent
    (after a homing, which stops wherever the switch is, the board's count is taken as it is). ``moves_done`` reports
    MOTION ``moves_done`` once nothing is pending. A count that disagrees is a ``drain_failed`` stepper: it never
    drains, so bed-ready stays refused and the service's move wait runs out.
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
        self.now: Callable[[], int] | None = None  # estimated 64-bit board clock now
        self._assign_oids()
        self._invert: dict[int, int] = {}
        self._outs: dict[tuple[str, int], _Out] = {}
        self._analog: dict[int, dict] = {}  # koid -> {tenth_oid, rest_ticks, scale}
        self._homing: dict[int, _Homing] = {}  # trsync koid -> homing
        self._step_clock: dict[int, int] = {}  # tenth stepper oid -> 64-bit clock of its last step
        self._dir: dict[int, int] = {}  # tenth stepper oid -> Tenth direction of its next steps (+1 / -1)
        self._expected: dict[int, int | None] = {s.tenth_oid: None for s in layout.steppers}
        self._gen: dict[int, int] = {s.tenth_oid: 0 for s in layout.steppers}
        self.pending: set[int] = set()
        self.drain_failed: dict[int, str] = {}
        self._drain_reported = True
        self.local: list[tuple[str, dict]] = []  # MOTION responses made here (inputs answered from the last report)
        self.shutdown_text: str | None = None
        self._bed_ready = next((d.tenth_oid for d in layout.digital if d.name == layout.bed_ready), None)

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
        homing = [e for e in self.layout.endstops if e.homing]
        for table, lines in (
            (self.k_stepper, self.layout.steppers),
            (self.k_endstop, homing),
            (self.k_trsync, homing),
            (self.k_tmc, [s for s in self.layout.steppers if s.tmc]),
            (self.k_analog, self.layout.analog),
            (self.k_pwm, self.layout.pwm),
            (self.k_digital, self.layout.digital),
        ):
            for ln in lines:
                table[ln.tenth_oid] = n
                n += 1
        inputs = [e for e in self.layout.endstops if not e.homing]
        self.buttons: list[_Buttons] = []
        self.k_button: dict[int, tuple[_Buttons, int]] = {}  # tenth input oid -> (its buttons object, bit)
        for i in range(0, len(inputs), 8):  # the firmware's limit: "Max of 8 buttons" per object
            lines = tuple(inputs[i : i + 8])
            g = _Buttons(n, lines, sum(1 << b for b, e in enumerate(lines) if e.pin.invert))
            self.buttons.append(g)
            for b, e in enumerate(lines):
                self.k_button[e.tenth_oid] = (g, b)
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

    def _clock_now(self) -> int:
        return self.now() if self.now is not None else 0

    def button_group(self, koid: int) -> _Buttons | None:
        return next((g for g in self.buttons if g.koid == koid), None)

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
            if not e.homing:
                continue
            cmds.append(("config_endstop", {"oid": self.k_endstop[e.tenth_oid], "pin": e.pin.name,
                                            "pull_up": int(e.pin.pull_up)}))  # fmt: skip
            cmds.append(("config_trsync", {"oid": self.k_trsync[e.tenth_oid]}))
        for g in self.buttons:
            cmds.append(("config_buttons", {"oid": g.koid, "button_count": len(g.lines)}))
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
        """After finalize: start the ADC reports at ``start_clock64`` (staggered so reports don't bunch up), then
        add every safety input to its buttons object and start each object sampling (as Klipper's own host does,
        ``buttons_add`` and ``buttons_query`` come after the configuration and are not part of its CRC)."""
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
        rest = self._ticks(self.layout.buttons_rest_s)
        for i, g in enumerate(self.buttons):
            for pos, e in enumerate(g.lines):
                out.append(
                    ("buttons_add", {"oid": g.koid, "pos": pos, "pin": e.pin.name, "pull_up": int(e.pin.pull_up)})
                )
            g.raw = None
            out.append(self.buttons_query(g, start_clock64 + i * rest // 2 + 1))
        return out

    def buttons_query(self, g: _Buttons, clock64: int, *, retry: bool = False) -> tuple[str, dict]:
        """``buttons_query`` that makes the board report every input of ``g`` soon. The board reports once its pins
        differ from the seed in any bit, and a report carries every bit, so the seed is the opposite of what the
        host believes; with nothing known yet, the raw levels of every line reading 0 (not OK), so a machine whose
        lines mostly read OK reports at once. On ``retry`` (no report came) it is the opposite of the last seed,
        which then differs from the real pins in every bit. The board restarts its report count at 0."""
        if retry:
            seed = ~g.seed & g.mask
        elif g.raw is not None:
            seed = ~g.raw & g.mask
        else:
            seed = g.invert & g.mask
        g.seed, g.ack, g.clock, g.query_ticket = seed, 0, int(clock64), None
        g.awaiting, g.report_all, g.want = True, True, False
        return ("buttons_query", {"oid": g.koid, "clock": int(clock64) & MASK32,
                                  "rest_ticks": self._ticks(self.layout.buttons_rest_s),
                                  "retransmit_count": self.layout.buttons_retransmit, "invert": seed})  # fmt: skip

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
        """One runtime MOTION message as the board's Klipper commands (names and fields; encode with ``kd``).
        Refused commands (the interlocks in the class docstring) raise KlipperError and change nothing."""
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
                self._dir[oid] = 1 if int(f["dir"]) & 1 else -1
                return [("set_next_step_dir", {"oid": koid, "dir": (int(f["dir"]) & 1) ^ self._invert[oid]})]
            if name == "reset_step_clock":
                self._step_clock[oid] = self.widen(int(f["clock"]))
                return [("reset_step_clock", {"oid": koid, "clock": int(f["clock"]) & MASK32})]
            if name == "query_stepper":
                return [("stepper_get_position", {"oid": koid})]
            interval, count, add = int(f["interval"]), int(f["count"]), int(f["add"])
            if count <= 0:
                raise KlipperError("queue_step count must be at least 1 (the firmware shuts down on 0)")
            self._check_move(oid, interval)
            if oid in self._step_clock:
                last = self._step_clock[oid] + count * interval + add * (count * (count - 1) // 2)
                self._take_slot(last)
                self._step_clock[oid] = last
            self._note_steps(oid, self._dir.get(oid, 1) * count)
            return [("queue_step", {"oid": koid, "interval": interval, "count": count, "add": add})]
        if name == "endstop_home":
            return self._home(f)
        if name == "set_pwm":
            cmd = self._schedule(("pwm", int(f["oid"])), int(f["clock"]), int(f["value"]))
            return [] if cmd is None else [cmd]
        if name == "set_digital_out":
            oid, value = int(f["oid"]), int(f["value"]) & 1
            if oid == self._bed_ready and value:
                self._check_bed_ready_on(self.widen(int(f["clock"])))
            cmd = self._schedule(("digital", oid), int(f["clock"]), value)
            return [] if cmd is None else [cmd]
        raise KlipperError(f"no Klipper translation for MOTION message {name!r}")

    # -- host interlocks and drain bookkeeping ----------------------------------------------------------------------

    def _check_move(self, oid: int, interval: int) -> None:
        if self._bed_ready is None:
            return
        o = self._outs.get(("digital", self._bed_ready))
        if o is None:
            return
        name = self._line("stepper", oid).name
        if o.value:
            raise KlipperError(f"refused: a {name} move while bed-ready is on (turn bed-ready off first)")
        first = self._step_clock[oid] + interval if oid in self._step_clock else None
        if first is not None and o.last_clock is not None and first <= o.last_clock:
            raise KlipperError(f"refused: a {name} move that starts before bed-ready's last change")

    def _check_bed_ready_on(self, clock64: int) -> None:
        names = lambda oids: ", ".join(self._line("stepper", o).name for o in sorted(oids))  # noqa: E731
        busy = [o for o, c in self._step_clock.items() if c >= clock64]
        if busy:
            raise KlipperError(f"refused: bed-ready on while {names(busy)} still has steps queued")
        if any(h.active for h in self._homing.values()):
            raise KlipperError("refused: bed-ready on during homing")
        if self.drain_failed:
            raise KlipperError(f"refused: bed-ready on: {names(self.drain_failed)} didn't end where it was sent")
        if self.pending:
            raise KlipperError(f"refused: bed-ready on before the board confirmed {names(self.pending)} finished")

    def _note_steps(self, oid: int, delta: int | None) -> None:
        exp = self._expected.get(oid)
        self._expected[oid] = None if exp is None or delta is None else exp + delta
        self._gen[oid] = self._gen.get(oid, 0) + 1
        self.pending.add(oid)
        self._drain_reported = False

    def drain_reply(self, oid: int, pos: int, gen: int) -> list[str]:
        """A ``stepper_get_position`` answer (Tenth direction) to a query sent after the stepper's last step clock,
        when the stepper's step generation was ``gen``. Returns log lines."""
        if gen != self._gen.get(oid) or oid not in self.pending:
            return []  # steps were sent after that query: the next query decides
        exp = self._expected.get(oid)
        if exp is not None and exp != pos:
            name = self._line("stepper", oid).name
            self.drain_failed[oid] = f"{name} is at {pos} steps on the board, {exp} were sent"
            self.pending.discard(oid)
            return [f"motion board: {self.drain_failed[oid]}"]
        self._expected[oid] = pos  # after a homing the board's count is where the switch stopped it
        self.pending.discard(oid)
        return []

    def drain_due(self, oid: int) -> int | None:
        """64-bit clock after which a drain query for ``oid`` may be sent (None: no clock known, any time)."""
        return self._step_clock.get(oid)

    def moves_done(self, now64: int | None = None) -> list[tuple[str, dict]]:
        """MOTION ``moves_done``, once every stepper sent steps has been confirmed drained by the board (Klipper's
        firmware sends nothing when a queue empties). Once per batch of moves."""
        if self._drain_reported or self.pending or self.drain_failed:
            return []
        last = max(self._step_clock.values(), default=0)
        if now64 is not None and last > now64:
            return []
        self._drain_reported = True
        return [("moves_done", {"clock": last & MASK32})]

    def _take_slot(self, free_clock64: int) -> None:
        if self.move_queue is not None and self.now is not None:
            self.move_queue.take(free_clock64, self.now())

    def _schedule(self, key: tuple[str, int], clock32: int, value: int) -> tuple[str, dict] | None:
        """One output change; None for an exact repeat (same value, same clock: nothing to send)."""
        out = self._outs.get(key)
        if out is None:
            raise KlipperError(f"no {key[0]} output with Tenth oid {key[1]} configured")
        clock64 = self.widen(clock32)
        if out.last_clock is not None and clock64 <= out.last_clock:
            if clock64 == out.last_clock and value == out.value:
                return None
            raise KlipperError(f"{key[0]} oid {key[1]}: changes must be scheduled in time order")
        cmd = self._out_cmd(out, clock64, value)
        self._take_slot(clock64)
        out.value, out.last_clock = value, clock64
        return cmd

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
        if not e.homing:
            if int(f["sample_count"]) != 0:
                raise KlipperError(f"{e.name} is a safety input, not a homing switch")
            return self._read_input(e)
        koid, tr = self.k_endstop[oid], self.k_trsync[oid]
        if int(f["sample_count"]) == 0:  # stop any homing on this switch, and read the pin now
            h = self._homing.get(tr)
            out = []
            if h is not None and h.active:
                h.active = False
                out += [
                    ("trsync_trigger", {"oid": tr, "reason": REASON_HOST_REQUEST}),
                    ("endstop_home", {"oid": koid, "clock": 0, "sample_ticks": 0, "sample_count": 0, "rest_ticks": 0,
                                      "pin_value": 0, "trsync_oid": tr, "trigger_reason": 0}),
                ]  # fmt: skip
            return out + [("endstop_query_state", {"oid": koid})]
        if int(f["stepper_oid"]) != e.stepper_oid:
            raise KlipperError(f"endstop {e.name} is wired to stop stepper {e.stepper_oid}, not {f['stepper_oid']}")
        clock32 = int(f["clock"]) & MASK32
        clock64 = self.widen(clock32)
        rest = self._ticks(self.layout.homing_rest_s)
        expire = self._ticks(self.layout.trsync_expire_s)
        report = self._ticks(self.layout.trsync_report_s)
        self._homing[tr] = _Homing(e, koid, tr, rest, expire)
        self.drain_failed.pop(e.stepper_oid, None)  # homing finds the position again
        self._note_steps(e.stepper_oid, None)  # it stops wherever the switch is: the board's count decides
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

    def _read_input(self, e: EndstopLine) -> list[tuple[str, dict]]:
        """A safety input "read it now": answered from the board's last buttons report when that is known and no
        report may have been lost; otherwise a ``buttons_query`` that makes the board report again."""
        g, bit = self.k_button[e.tenth_oid]
        if g.awaiting:
            g.report_all = True
            return []  # a query is out: its report answers this too
        if g.raw is not None and not g.want:
            v = ((g.raw >> bit) & 1) ^ ((g.invert >> bit) & 1)
            self.local.append(
                ("endstop_state", {"oid": e.tenth_oid, "triggered": v, "clock": self._clock_now() & MASK32})
            )
            return []
        return [self.buttons_query(g, self._clock_now() + self._ticks(self.layout.buttons_lead_s))]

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
                self.homing_time(f, r)
            else:
                self.pin_report(f, r)
        elif name == "buttons_state":
            self._buttons(f, r)
        elif name in ("shutdown", "is_shutdown"):
            text = f["static_string_id"]
            text = text if isinstance(text, str) else f"shutdown string {text}"
            self.shutdown_text = self.shutdown_text or text
            r.motion.append(("shutdown", {"clock": int(f.get("clock", 0)), "reason": int(shutdown_reason(text))}))
            r.events.append(f"motion board shutdown: {text}")
            for h in self._homing.values():
                h.active = False
            self._step_clock.clear()  # every queue is gone; the next plan must reset its step clock
            for oid in self._expected:
                self._expected[oid] = None
        else:
            r.events.append(f"{name} {dict(f)}")
        return r

    def homing_time(self, f: Mapping, r: Translated) -> None:
        """``endstop_state`` answering the query sent when a homing trsync fired: the switch's trigger time."""
        koid = int(f["oid"])
        h = next((h for h in self._homing.values() if h.koid == koid), None)
        if h is None or not h.triggered:
            self.pin_report(f, r)
            return
        clock = (int(f["next_clock"]) - h.rest_ticks) & MASK32
        if self.now is not None:
            # The host reads this 32-bit time as the one nearest now. A trigger can't be in the future, and one
            # heard of more than half a wrap (about 12 s) late can't be told apart: then say the oldest time the
            # field carries. The service uses it only as "later moves start after", which stays true.
            now64 = self._clock_now()
            t64 = self.widen(clock)
            if t64 > now64:
                t64 -= 1 << 32
            if now64 - t64 >= HALF32:
                r.events.append(f"homing {h.endstop.name}: trigger heard of more than half a clock wrap late")
                t64 = now64 - HALF32 + 1
            clock = t64 & MASK32
        r.motion.append(("endstop_state", {"oid": h.endstop.tenth_oid, "triggered": 1, "clock": clock}))
        h.triggered = False

    def pin_report(self, f: Mapping, r: Translated) -> None:
        """``endstop_state`` answering ``endstop_query_state``: a fresh read of the pin (Klipper's endstop.c reads
        it when asked), stamped with the estimated board clock at receipt."""
        e = self._tenth("endstop", int(f["oid"]))
        line = self._line("endstop", e)
        pin = int(f["pin_value"]) ^ int(line.pin.invert)
        clock = self._clock_now() if self.now is not None else int(f["next_clock"])
        r.motion.append(("endstop_state", {"oid": e, "triggered": pin, "clock": clock & MASK32}))

    def _buttons(self, f: Mapping, r: Translated) -> None:
        """``buttons_state``, the way Klipper's host reads it (klippy/extras/buttons.py): widen the board's 8-bit
        ack count, take only the states not acknowledged yet, ack them, and report each input that changed."""
        g = self.button_group(int(f["oid"]))
        if g is None:
            r.events.append(f"buttons_state for unknown oid {f['oid']}")
            return
        diff = (int(f["ack_count"]) - g.ack) & 0xFF
        diff -= (diff & 0x80) << 1
        state = bytes(f["state"])
        new_count = g.ack + diff + len(state) - g.ack
        if new_count <= 0:
            return  # a resend of states already taken
        new = state[-new_count:]
        r.replies.append(("buttons_ack", {"oid": g.koid, "count": min(new_count, 255)}))
        g.ack += new_count
        g.awaiting = False
        now = self._clock_now() & MASK32
        for byte in new:
            raw = byte & g.mask
            for bit, line in enumerate(g.lines):
                v = ((raw >> bit) & 1) ^ ((g.invert >> bit) & 1)
                was = None if g.raw is None else ((g.raw >> bit) & 1) ^ ((g.invert >> bit) & 1)
                if g.report_all or v != was:
                    r.motion.append(("endstop_state", {"oid": line.tenth_oid, "triggered": v, "clock": now}))
            g.report_all = False
            g.raw = raw
        if len(state) >= 8:  # the board's queue holds 8 reports: a later change may not have fitted
            g.want = True
            r.events.append(f"buttons {g.koid}: a full report queue; reading the inputs again")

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
        # clock 0: the answer to trsync_trigger, which carries no time (Klipper's trsync.c); use the time now
        clock64 = self._clock_now() if int(f["clock"]) == 0 else self.widen(int(f["clock"]))
        if int(f["can_trigger"]):
            if h.active:  # renew the deadman; if the host stops doing this, the board stops the stepper itself
                r.replies.append(
                    ("trsync_set_timeout", {"oid": h.trsync, "clock": (clock64 + h.expire_ticks) & MASK32})
                )
            return
        if not h.active:
            return  # already handled, or stopped by the host
        h.active = False
        reason = int(f["trigger_reason"])
        so = h.endstop.stepper_oid
        if so in self._step_clock:  # the board dropped the rest of that stepper's queue
            self._step_clock[so] = min(self._step_clock[so], clock64)
        # as Klipper's host ends a homing: stop the trsync (its report timer runs on after firing), stop the
        # endstop, then read the endstop's wake time for the trigger time. The trsync_trigger answer is ignored.
        r.replies.append(("trsync_trigger", {"oid": h.trsync, "reason": REASON_HOST_REQUEST}))
        r.replies.append(("endstop_home", {"oid": h.koid, "clock": 0, "sample_ticks": 0, "sample_count": 0,
                                          "rest_ticks": 0, "pin_value": 0, "trsync_oid": h.trsync,
                                          "trigger_reason": 0}))  # fmt: skip
        if reason == REASON_ENDSTOP_HIT:
            h.triggered = True  # the exact time comes with endstop_state
            r.replies.append(("endstop_query_state", {"oid": h.koid}))
        else:
            why = {
                REASON_COMMS_TIMEOUT: "its deadman ran out (the board's reports or the host's renewals were lost or late)",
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


@dataclass
class _Query:
    """A runtime command whose answer may be lost on the way back (board->host isn't resent): asked again until
    the reply tagged with its block's number arrives (see ``KlipperHostLink``)."""

    name: str
    fields: dict
    reply: str  # "stepper_position" or "endstop_state"
    koid: int
    purpose: str  # "service" (forward), "drain" (check the count), "homing" (trigger time), "pin" (a fresh read)
    ticket: int = 0
    sent_at: float = 0.0
    gen: int = 0  # drain: the stepper's step generation when it was asked
    oid: int = -1  # Tenth oid (drain)
    tries: int = 0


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

    Because the board never resends its own messages, the session also asks again for anything whose answer is
    lost: position and pin queries (until the reply from that very block arrives), the end of a homing move that
    missed its switch (``trsync_trigger`` with "past end time", which the firmware always answers), a safety-input
    read that got no report (the opposite seed), and the drain check described on ``KlipperMotionAdapter``.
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
        drain_margin_s: float = 0.002,
        query_timeout_s: float = 0.25,
        max_requeries: int = 40,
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
        self.drain_margin_s = drain_margin_s
        self.query_timeout_s = query_timeout_s
        self.max_requeries = max_requeries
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
        self.queries: list[_Query] = []
        self.requeries = 0  # queries asked again because their answer was lost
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
                self._poll_ready()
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
            for tag, name, f in self.link.receive_tagged(data, self._now):
                self._on_message(tag, name, f)
            if self.queries:
                self._lost_queries()
            if self.state == "link" and self.link.synced:
                self._advance(None)
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        self.state = "error"
        self.error = exc
        self.events.append(f"motion board session stopped: {exc}")

    def next_time(self) -> float:
        """When this session next needs a ``poll`` (host time); ``math.inf`` once stopped."""
        if self.state == "error":
            return math.inf
        now = self._now
        if not self._started or self.state != "ready":
            return now + 0.002  # connecting: requests, probes and fast clock samples
        cands = [self._next_clock_at]
        if self._clock_req is not None:
            cands.append(self._clock_req[1])
        if self.link.in_flight or self.link.queued:
            cands.append(now + 0.005)
        ad = self.adapter
        if self.queries:
            cands.append(min(q.sent_at for q in self.queries) + self.query_timeout_s)
        if ad is not None and self.clock.samples:
            margin = self._drain_margin()
            for oid in ad.pending:
                due = ad.drain_due(oid)
                cands.append(now if due is None else self.clock.time_at(due + margin))
            for h in ad._homing.values():
                if h.active:
                    due = ad.drain_due(h.endstop.stepper_oid)
                    if h.past_end_at is not None:
                        cands.append(h.past_end_at + self.query_timeout_s)
                    elif due is not None:
                        cands.append(self.clock.time_at(due + margin))
            for g in ad.buttons:
                if g.want:
                    cands.append(now)
                elif g.awaiting:
                    cands.append(self._button_deadline(g))
            if ad.local:
                cands.append(now)
        return max(min(cands), now)

    # -- messages ---------------------------------------------------------------------------------------------------

    def _on_message(self, tag: int | None, name: str, f: dict) -> None:
        if name == "clock":
            self._on_clock(f)
        if self.state == "ready" and self.adapter is not None and name not in self.QUIET:
            self._on_ready_message(tag, name, f)
        elif name in ("shutdown", "is_shutdown"):
            self.events.append(f"motion board is shut down: {f.get('static_string_id')}")
        req = self._pending
        if req is not None and name == req.reply and (req.match is None or req.match(f)):
            self._pending = None
            self._advance(f)

    def _on_ready_message(self, tag: int | None, name: str, f: dict) -> None:
        ad = self.adapter
        assert ad is not None
        r = Translated()
        if name in ("stepper_position", "endstop_state"):
            q = self._match_query(tag, name, int(f["oid"]))
            if q is None:
                if name == "endstop_state":
                    return  # an answer to a query already given up on: its homing time or pin can't be trusted
                r = ad.handle(name, f)  # a position from a query asked again: the service may still use it
            elif q.purpose == "drain":
                pos = int(f["pos"])
                self.events.extend(ad.drain_reply(q.oid, -pos if ad._invert.get(q.oid) else pos, q.gen))
                return
            elif q.purpose == "homing":
                ad.homing_time(f, r)
            elif q.purpose == "pin":
                ad.pin_report(f, r)
            else:
                r = ad.handle(name, f)
        elif name == "buttons_state":
            g = ad.button_group(int(f["oid"]))
            if g is not None and g.query_ticket is not None:
                qseq = self.link.ticket_seq(g.query_ticket)
                if tag is None or qseq is None or tag <= qseq:
                    return  # sent before the board took the last buttons_query: its counts are from before
                g.query_ticket = None
            r = ad.handle(name, f)
        elif name == "trsync_state":
            r = ad.handle(name, f)
            for h in ad._homing.values():
                if not h.active:
                    h.past_end_at = None
        else:
            r = ad.handle(name, f)
        self.motion.extend(r.motion)
        self.events.extend(r.events)
        self._send_cmds(r.replies)

    def _match_query(self, tag: int | None, reply: str, koid: int) -> _Query | None:
        """The query this reply answers: the oldest one for this object whose block is the one the reply came from."""
        if tag is None:
            return None
        for q in self.queries:
            if q.reply == reply and q.koid == koid and self.link.ticket_seq(q.ticket) == tag - 1:
                self.queries.remove(q)
                return q
        return None

    def _lost_queries(self) -> None:
        """Ask again for every query whose block the board has finished (an empty block came back after it) with
        no reply, and for any query older than ``query_timeout_s`` (a cautious backstop). Not once the board is
        shut down (it answers everything with is_shutdown), and not more than ``max_requeries`` times each."""
        if self.adapter is not None and self.adapter.shutdown_text is not None:
            self.queries.clear()
            return
        done = self.link.ack_tag
        for q in list(self.queries):
            seq = self.link.ticket_seq(q.ticket)
            if seq is not None and (seq < done or self._now - q.sent_at > self.query_timeout_s):
                self.queries.remove(q)
                if q.purpose == "drain" and (self.adapter is None or q.gen != self.adapter._gen.get(q.oid)):
                    continue  # steps were sent since: a later drain query will be asked anyway
                q.tries += 1
                if q.tries > self.max_requeries:
                    self.events.append(f"motion board never answered {q.name} {q.fields} ({q.tries} tries)")
                    continue
                self.requeries += 1
                self._query(q)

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

    # -- runtime bookkeeping ----------------------------------------------------------------------------------------

    def _drain_margin(self) -> int:
        return min(self.clock.uncertainty_ticks(), int(0.1 * self.hz)) + int(self.drain_margin_s * self.hz)

    def _query(self, q: _Query) -> None:
        q.ticket = self.link.send(q.name, **q.fields)
        q.sent_at = self._now
        self.queries.append(q)

    def _send_cmds(self, cmds: Iterable[tuple[str, dict]], purpose: str = "service") -> None:
        """Send Klipper commands, keeping track of the ones whose answers matter (see ``_Query``)."""
        ad = self.adapter
        for name, f in cmds:
            if name == "stepper_get_position":
                self._query(_Query(name, dict(f), "stepper_position", int(f["oid"]), purpose))
            elif name == "endstop_query_state":
                koid = int(f["oid"])
                h = next((h for h in ad._homing.values() if h.koid == koid and h.triggered), None) if ad else None
                self._query(_Query(name, dict(f), "endstop_state", koid, "homing" if h is not None else "pin"))
            else:
                ticket = self.link.send(name, **f)
                if name == "buttons_query" and ad is not None:
                    g = ad.button_group(int(f["oid"]))
                    if g is not None:
                        g.query_ticket = ticket

    def _button_deadline(self, g: _Buttons) -> float:
        rest = self.adapter._ticks(self.layout.buttons_rest_s)
        return self.clock.time_at(g.clock + 3 * rest) + 0.1

    def _poll_ready(self) -> None:
        ad = self.adapter
        assert ad is not None
        if ad.local:
            self.motion.extend(ad.local)
            ad.local.clear()
        if ad.shutdown_text is not None:
            return  # the board answers nothing but is_shutdown now
        now64 = self.clock_now()
        margin = self._drain_margin()
        # the drain check: once the board's clock is past a stepper's last step, ask where it is
        asked = {q.oid for q in self.queries if q.purpose == "drain"}
        homing = {h.endstop.stepper_oid for h in ad._homing.values() if h.active}
        for oid in sorted(ad.pending - asked - homing):
            due = ad.drain_due(oid)
            if due is None or now64 > due + margin:
                f = {"oid": ad.k_stepper[oid]}
                self._query(_Query("stepper_get_position", f, "stepper_position", f["oid"], "drain", gen=ad._gen[oid],
                                   oid=oid))  # fmt: skip
        # a homing move that ended without its switch: tell the trsync, which answers with its state
        for h in ad._homing.values():
            if not h.active:
                continue
            due = ad.drain_due(h.endstop.stepper_oid)
            late = h.past_end_at is not None and self._now - h.past_end_at > self.query_timeout_s
            if (h.past_end_at is None and due is not None and now64 > due + margin) or late:
                h.past_end_at = self._now
                self.link.send("trsync_trigger", oid=h.trsync, reason=REASON_PAST_END_TIME)
        # safety inputs: read again when a report may have been lost, or a read got no report
        for g in ad.buttons:
            if g.want or (g.awaiting and self._now > self._button_deadline(g)):
                retry = g.awaiting and not g.want
                self._send_cmds([ad.buttons_query(g, now64 + ad._ticks(self.layout.buttons_lead_s), retry=retry)])
        self._lost_queries()
        self.motion.extend(ad.moves_done())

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
        self._send_cmds(self.adapter.init_commands(self.clock_now() + int(self.adc_start_s * self.hz)))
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
        A command the adapter's interlocks refuse raises KlipperError and nothing is sent.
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
        self._send_cmds(cmds)
        if self.adapter.local:
            self.motion.extend(self.adapter.local)
            self.adapter.local.clear()
        return cmds

    def clock_now(self) -> int:
        """Estimated 64-bit board clock now."""
        return self.clock.clock_at(self._now)


# ---------------------------------------------------------------------------------------------------------------------
# The print service's port for a stock-Klipper motion board


class KlipperMotionPort:
    """``service.MessagePort`` for the Octopus running stock Klipper firmware. Real host code, never run on a Pi.

    ``write(bytes)`` and ``read() -> bytes`` are the USB serial port to the board (``read`` must not block). The port
    makes its own ``MotionBoardSession`` (connect, checks, configuration, clock sync) from the profile's board map
    and config list, the same ones ``service.PrintService`` uses, and is ``ready`` once the session is.

    The service then talks to it in MOTION messages: ``send_message(name, fields)`` and ``poll(now)``, which feeds
    the board's bytes to the session, runs its timers and returns MOTION responses. Config messages from the service
    are checked against the port's own (a difference is an ``error``: the board was set up with the port's).
    ``heartbeat`` refreshes the deadman outputs ``refresh_lead_s`` ahead (a refresh at "now" would be too late for
    the firmware), and ``output_lead_s`` tells the service to schedule its own output changes at least that far
    ahead: a block lost three or four times in a row sits in retransmits for a few hundred milliseconds, and a
    timed command that reaches stock Klipper late shuts the board down ("Timer too close"). When the adapter refuses a command (``KlipperMotionAdapter``'s interlocks, or a command too late
    for its clock): turning bed-ready on is just dropped (the scan can't start without it); anything else sends
    ``emergency_stop``, because the board would otherwise run a sequence with a piece missing. Both are logged in
    ``refused`` and ``events``. Only the first shutdown report is passed on.
    """

    firmware_sha256 = None  # the firmware is checked from its own dictionary instead (klipper_mcu.check_dictionary)

    def __init__(
        self,
        write: Callable[[bytes], None],
        read: Callable[[], bytes],
        machine,
        *,
        board_map: BoardMap | None = None,
        layout: MotionLayout | None = None,
        refresh_lead_s: float = 0.3,
        output_lead_s: float = 0.4,
        **session_kw,
    ):
        self._write, self._read = write, read
        self.map = board_map or BoardMap.for_profile(machine)
        self.layout = layout or layout_from_profile(machine, board_map=self.map)
        self.tenth_config = motion_config_messages(machine, self.map)
        self._config = {(n, int(f["oid"])): dict(f) for n, f in self.tenth_config}
        if refresh_lead_s >= output_lead_s:
            raise KlipperError("refresh_lead_s must be shorter than output_lead_s (output changes stay in time order)")
        self.refresh_lead_s = refresh_lead_s
        self.output_lead_s = output_lead_s  # the service schedules outputs at least this far ahead
        self._session_kw = session_kw
        self.session: MotionBoardSession | None = None
        self.sessions = 0
        self.events: list[str] = []
        self.refused: list[tuple[float, str, str]] = []  # (time, MOTION message, why)
        self.error: str | None = None
        self._now = 0.0
        self._out: list[tuple[str, dict]] = []
        self._shutdown_told = False
        self._events_seen = 0

    # -- state ------------------------------------------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self.session is not None and self.session.state == "ready"

    @property
    def in_flight(self) -> int:
        return 0 if self.session is None else self.session.link.in_flight

    @property
    def queued(self) -> int:
        return 0 if self.session is None else self.session.link.queued

    def _start(self) -> None:
        self.session = MotionBoardSession(self._write, self.layout, self.tenth_config, **self._session_kw)
        self.sessions += 1
        self._events_seen = 0
        self._shutdown_told = False

    def host_reset(self) -> None:
        """The service starts a new connection. A session that stopped is started again (a board still in
        shutdown then says so); a running one carries on (the board keeps its configuration)."""
        self._out.clear()
        if self.session is not None and self.session.state == "error":
            self.error = None
            self._start()

    # -- the service's side -----------------------------------------------------------------------------------------

    def send_message(self, name: str, fields: dict) -> None:
        f = dict(fields)
        if name.startswith("config_"):
            want = self._config.get((name, int(f.get("oid", -1))))
            if want != f:
                self._set_error(f"the print service set up {name} oid {f.get('oid')} differently from the board")
            return
        if name == "identify":
            return  # the session read the board's own dictionary at connect
        s = self.session
        if s is None or s.state != "ready":
            self._refuse(name, f, "the motion board isn't set up yet", stop=False)
            return
        if name == "heartbeat":
            f = {"clock": (s.clock_now() + round(self.refresh_lead_s * s.hz)) & MASK32}
        try:
            s.send_motion(name, f)
        except (KlipperError, ClockError) as exc:
            bed_ready_on = (
                name == "set_digital_out" and int(f.get("oid", -1)) == self.map.bed_ready_out and f.get("value")
            )
            self._refuse(name, f, str(exc), stop=not bed_ready_on)
        self._collect()

    def poll(self, now: float) -> list[tuple[str, dict]]:
        self._now = max(self._now, float(now))
        if self.session is None:
            self._start()
        s = self.session
        data = self._read()
        if data:
            s.receive(data, self._now)
        s.poll(self._now)
        self._collect()
        out, self._out = self._out, []
        return out

    def next_time(self) -> float:
        if self.session is None:
            return self._now
        return self.session.next_time()

    def clock_at(self, t: float) -> int:
        """The session's estimate of the board clock (64-bit) at host time ``t``: the numbers it schedules with."""
        if self.session is None or not self.session.clock.samples:
            raise ClockError("the motion board's clock isn't known yet")
        return self.session.clock.clock_at(t)

    def time_at(self, clock64: int) -> float:
        if self.session is None or not self.session.clock.samples:
            raise ClockError("the motion board's clock isn't known yet")
        return self.session.clock.time_at(clock64)

    # -- helpers ----------------------------------------------------------------------------------------------------

    def _collect(self) -> None:
        s = self.session
        if s is None:
            return
        for name, f in s.motion:
            if name == "shutdown":
                if self._shutdown_told:
                    continue
                self._shutdown_told = True
            self._out.append((name, f))
        s.motion.clear()
        if len(s.events) > self._events_seen:
            self.events.extend(s.events[self._events_seen :])
            self._events_seen = len(s.events)
        if s.state == "error" and self.error is None:
            self._set_error(str(s.error))

    def _set_error(self, why: str) -> None:
        if self.error is None:
            self.error = why
            self.events.append(f"motion port: {why}")

    def _refuse(self, name: str, f: dict, why: str, *, stop: bool) -> None:
        self.refused.append((self._now, name, why))
        self.events.append(f"motion port refused {name}: {why}" + (" (emergency stop sent)" if stop else ""))
        s = self.session
        if stop and s is not None and s.state == "ready":
            s.link.send("emergency_stop")
