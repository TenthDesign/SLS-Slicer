"""Board protocol for the Tenth machine backend: integers, blocks, a message dictionary and a reliable link.

The byte format follows Klipper's documented MCU protocol (https://www.klipper3d.org/Protocol.html). This is a
fresh MIT implementation written from that document and from the documented behaviour of Klipper's host code; no
Klipper (GPLv3) source is copied. The message ids and dictionaries are Tenth's own (see ``commands.py``), so this is
not wire-compatible with a board that runs Klipper's firmware: only the framing and integer encoding match.

Layers, bottom up:

``encode_vlq`` / ``decode_vlq``
    Klipper's variable-length integers. Protocol.html gives the range each length covers:
    1 byte -32..95, 2 bytes -4096..12287, 3 bytes -524288..1572863, 4 bytes -67108864..201326591,
    5 bytes -2147483648..4294967295. Those ranges pin the scheme down: a value is written as base-128 digits,
    most significant first, each byte but the last has 0x80 set, and the FIRST digit alone is read as a number in
    -32..95 (a first byte whose bits 0x60 are both set is negative). n bytes therefore cover
    -2**(7n-2) .. 3 * 2**(7n-2) - 1, which is exactly the table above.
``crc16_ccitt``
    Protocol.html: "a 16bit CCITT CRC of the message block including the header bytes but excluding the trailer
    bytes". The variant Klipper uses is the LSB-first CCITT CRC with initial value 0xffff and no final xor, the same
    as AVR-LibC's ``_crc_ccitt_update`` (https://avrdudes.github.io/avr-libc/avr-libc-user-manual/group__util__crc.html)
    and the catalogue entry CRC-16/MCRF4XX, check value 0x6f91 for b"123456789"
    (https://reveng.sourceforge.io/crc-catalogue/16.htm).
``frame`` / ``Deframer``
    A block is ``len | seq | payload | crc_hi | crc_lo | 0x7e``. ``len`` counts the whole block (5..64 bytes);
    the seq byte is 0x10 | (seq & 0x0f) ("the high-order bits always contain 0x10"); the CRC goes high byte first.
    The deframer checks length, seq high bits, the trailing sync byte and the CRC; on any failure it drops bytes up to
    and including the next 0x7e and carries on, as Klipper's host does.
``Command`` / ``Dictionary``
    Typed messages. Each message is its VLQ id then its params in order; ints are VLQ, ``bytes`` params are a VLQ
    length then the raw bytes (Protocol.html: "<VLQ encoded length><n-byte contents>"). Every value is range-checked
    on encode and on decode. ``Dictionary.describe()`` is a JSON-able data dictionary like Klipper's, and
    ``Dictionary.sha256()`` hashes it so the host can check a board's firmware was built from the same list.
``Link``
    Sequence numbers, acks, naks and retransmission, modeled on Protocol.html and on Klipper's host serial queue
    (go-back-N with cumulative acks; an empty block is an ack carrying the receiver's next expected sequence; a
    repeated ack is a nak and triggers one fast retransmit; a timeout resends every unacked block, prefixed by a
    sync byte, and doubles the timeout up to a cap). Klipper's defaults are used where its host has them:
    25 ms first timeout, 5 s cap, 12 blocks in flight.

    Departure from Klipper, on purpose: Klipper only makes host->board delivery reliable, and a board->host block's
    sequence byte doubles as the ack. Here both directions are reliable, so the seq byte of a non-empty block is
    always the SENDER's own sequence and acks are always separate empty blocks. Both ends of a link must run this
    class (or firmware that follows the same rules).

    Restart (a second job on a board that stayed powered). Klipper's host lets a session start against a board whose
    sequence has moved on by taking the board's sequence from its first reply. With both directions reliable here,
    learning it from stray replies could drop a block or deliver a stale one, so the restart is an explicit
    handshake instead. ``Link.restart()`` forgets everything and sends a SYNC control block, again on each timeout
    (25 ms, doubling), and holds all data until the matching SYNC_ACK. A link that gets a SYNC resets its sequence
    numbers both ways (next to receive 0, next to send 0, and drops what it still had to send: that was the old
    session's), answers SYNC_ACK with the same nonce, and goes on. A repeat of the SYNC it just obeyed (nothing else
    heard since: the pipe keeps order, so the initiator's first block after its SYNC_ACK always arrives after any
    repeat) is only answered, never obeyed twice. Control blocks are ordinary blocks (CRC, sync byte) whose payload
    starts with byte 0x00, which no message can (no dictionary may use id 0): ``00 op nonce`` (nonce 4 bytes, big
    endian), op 1 SYNC, op 2 SYNC_ACK. Their seq byte is ignored. Data and acks that arrive during a restart are
    dropped unread. The nonce is a counter kept by the link, so a late SYNC_ACK from an earlier restart is ignored.
    The scan board firmware does the same (firmware/scan/scan_link.c); only the host starts a restart.

Limits worth knowing:

* The seq number is 4 bits, so the window must be 1..15 blocks. With an order-preserving pipe (a serial line or
  USB CDC) and a window of 15 or less, a stale retransmission can never be mistaken for a new block.
* CRC-16 catches every 1- and 2-bit error and every burst of 16 bits or less in a block; other damage slips past
  about once in 65536 damaged blocks. A block that passes the CRC but does not decode raises ``ProtocolError``
  (the caller should treat that as a fault, as Klipper's firmware does with an unknown command).
* ``Link.reset`` only forgets this end. To start a new session with a board that kept its link state, use
  ``Link.restart`` (both ends then start at sequence 0). A board that lost power starts at 0 anyway; restart works
  for both.

Everything here has only run against simulated pipes in tests. Nothing has been run against real boards.
"""

from __future__ import annotations

import hashlib
import json
import operator
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

__all__ = [
    "BLOCK_MAX",
    "BLOCK_MIN",
    "CONTROL",
    "CONTROL_SYNC",
    "CONTROL_SYNC_ACK",
    "MAX_PAYLOAD",
    "PARAM_TYPES",
    "SEQ_MASK",
    "SYNC",
    "Command",
    "Deframer",
    "Dictionary",
    "Link",
    "LinkStats",
    "ProtocolError",
    "crc16_ccitt",
    "decode_vlq",
    "encode_vlq",
    "frame",
]

# Block layout constants (Protocol.html: header 2 bytes, trailer 3 bytes, "minimum ... 5 bytes",
# "The maximum message block length is currently 64 bytes").
SYNC = 0x7E
SEQ_HIGH = 0x10  # "the high-order bits always contain 0x10"
SEQ_MASK = 0x0F  # "a 4 bit sequence number in the low-order bits"
HEADER_SIZE = 2
TRAILER_SIZE = 3
BLOCK_MIN = HEADER_SIZE + TRAILER_SIZE
BLOCK_MAX = 64
MAX_PAYLOAD = BLOCK_MAX - BLOCK_MIN  # 59 bytes of messages per block

# Link control blocks (Link.restart): payload CONTROL, op, 4-byte nonce. 0x00 is VLQ id 0, which no message may use.
CONTROL = 0x00
CONTROL_SYNC = 0x01
CONTROL_SYNC_ACK = 0x02
CONTROL_SIZE = 6

VLQ_MIN = -(2**31)
VLQ_MAX = 2**32 - 1
VLQ_MAX_BYTES = 5


class ProtocolError(ValueError):
    """Bad value, unknown message, damaged payload, or a link used outside its rules."""


# ---------------------------------------------------------------------------------------------------------------------
# Variable-length integers


def _vlq_span(nbytes: int) -> tuple[int, int]:
    """Inclusive range an ``nbytes`` encoding covers: the first base-128 digit spans -32..95."""
    unit = 1 << (7 * nbytes - 2)
    return -unit, 3 * unit - 1


_VLQ_SPANS = [_vlq_span(n) for n in range(1, VLQ_MAX_BYTES + 1)]


def encode_vlq(value: int) -> bytes:
    """Encode one integer in -2**31 .. 2**32-1 the way Klipper does (shortest form that holds it)."""
    try:
        v = operator.index(value)
    except TypeError:
        raise ProtocolError(f"VLQ value must be an integer, got {type(value).__name__}") from None
    if not VLQ_MIN <= v <= VLQ_MAX:
        raise ProtocolError(f"VLQ value {v} is outside {VLQ_MIN}..{VLQ_MAX}")
    nbytes = next(n for n, (lo, hi) in enumerate(_VLQ_SPANS, start=1) if lo <= v <= hi)
    out = bytearray(nbytes)
    for i in range(nbytes - 1, -1, -1):
        out[i] = v & 0x7F  # two's complement digits; the leading digit carries the sign
        v >>= 7
        if i != nbytes - 1:
            out[i] |= 0x80
    return bytes(out)


def decode_vlq(buf: bytes | bytearray | memoryview, pos: int = 0, signed: bool = True) -> tuple[int, int]:
    """Decode one VLQ integer starting at ``buf[pos]``; return ``(value, next_pos)``.

    ``signed=False`` reduces the result modulo 2**32, which is how Klipper reads unsigned params (a negative
    encoding of an unsigned field reads as its 32-bit two's complement). Raises ProtocolError if the buffer ends
    mid-number or the number runs past 5 bytes.
    """
    end = len(buf)
    if pos >= end:
        raise ProtocolError("buffer ended before a VLQ integer")
    c = buf[pos]
    pos += 1
    v = c & 0x7F
    if v & 0x60 == 0x60:
        v -= 0x80  # leading digit is in -32..95
    used = 1
    while c & 0x80:
        if pos >= end:
            raise ProtocolError("buffer ended in the middle of a VLQ integer")
        if used == VLQ_MAX_BYTES:
            raise ProtocolError("VLQ integer longer than 5 bytes")
        c = buf[pos]
        pos += 1
        used += 1
        v = (v << 7) | (c & 0x7F)
    if not signed:
        v &= 0xFFFFFFFF
    return v, pos


# ---------------------------------------------------------------------------------------------------------------------
# CRC and framing


def _crc_table() -> list[int]:
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1  # 0x8408 = 0x1021 bit-reversed (LSB first)
        table.append(crc)
    return table


_CRC_TABLE = _crc_table()


def crc16_ccitt(data: bytes | bytearray | memoryview) -> int:
    """Klipper's block CRC: CCITT polynomial LSB first, start 0xffff, no final xor (CRC-16/MCRF4XX)."""
    crc = 0xFFFF
    table = _CRC_TABLE
    for b in bytes(data):
        crc = (crc >> 8) ^ table[(crc ^ b) & 0xFF]
    return crc


def frame(seq: int, payload: bytes | bytearray = b"") -> bytes:
    """Wrap ``payload`` (0..59 bytes of encoded messages) in one block with sequence ``seq & 0x0f``."""
    payload = bytes(payload)
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError(f"payload of {len(payload)} bytes does not fit a {BLOCK_MAX}-byte block")
    seq = operator.index(seq)
    head = bytes((len(payload) + BLOCK_MIN, SEQ_HIGH | (seq & SEQ_MASK))) + payload
    crc = crc16_ccitt(head)
    return head + bytes((crc >> 8, crc & 0xFF, SYNC))


class Deframer:
    """Streaming block parser. Feed it bytes as they arrive; it returns whole, checked blocks.

    Bad blocks are dropped and the stream is resynced on the next 0x7e, like Klipper's host. Counters:
    ``good`` blocks returned, ``bad`` times a block failed a check, ``skipped`` bytes thrown away.
    A length byte damaged into a larger value makes the parser wait for that many bytes; the next data
    (retransmissions start with a sync byte for this reason) completes it, the check fails and it resyncs.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._resync = False
        self.good = 0
        self.bad = 0
        self.skipped = 0

    @property
    def buffered(self) -> int:
        """Bytes held waiting for the rest of a block."""
        return len(self._buf)

    def reset(self) -> None:
        self._buf.clear()
        self._resync = False

    def feed(self, data: bytes | bytearray | memoryview) -> list[tuple[int, bytes]]:
        """Add bytes; return ``[(seq, payload), ...]`` for every block completed and checked."""
        buf = self._buf
        data = bytes(data)
        if self._resync:
            i = data.find(SYNC)
            if i < 0:
                self.skipped += len(data)
                return []
            self.skipped += i + 1
            data = data[i + 1 :]
            self._resync = False
        buf += data
        out: list[tuple[int, bytes]] = []
        while len(buf) >= BLOCK_MIN:
            n = buf[0]
            if BLOCK_MIN <= n <= BLOCK_MAX and buf[1] & ~SEQ_MASK == SEQ_HIGH:
                if len(buf) < n:
                    break  # wait for the rest
                if buf[n - 1] == SYNC and crc16_ccitt(buf[: n - TRAILER_SIZE]) == (buf[n - 3] << 8 | buf[n - 2]):
                    out.append((buf[1] & SEQ_MASK, bytes(buf[HEADER_SIZE : n - TRAILER_SIZE])))
                    del buf[:n]
                    self.good += 1
                    continue
            # Bad block: drop up to and including the next sync byte.
            self.bad += 1
            i = buf.find(SYNC)
            if i < 0:
                self.skipped += len(buf)
                buf.clear()
                self._resync = True
                break
            self.skipped += i + 1
            del buf[: i + 1]
        return out


# ---------------------------------------------------------------------------------------------------------------------
# Messages

# name -> (min, max, Klipper-style format specifier for the description). "bytes" length is limited by the block.
PARAM_TYPES: dict[str, tuple[int, int, str]] = {
    "u32": (0, 2**32 - 1, "%u"),
    "i32": (-(2**31), 2**31 - 1, "%i"),
    "u16": (0, 2**16 - 1, "%hu"),
    "i16": (-(2**15), 2**15 - 1, "%hi"),
    "u8": (0, 2**8 - 1, "%c"),
    "bytes": (0, MAX_PAYLOAD, "%*s"),
}
DIRECTIONS = ("host", "mcu")  # who sends it: "host" = host->mcu command, "mcu" = mcu->host response


@dataclass(frozen=True)
class Command:
    """One message: ``id`` (VLQ, unique in its dictionary), ``name``, ``params`` as ``((name, type), ...)``.

    ``direction`` says who sends it ("host" for host->board commands, "mcu" for board->host responses). It is
    recorded in the description; encode/decode do not enforce it, so a simulated board can use the same dictionary.
    """

    id: int
    name: str
    params: tuple[tuple[str, str], ...] = ()
    direction: str = "host"

    def __post_init__(self) -> None:
        params = tuple((str(n), str(t)) for n, t in self.params)
        object.__setattr__(self, "params", params)
        if not self.name.isidentifier():
            raise ProtocolError(f"message name {self.name!r} is not an identifier")
        if not 0 <= operator.index(self.id) <= 0xFFFF:
            raise ProtocolError(f"{self.name}: id {self.id} out of range 0..65535")
        if self.direction not in DIRECTIONS:
            raise ProtocolError(f"{self.name}: direction must be one of {DIRECTIONS}")
        seen = set()
        for pname, ptype in params:
            if ptype not in PARAM_TYPES:
                raise ProtocolError(f"{self.name}.{pname}: unknown type {ptype!r}")
            if not pname.isidentifier() or pname in seen:
                raise ProtocolError(f"{self.name}: bad or repeated param name {pname!r}")
            seen.add(pname)

    @property
    def format(self) -> str:
        """Klipper-style format string, e.g. ``"queue_step oid=%c interval=%u count=%hu add=%hi"``."""
        return " ".join([self.name] + [f"{n}={PARAM_TYPES[t][2]}" for n, t in self.params])

    def describe(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "direction": self.direction,
            "params": [[n, t] for n, t in self.params],
            "format": self.format,
        }


def _check_value(cmd: Command, pname: str, ptype: str, value):
    lo, hi, _ = PARAM_TYPES[ptype]
    if ptype == "bytes":
        if not isinstance(value, bytes | bytearray | memoryview):
            raise ProtocolError(f"{cmd.name}.{pname}: expected bytes, got {type(value).__name__}")
        value = bytes(value)
        if len(value) > hi:
            raise ProtocolError(f"{cmd.name}.{pname}: {len(value)} bytes is more than {hi}")
        return value
    try:
        v = operator.index(value)
    except TypeError:
        raise ProtocolError(f"{cmd.name}.{pname}: expected an integer, got {type(value).__name__}") from None
    if not lo <= v <= hi:
        raise ProtocolError(f"{cmd.name}.{pname}={v} is outside {ptype} range {lo}..{hi}")
    return v


class Dictionary:
    """A fixed set of messages, looked up by name (encode) and by id (decode).

    ``constants`` and ``enumerations`` are optional JSON-able extras carried in the description, as Klipper's data
    dictionary carries its clock frequency and pin enumerations.
    """

    def __init__(
        self,
        commands: Iterable[Command],
        *,
        name: str = "",
        constants: Mapping[str, object] | None = None,
        enumerations: Mapping[str, Mapping[str, int]] | None = None,
    ) -> None:
        self.name = name
        self.commands: tuple[Command, ...] = tuple(commands)
        self.by_name: dict[str, Command] = {}
        self.by_id: dict[int, Command] = {}
        for cmd in self.commands:
            if cmd.name in self.by_name:
                raise ProtocolError(f"message name {cmd.name!r} used twice")
            if cmd.id in self.by_id:
                raise ProtocolError(f"message id {cmd.id} used by {self.by_id[cmd.id].name} and {cmd.name}")
            self.by_name[cmd.name] = cmd
            self.by_id[cmd.id] = cmd
        self.constants = dict(constants or {})
        self.enumerations = {k: dict(v) for k, v in (enumerations or {}).items()}
        self._ids = {cmd.name: encode_vlq(cmd.id) for cmd in self.commands}

    def __contains__(self, name: object) -> bool:
        return name in self.by_name

    def __getitem__(self, name: str) -> Command:
        return self.by_name[name]

    def __iter__(self):
        return iter(self.commands)

    def __len__(self) -> int:
        return len(self.commands)

    def encode(self, name: str, **values) -> bytes:
        """One message as bytes. Missing, unknown or out-of-range params raise ProtocolError."""
        cmd = self.by_name.get(name)
        if cmd is None:
            raise ProtocolError(f"unknown message {name!r}" + (f" in {self.name} dictionary" if self.name else ""))
        extra = set(values) - {p for p, _ in cmd.params}
        if extra:
            raise ProtocolError(f"{name}: unknown param(s) {sorted(extra)}")
        out = bytearray(self._ids[name])
        for pname, ptype in cmd.params:
            if pname not in values:
                raise ProtocolError(f"{name}: missing param {pname!r}")
            v = _check_value(cmd, pname, ptype, values[pname])
            if ptype == "bytes":
                out += encode_vlq(len(v))
                out += v
            else:
                out += encode_vlq(v)
        if len(out) > MAX_PAYLOAD:
            raise ProtocolError(f"{name}: encoded message is {len(out)} bytes, more than a block holds ({MAX_PAYLOAD})")
        return bytes(out)

    def decode(self, payload: bytes | bytearray | memoryview) -> list[tuple[str, dict]]:
        """Every message in a block payload, in order. Unknown ids, truncation and out-of-range values raise."""
        buf = bytes(payload)
        pos = 0
        out: list[tuple[str, dict]] = []
        while pos < len(buf):
            mid, pos = decode_vlq(buf, pos)
            cmd = self.by_id.get(mid)
            if cmd is None:
                raise ProtocolError(f"unknown message id {mid}" + (f" in {self.name} dictionary" if self.name else ""))
            values: dict = {}
            for pname, ptype in cmd.params:
                v, pos = decode_vlq(buf, pos)
                if ptype == "bytes":
                    if not 0 <= v <= len(buf) - pos:
                        raise ProtocolError(f"{cmd.name}.{pname}: length {v} runs past the end of the block")
                    values[pname] = buf[pos : pos + v]
                    pos += v
                else:
                    lo, hi, _ = PARAM_TYPES[ptype]
                    if not lo <= v <= hi:
                        raise ProtocolError(f"{cmd.name}.{pname}={v} decoded outside {ptype} range {lo}..{hi}")
                    values[pname] = v
            out.append((cmd.name, values))
        return out

    def describe(self) -> dict:
        """JSON-able data dictionary (format "tenth-mcu-dictionary", version 1)."""
        return {
            "format": "tenth-mcu-dictionary",
            "version": 1,
            "name": self.name,
            "messages": [cmd.describe() for cmd in self.commands],
            "constants": self.constants,
            "enumerations": self.enumerations,
        }

    def canonical_json(self) -> bytes:
        """The description as compact, key-sorted UTF-8 JSON: the bytes the hashes are taken over."""
        return json.dumps(self.describe(), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()

    def sha256(self) -> str:
        """Hex SHA-256 of ``canonical_json()``. Equal hashes mean the same messages, ids, types and order."""
        return hashlib.sha256(self.canonical_json()).hexdigest()

    def crc32(self) -> int:
        """CRC-32 of ``canonical_json()``, small enough for a u32 protocol field."""
        return zlib.crc32(self.canonical_json()) & 0xFFFFFFFF

    @classmethod
    def from_description(cls, desc: Mapping) -> Dictionary:
        """Rebuild a dictionary from ``describe()`` output (for example one read back from a board)."""
        if desc.get("format") != "tenth-mcu-dictionary" or desc.get("version") != 1:
            raise ProtocolError("not a tenth-mcu-dictionary version 1 description")
        try:
            cmds = [
                Command(int(m["id"]), str(m["name"]), tuple((str(n), str(t)) for n, t in m["params"]), m["direction"])
                for m in desc["messages"]
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(f"malformed dictionary description: {exc}") from None
        return cls(
            cmds,
            name=str(desc.get("name", "")),
            constants=desc.get("constants") or {},
            enumerations=desc.get("enumerations") or {},
        )


# ---------------------------------------------------------------------------------------------------------------------
# Reliable link


@dataclass
class _Sent:
    seq: int  # full (unwrapped) sequence number
    block: bytes


@dataclass
class LinkStats:
    blocks_sent: int = 0
    retransmits: int = 0
    fast_retransmits: int = 0
    timeouts: int = 0
    acks_sent: int = 0
    acks_received: int = 0
    naks_received: int = 0
    out_of_order: int = 0
    bad_acks: int = 0
    messages_sent: int = 0
    messages_received: int = 0
    syncs_sent: int = 0  # SYNC blocks written by restart() and its retries
    syncs_obeyed: int = 0  # SYNCs from the peer that reset this end
    syncs_repeated: int = 0  # repeats of a SYNC already obeyed (answered only)
    syncs_completed: int = 0  # restarts that got their SYNC_ACK
    dropped_while_syncing: int = 0  # data or ack blocks that arrived during a restart
    bad_control: int = 0  # control blocks that made no sense here (malformed, stale nonce)


class Link:
    """Reliable, ordered message delivery over a byte pipe that may drop, damage or split data.

    ``write(bytes)`` is called with whole blocks (a retransmission burst starts with one 0x7e). The link never
    blocks or sleeps: the caller feeds incoming bytes to ``receive`` and calls ``poll`` regularly (every few ms) with
    the current time in seconds, or passes ``clock`` (for example ``time.monotonic``) once.

    * ``send(name, **values)`` encodes and checks the message now, then queues it.
    * ``flush()`` packs queued messages into blocks (greedy, up to 59 bytes each) while fewer than ``window`` blocks
      are unacknowledged. ``poll`` and ``receive`` flush too.
    * ``receive(data)`` returns the new messages, each exactly once and in send order, and writes an ack.
    * ``poll(now_s)`` resends every unacked block once ``retransmit_s`` passes with no progress; each further
      timeout doubles the wait up to ``max_retransmit_s``. Progress resets it.

    With the window full, ``send`` keeps queueing (``queued`` grows) and nothing new is written until an ack frees a
    slot. ``idle`` is True when nothing is queued or unacknowledged. ``receive`` raising ProtocolError (a block that
    passed its CRC but does not decode) leaves the link unusable until ``reset`` or ``restart``. ``restart()``
    starts a new session with a peer that may still hold an old one (see the module docstring); while it waits,
    ``syncing`` is True, ``send`` still queues, and nothing but the SYNC is written. Not thread-safe: use one thread.
    """

    def __init__(
        self,
        dictionary: Dictionary,
        write: Callable[[bytes], None],
        *,
        window: int = 12,
        retransmit_s: float = 0.025,
        max_retransmit_s: float = 5.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        window = operator.index(window)
        if not 1 <= window <= SEQ_MASK:
            raise ProtocolError(f"window must be 1..{SEQ_MASK} blocks (4-bit sequence numbers), got {window}")
        if not 0 < retransmit_s <= max_retransmit_s:
            raise ProtocolError("need 0 < retransmit_s <= max_retransmit_s")
        if 0 in dictionary.by_id:
            raise ProtocolError("message id 0 is reserved for link control blocks")
        self.dictionary = dictionary
        self._write = write
        self.window = window
        self.retransmit_s = float(retransmit_s)
        self.max_retransmit_s = float(max_retransmit_s)
        self._clock = clock
        self.stats = LinkStats()
        self._nonce = 0  # the last restart's nonce; kept across resets so a late SYNC_ACK can't match a new one
        self.reset()

    def reset(self) -> None:
        """Forget all link state at this end only (the peer is not told: see ``restart``). Queued messages are
        dropped."""
        self._now = 0.0
        self._queue: deque[bytes] = deque()
        self._reset_sequences()
        self._deframer = Deframer()
        self._syncing = False
        self._obeyed_sync = False  # this end was reset by a peer's SYNC ...
        self._heard = False  # ... and has heard a data or ack block since (so another SYNC is a new session)

    def _reset_sequences(self) -> None:
        self._inflight: deque[_Sent] = deque()
        self._next_seq = 0  # next sequence to put on a new block
        self._rx_expected = 0  # next sequence we accept from the peer
        self._fast_rtx_base: int | None = None
        self._rto = self.retransmit_s
        self._deadline: float | None = None

    def restart(self, now_s: float | None = None) -> None:
        """Start a new session: forget everything here, then ask the peer to reset too (SYNC) and hold all data
        until it answers. Messages sent after this call go out once the SYNC_ACK arrives, from sequence 0."""
        last = self._now
        self.reset()
        self._now = last  # time only moves forward, so a retry doesn't fire at once
        now = self._time(now_s)
        self._nonce = (self._nonce + 1) & 0xFFFFFFFF
        self._syncing = True
        self._write_control(CONTROL_SYNC, self._nonce)
        self.stats.syncs_sent += 1
        self._deadline = now + self._rto

    @property
    def syncing(self) -> bool:
        """True from ``restart()`` until the peer's SYNC_ACK."""
        return self._syncing

    def _write_control(self, op: int, nonce: int, lead_sync: bool = False) -> None:
        block = frame(0, bytes((CONTROL, op)) + int(nonce).to_bytes(4, "big"))
        self._write(bytes((SYNC,)) + block if lead_sync else block)

    # -- state ------------------------------------------------------------------------------------------------------

    @property
    def queued(self) -> int:
        """Messages waiting for room in the window."""
        return len(self._queue)

    @property
    def in_flight(self) -> int:
        """Blocks sent and not yet acknowledged (a SYNC waiting for its SYNC_ACK counts as one)."""
        return len(self._inflight) + (1 if self._syncing else 0)

    @property
    def window_full(self) -> bool:
        return len(self._inflight) >= self.window

    @property
    def idle(self) -> bool:
        return not self._queue and not self._inflight and not self._syncing

    @property
    def deframer(self) -> Deframer:
        return self._deframer

    def _time(self, now_s: float | None) -> float:
        if now_s is not None:
            self._now = max(self._now, float(now_s))
        elif self._clock is not None:
            self._now = max(self._now, float(self._clock()))
        return self._now

    # -- sending ----------------------------------------------------------------------------------------------------

    def send(self, name: str, **values) -> None:
        """Encode one message now (errors raise here) and queue it for the next block."""
        self._queue.append(self.dictionary.encode(name, **values))
        self.stats.messages_sent += 1

    def flush(self, now_s: float | None = None) -> int:
        """Write as many new blocks as the window allows. Returns how many were written."""
        now = self._time(now_s)
        written = 0
        if self._syncing:
            return 0  # data waits for the SYNC_ACK
        while self._queue and len(self._inflight) < self.window:
            payload = bytearray()
            while self._queue and len(payload) + len(self._queue[0]) <= MAX_PAYLOAD:
                payload += self._queue.popleft()
            block = frame(self._next_seq, payload)
            if not self._inflight:
                self._deadline = now + self._rto
            self._inflight.append(_Sent(self._next_seq, block))
            self._next_seq += 1
            self._write(block)
            self.stats.blocks_sent += 1
            written += 1
        return written

    def _retransmit(self) -> None:
        # One write per block (the first led by a sync byte, as Klipper's host does) so a lossy pipe loses blocks,
        # not whole bursts.
        for i, s in enumerate(self._inflight):
            self._write(bytes((SYNC,)) + s.block if i == 0 else s.block)
        self.stats.retransmits += len(self._inflight)

    def poll(self, now_s: float | None = None) -> None:
        """Resend on timeout, then flush. Call often."""
        now = self._time(now_s)
        if self._syncing:
            if self._deadline is not None and now >= self._deadline:
                self._write_control(CONTROL_SYNC, self._nonce, lead_sync=True)
                self.stats.syncs_sent += 1
                self.stats.timeouts += 1
                self._rto = min(self._rto * 2.0, self.max_retransmit_s)
                self._deadline = now + self._rto
            return
        if self._inflight and self._deadline is not None and now >= self._deadline:
            self.stats.timeouts += 1
            self._retransmit()
            self._rto = min(self._rto * 2.0, self.max_retransmit_s)
            self._deadline = now + self._rto
            self._fast_rtx_base = None
        self.flush()

    def _on_ack(self, seq4: int, now: float) -> None:
        self.stats.acks_received += 1
        base = self._inflight[0].seq if self._inflight else self._next_seq
        advance = (seq4 - base) & SEQ_MASK
        if advance > len(self._inflight):
            self.stats.bad_acks += 1  # acks something never sent (stale or damaged): ignore
            return
        if advance == 0:
            if self._inflight:
                self.stats.naks_received += 1
                if self._fast_rtx_base != base:  # one fast retransmit per stall, like Klipper's ignore_nak_seq
                    self._fast_rtx_base = base
                    self.stats.fast_retransmits += 1
                    self._retransmit()
                    self._deadline = now + self._rto
            return
        for _ in range(advance):
            self._inflight.popleft()
        self._rto = self.retransmit_s
        self._fast_rtx_base = None
        self._deadline = now + self._rto if self._inflight else None

    # -- receiving --------------------------------------------------------------------------------------------------

    def receive(self, data: bytes | bytearray | memoryview, now_s: float | None = None) -> list[tuple[str, dict]]:
        """Take incoming bytes; return newly delivered messages in order. Writes one ack if any data block came."""
        now = self._time(now_s)
        delivered: list[tuple[str, dict]] = []
        ack_due = False  # accepted a block and not acked it yet
        nak_sent = False
        for seq4, payload in self._deframer.feed(data):
            if payload[:1] == bytes((CONTROL,)):
                if ack_due:  # the ack for the session that may be ending goes first
                    self._send_ack()
                    ack_due = False
                if self._on_control(payload, now):
                    nak_sent = False
                continue
            if self._syncing:
                self.stats.dropped_while_syncing += 1  # the old session's, or ahead of our SYNC_ACK
                continue
            self._heard = True
            if not payload:
                self._on_ack(seq4, now)
                continue
            if seq4 == self._rx_expected & SEQ_MASK:
                messages = self.dictionary.decode(payload)  # a CRC-good block that won't decode is a real fault
                self._rx_expected += 1
                delivered.extend(messages)
                ack_due = True
                continue
            # A predecessor was lost, or this is a duplicate of a block already delivered: drop it and repeat the
            # current ack. If an ack for this call's progress is due, send that first, so the repeat reads as a nak.
            self.stats.out_of_order += 1
            if ack_due:
                self._send_ack()
                ack_due = False
            if not nak_sent:
                self._send_ack()
                nak_sent = True
        if ack_due:
            self._send_ack()
        self.stats.messages_received += len(delivered)
        self.flush()
        return delivered

    def _on_control(self, payload: bytes, now: float) -> bool:
        """Handle one control block. Returns True if this end's sequences were reset."""
        if len(payload) != CONTROL_SIZE or payload[1] not in (CONTROL_SYNC, CONTROL_SYNC_ACK):
            self.stats.bad_control += 1
            return False
        op, nonce = payload[1], int.from_bytes(payload[2:6], "big")
        if op == CONTROL_SYNC_ACK:
            if self._syncing and nonce == self._nonce:
                self._syncing = False
                self._rto = self.retransmit_s
                self._deadline = None
                self.stats.syncs_completed += 1
            else:
                self.stats.bad_control += 1  # a late answer to an earlier restart, or one never asked for
            return False
        reset = not (self._obeyed_sync and not self._heard)
        if reset:
            if not self._syncing:
                self._queue.clear()  # the old session's messages
            self._reset_sequences()
            if self._syncing:
                self._deadline = now + self._rto
            self._obeyed_sync = True
            self.stats.syncs_obeyed += 1
        else:
            self.stats.syncs_repeated += 1
        self._heard = False
        self._write_control(CONTROL_SYNC_ACK, nonce)
        return reset

    def _send_ack(self) -> None:
        self._write(frame(self._rx_expected, b""))
        self.stats.acks_sent += 1
