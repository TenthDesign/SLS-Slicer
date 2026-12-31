"""Board protocol: VLQ ints, CRC, blocks, the deframer, the two dictionaries and the reliable link.

Everything runs against simulated pipes. These tests say the byte format and the link logic hold together; they do
not say a real USB/serial line or real firmware behaves this way.
"""

import json
import random
from collections import deque

import numpy as np
import pytest

from xeroform.machine.commands import (
    MOTION,
    MOTION_CRC32,
    MOTION_DESCRIPTION,
    MOTION_HZ,
    MOTION_SHA256,
    SCAN,
    SCAN_DESCRIPTION,
    SCAN_SHA256,
    SCAN_TICK_HZ,
    LayerState,
    SegKind,
)
from xeroform.machine.protocol import (
    BLOCK_MAX,
    MAX_PAYLOAD,
    PARAM_TYPES,
    SYNC,
    Command,
    Deframer,
    Dictionary,
    Link,
    ProtocolError,
    crc16_ccitt,
    decode_vlq,
    encode_vlq,
    frame,
)

# ---------------------------------------------------------------------------------------------------------------------
# VLQ

# Protocol.html, "Variable Length Quantities": the integer range each encoded length covers.
DOC_VLQ_TABLE = [
    (1, -32, 95),
    (2, -4096, 12287),
    (3, -524288, 1572863),
    (4, -67108864, 201326591),
    (5, -2147483648, 4294967295),
]

# Worked by hand from the documented rule (base-128 digits, most significant first, 0x80 on all but the last byte,
# the first digit in -32..95).
VLQ_VECTORS = [
    (0, "00"),
    (1, "01"),
    (95, "5f"),
    (96, "8060"),
    (127, "807f"),
    (128, "8100"),
    (-1, "7f"),
    (-32, "60"),
    (-33, "ff5f"),
    (-4096, "e000"),
    (12287, "df7f"),
    (12288, "80e000"),
    (-4097, "ffdf7f"),
    (7458, "ba22"),
    (331, "824b"),
    (2**31 - 1, "87ffffff7f"),
    (2**32 - 1, "8fffffff7f"),
    (-(2**31), "f880808000"),
]


@pytest.mark.parametrize("value,hexstr", VLQ_VECTORS)
def test_vlq_vectors(value, hexstr):
    assert encode_vlq(value).hex() == hexstr
    assert decode_vlq(bytes.fromhex(hexstr)) == (value, len(hexstr) // 2)


@pytest.mark.parametrize("nbytes,lo,hi", DOC_VLQ_TABLE)
def test_vlq_lengths_match_klipper_table(nbytes, lo, hi):
    assert len(encode_vlq(lo)) == nbytes
    assert len(encode_vlq(hi)) == nbytes
    if nbytes < 5:
        assert len(encode_vlq(lo - 1)) == nbytes + 1
        assert len(encode_vlq(hi + 1)) == nbytes + 1
    for v in (lo, hi, lo + 1, hi - 1, 0):
        assert decode_vlq(encode_vlq(v)) == (v, len(encode_vlq(v)))


def test_vlq_every_one_and_two_byte_string():
    # Every 1-byte string is canonical and decodes into -32..95.
    seen = set()
    for c in range(128):
        v, pos = decode_vlq(bytes([c]))
        assert pos == 1 and -32 <= v <= 95 and encode_vlq(v) == bytes([c])
        seen.add(v)
    assert seen == set(range(-32, 96))
    # Every 2-byte string decodes; the canonical ones are exactly the 2-byte range minus the 1-byte range.
    canonical = set()
    for c0 in range(0x80, 0x100):
        for c1 in range(0x80):
            v, pos = decode_vlq(bytes([c0, c1]))
            assert pos == 2 and -4096 <= v <= 12287
            if encode_vlq(v) == bytes([c0, c1]):
                canonical.add(v)
            else:
                assert -32 <= v <= 95  # only short values have a longer, non-canonical spelling
    assert canonical == set(range(-4096, 12288)) - set(range(-32, 96))


def test_vlq_random_round_trip():
    rng = random.Random(1)
    values = [rng.randint(-(2**31), 2**32 - 1) for _ in range(20000)]
    values += [rng.randint(-5000, 13000) for _ in range(5000)]
    for _, lo, hi in DOC_VLQ_TABLE:
        values += [lo - 1, lo, lo + 1, hi - 1, hi, hi + 1]
    values = [v for v in values if -(2**31) <= v <= 2**32 - 1]
    buf = b"".join(encode_vlq(v) for v in values)  # also checks back-to-back parsing
    pos = 0
    out = []
    while pos < len(buf):
        v, pos = decode_vlq(buf, pos)
        out.append(v)
    assert out == values


def test_vlq_accepts_numpy_ints_and_unsigned_reading():
    assert encode_vlq(np.int64(7458)) == encode_vlq(7458)
    assert encode_vlq(np.uint32(2**32 - 1)) == encode_vlq(2**32 - 1)
    assert decode_vlq(encode_vlq(-1), signed=False) == (0xFFFFFFFF, 1)
    assert decode_vlq(encode_vlq(2**32 - 1), signed=False)[0] == 2**32 - 1


@pytest.mark.parametrize("bad", [2**32, -(2**31) - 1, 2**40, 1.0, 0.5, "1", None, b"\x01"])
def test_vlq_rejects_out_of_range_and_non_ints(bad):
    with pytest.raises(ProtocolError):
        encode_vlq(bad)


@pytest.mark.parametrize("raw", ["", "80", "ff", "8080", "8080808080", "808080808000"])
def test_vlq_decode_rejects_truncated_or_overlong(raw):
    with pytest.raises(ProtocolError):
        decode_vlq(bytes.fromhex(raw))


def test_vlq_decode_from_offset():
    buf = b"\xaa\xbb" + encode_vlq(12288) + b"\x01"
    assert decode_vlq(buf, 2) == (12288, 5)
    assert decode_vlq(buf, 5) == (1, 6)


# ---------------------------------------------------------------------------------------------------------------------
# CRC


def avr_libc_crc_ccitt_update(crc, data):
    """The "equivalent C code" printed in AVR-LibC's util/crc16.h docs for _crc_ccitt_update, in Python."""
    data ^= crc & 0xFF
    data = (data ^ (data << 4)) & 0xFF
    return (((data << 8) | (crc >> 8)) ^ (data >> 4) ^ (data << 3)) & 0xFFFF


def bitwise_crc(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def test_crc_catalogue_check_value():
    # reveng CRC catalogue, CRC-16/MCRF4XX: check=0x6f91, residue=0x0000.
    assert crc16_ccitt(b"123456789") == 0x6F91
    assert crc16_ccitt(b"") == 0xFFFF
    c = crc16_ccitt(b"123456789")
    assert crc16_ccitt(b"123456789" + bytes((c & 0xFF, c >> 8))) == 0x0000


def test_crc_matches_avr_libc_and_bitwise_forms():
    rng = random.Random(2)
    for n in list(range(0, 70)) + [200, 1000]:
        data = bytes(rng.randrange(256) for _ in range(n))
        crc = 0xFFFF
        for b in data:
            crc = avr_libc_crc_ccitt_update(crc, b)
        assert crc16_ccitt(data) == crc == bitwise_crc(data)
    assert crc16_ccitt(bytearray(b"abc")) == crc16_ccitt(memoryview(b"abc")) == crc16_ccitt(b"abc")


def test_crc_catches_every_single_and_double_bit_flip_in_a_full_block():
    blk = frame(3, bytes(range(MAX_PAYLOAD)))
    body = blk[:-3]
    good = crc16_ccitt(body)
    nbits = len(body) * 8
    for i in range(nbits):
        b = bytearray(body)
        b[i // 8] ^= 1 << (i % 8)
        assert crc16_ccitt(b) != good
    rng = random.Random(3)
    for _ in range(3000):
        i, j = rng.sample(range(nbits), 2)
        b = bytearray(body)
        b[i // 8] ^= 1 << (i % 8)
        b[j // 8] ^= 1 << (j % 8)
        assert crc16_ccitt(b) != good


# ---------------------------------------------------------------------------------------------------------------------
# Blocks


def test_frame_layout():
    blk = frame(0, b"")
    assert len(blk) == 5 and blk[0] == 5 and blk[1] == 0x10 and blk[-1] == SYNC
    assert blk[2:4] == crc16_ccitt(blk[:2]).to_bytes(2, "big")
    blk = frame(0x1B, b"\x01\x02\x03")
    assert blk[0] == 8 and blk[1] == 0x1B and blk[2:5] == b"\x01\x02\x03"
    assert int.from_bytes(blk[5:7], "big") == crc16_ccitt(blk[:5])
    for seq in range(40):
        assert frame(seq, b"x")[1] == 0x10 | (seq & 0x0F)


def test_frame_size_limit():
    assert len(frame(0, bytes(MAX_PAYLOAD))) == BLOCK_MAX == 64
    with pytest.raises(ProtocolError):
        frame(0, bytes(MAX_PAYLOAD + 1))


def make_blocks(n, rng, max_payload=MAX_PAYLOAD):
    """n blocks with unique payloads (the first 4 bytes are the index), some containing sync bytes."""
    blocks = []
    for i in range(n):
        extra = bytes(rng.choice([SYNC, rng.randrange(256)]) for _ in range(rng.randrange(max_payload - 3)))
        blocks.append((i & 0x0F, i.to_bytes(4, "big") + extra))
    return blocks


def test_deframer_whole_byte_by_byte_and_random_chunks():
    rng = random.Random(4)
    blocks = make_blocks(300, rng)
    stream = b"".join(frame(s, p) for s, p in blocks)
    assert Deframer().feed(stream) == blocks
    d = Deframer()
    out = []
    for b in stream:
        out += d.feed(bytes([b]))
    assert out == blocks and d.bad == 0 and d.skipped == 0 and d.buffered == 0
    d = Deframer()
    out = []
    pos = 0
    while pos < len(stream):
        n = rng.randrange(1, 100)
        out += d.feed(stream[pos : pos + n])
        pos += n
    assert out == blocks


def test_deframer_ignores_extra_sync_bytes():
    rng = random.Random(5)
    blocks = make_blocks(50, rng)
    stream = b"".join(b"\x7e" * rng.randrange(3) + frame(s, p) for s, p in blocks)
    assert Deframer().feed(stream) == blocks


def index_of(payload):
    return int.from_bytes(payload[:4], "big")


def check_recovery(out, blocks, damaged):
    """No phantom or altered blocks, order kept, and only damaged blocks or the one right after each are lost."""
    got = [index_of(p) for _, p in out]
    assert got == sorted(got)
    for (s, p), i in zip(out, got):
        assert (s, p) == blocks[i]
    lost = set(range(len(blocks))) - set(got)
    assert damaged <= lost
    assert lost <= damaged | {i + 1 for i in damaged}
    return lost


def test_deframer_noise_between_blocks():
    rng = random.Random(6)
    blocks = make_blocks(400, rng)
    pieces = []
    noisy = set()
    for i, (s, p) in enumerate(blocks):
        if i and rng.random() < 0.3:
            noise = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 80)))
            if rng.random() < 0.5:
                noise += b"\x7e"  # a sync after noise (as a retransmission sends) protects the next block
            else:
                noisy.add(i)  # without one the next block may be eaten while resyncing
            pieces.append(noise)
        pieces.append(frame(s, p))
    stream = b"".join(pieces)
    d = Deframer()
    out = []
    for i in range(0, len(stream), 7):
        out += d.feed(stream[i : i + 7])
    got = {index_of(p) for _, p in out}
    lost = set(range(len(blocks))) - got
    assert lost <= noisy
    assert [index_of(p) for _, p in out] == sorted(got)
    assert all(blocks[index_of(p)] == (s, p) for s, p in out)
    assert d.bad > 0 and d.skipped > 0


def test_deframer_flipped_bits():
    rng = random.Random(7)
    blocks = make_blocks(500, rng)
    damaged = set()
    pieces = []
    for i, (s, p) in enumerate(blocks):
        blk = bytearray(frame(s, p))
        if rng.random() < 0.15 and (i - 1) not in damaged:
            for _ in range(rng.randrange(1, 4)):
                k = rng.randrange(len(blk) * 8)
                blk[k // 8] ^= 1 << (k % 8)
            damaged.add(i)
        pieces.append(bytes(blk))
    stream = b"".join(pieces) + frame(0, b"\xff\xff\xff\xffend")  # trailer flushes any wait on a bad length
    d = Deframer()
    out = []
    for b in stream:
        out += d.feed(bytes([b]))
    assert out[-1] == (0, b"\xff\xff\xff\xffend")
    lost = check_recovery(out[:-1], blocks, damaged)
    assert len(lost) < 1.6 * len(damaged)  # most damage costs only the damaged block


def test_deframer_dropped_and_inserted_bytes():
    rng = random.Random(8)
    blocks = make_blocks(500, rng)
    damaged = set()
    pieces = []
    for i, (s, p) in enumerate(blocks):
        blk = bytearray(frame(s, p))
        if rng.random() < 0.15 and (i - 1) not in damaged:
            k = rng.randrange(len(blk))
            if rng.random() < 0.5:
                del blk[k]
            else:
                blk.insert(k, rng.randrange(256))
            damaged.add(i)
        pieces.append(bytes(blk))
    stream = b"".join(pieces) + frame(0, b"\xff\xff\xff\xffend")
    out = Deframer().feed(stream)
    assert out[-1] == (0, b"\xff\xff\xff\xffend")
    check_recovery(out[:-1], blocks, damaged)


def test_deframer_pure_noise_makes_no_blocks():
    rng = random.Random(9)
    d = Deframer()
    for _ in range(200):
        assert d.feed(bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))) == []
    # and it still reads a good block afterwards, once a sync has passed
    assert d.feed(b"\x7e" + frame(9, b"ok") + frame(10, b"ok2"))[-1] == (10, b"ok2")


def test_deframer_rejects_bad_headers():
    good = frame(1, b"abc")
    bad_len = bytes([BLOCK_MAX + 1]) + good[1:]
    bad_seq = good[:1] + bytes([0x21]) + good[2:]
    bad_sync = good[:-1] + b"\x00"
    for blk in (bad_len, bad_seq, bad_sync):
        d = Deframer()
        assert d.feed(blk + good) in ([], [(1, b"abc")])
        assert d.bad >= 1


# ---------------------------------------------------------------------------------------------------------------------
# The two dictionaries, checked against MACHINE_SPEC.md word for word

SPEC_MOTION = [
    ("identify", "host", []),
    ("get_clock", "host", []),
    ("heartbeat", "host", [("clock", "u32")]),
    ("emergency_stop", "host", []),
    ("config_stepper", "host", [("oid", "u8"), ("invert_dir", "u8")]),
    ("set_next_step_dir", "host", [("oid", "u8"), ("dir", "u8")]),
    ("reset_step_clock", "host", [("oid", "u8"), ("clock", "u32")]),
    ("queue_step", "host", [("oid", "u8"), ("interval", "u32"), ("count", "u16"), ("add", "i16")]),
    (
        "endstop_home",
        "host",
        [
            ("oid", "u8"),
            ("stepper_oid", "u8"),
            ("clock", "u32"),
            ("sample_ticks", "u32"),
            ("sample_count", "u8"),
            ("pin_value", "u8"),
        ],
    ),
    ("config_pwm", "host", [("oid", "u8"), ("max_duration", "u32"), ("shutdown_value", "u16")]),
    ("set_pwm", "host", [("oid", "u8"), ("clock", "u32"), ("value", "u16")]),
    (
        "config_analog_in",
        "host",
        [
            ("oid", "u8"),
            ("sample_ticks", "u32"),
            ("min_value", "u16"),
            ("max_value", "u16"),
            ("range_check_count", "u8"),
        ],
    ),
    ("config_digital_out", "host", [("oid", "u8"), ("value", "u8")]),
    ("set_digital_out", "host", [("oid", "u8"), ("clock", "u32"), ("value", "u8")]),
    ("query_stepper", "host", [("oid", "u8")]),
    ("clock", "mcu", [("clock", "u32")]),
    ("endstop_state", "mcu", [("oid", "u8"), ("triggered", "u8"), ("clock", "u32")]),
    ("analog_in_state", "mcu", [("oid", "u8"), ("clock", "u32"), ("value", "u16")]),
    ("stepper_position", "mcu", [("oid", "u8"), ("pos", "i32")]),
    ("shutdown", "mcu", [("clock", "u32"), ("reason", "u8")]),
    ("moves_done", "mcu", [("clock", "u32")]),
]

SPEC_SCAN = [
    ("identify", "host", []),
    ("get_clock", "host", []),
    ("heartbeat", "host", [("clock", "u32")]),
    ("emergency_stop", "host", []),
    (
        "scan_config",
        "host",
        [("max_power", "u16"), ("watchdog_ticks", "u32"), ("dwell_limit_ticks", "u32"), ("dwell_move", "u16")],
    ),
    ("layer_begin", "host", [("layer", "u32"), ("segments", "u32"), ("crc", "u32")]),
    ("seg", "host", [("kind", "u8"), ("x", "u16"), ("y", "u16"), ("ticks", "u32"), ("power", "u16")]),
    ("layer_commit", "host", [("layer", "u32")]),
    ("arm", "host", [("layer", "u32")]),
    ("disarm", "host", []),
    ("layer_start", "host", [("layer", "u32"), ("clock", "u32")]),
    ("abort", "host", []),
    ("clock", "mcu", [("clock", "u32")]),
    ("layer_state", "mcu", [("layer", "u32"), ("state", "u8"), ("done", "u32")]),
    ("fault", "mcu", [("code", "u8"), ("clock", "u32")]),
]


@pytest.mark.parametrize("d,spec", [(MOTION, SPEC_MOTION), (SCAN, SPEC_SCAN)])
def test_dictionaries_match_spec(d, spec):
    assert [(c.id, c.name, c.direction, list(c.params)) for c in d] == [
        (i, n, dr, p) for i, (n, dr, p) in enumerate(spec, start=1)
    ]


def test_constants_and_enums():
    assert MOTION_HZ == 180_000_000 and SCAN_TICK_HZ == 100_000
    assert MOTION_DESCRIPTION["constants"]["CLOCK_FREQ"] == MOTION_HZ
    assert SCAN_DESCRIPTION["constants"]["CLOCK_FREQ"] == SCAN_TICK_HZ
    assert [int(k) for k in SegKind] == [0, 1, 2] and SegKind.MARK == 1
    assert [int(s) for s in LayerState] == list(range(7)) and LayerState.ABORTED == 6
    assert SCAN_DESCRIPTION["enumerations"]["layer_state"]["RUNNING"] == 3


def test_klipper_style_formats():
    # Same specifiers as https://www.klipper3d.org/MCU_Commands.html uses for these commands.
    assert MOTION["queue_step"].format == "queue_step oid=%c interval=%u count=%hu add=%hi"
    assert MOTION["set_next_step_dir"].format == "set_next_step_dir oid=%c dir=%c"
    assert MOTION["reset_step_clock"].format == "reset_step_clock oid=%c clock=%u"
    assert MOTION["stepper_position"].format == "stepper_position oid=%c pos=%i"


def random_value(rng, ptype):
    lo, hi, _ = PARAM_TYPES[ptype]
    if ptype == "bytes":
        return bytes(rng.randrange(256) for _ in range(rng.randrange(20)))
    r = rng.random()
    if r < 0.15:
        return lo
    if r < 0.3:
        return hi
    if r < 0.5:
        return rng.randint(max(lo, -200), min(hi, 200))
    return rng.randint(lo, hi)


@pytest.mark.parametrize("d", [MOTION, SCAN], ids=["motion", "scan"])
def test_every_message_round_trips(d):
    rng = random.Random(10)
    for cmd in d:
        for _ in range(300):
            values = {n: random_value(rng, t) for n, t in cmd.params}
            payload = d.encode(cmd.name, **values)
            assert payload[: len(encode_vlq(cmd.id))] == encode_vlq(cmd.id)
            assert d.decode(payload) == [(cmd.name, values)]


@pytest.mark.parametrize("d", [MOTION, SCAN], ids=["motion", "scan"])
def test_boundaries_and_out_of_range(d):
    for cmd in d:
        lo_vals = {n: PARAM_TYPES[t][0] for n, t in cmd.params}
        hi_vals = {n: PARAM_TYPES[t][1] for n, t in cmd.params}
        for vals in (lo_vals, hi_vals):
            p = d.encode(cmd.name, **vals)
            assert len(p) <= MAX_PAYLOAD
            assert d.decode(p) == [(cmd.name, vals)]
        for n, t in cmd.params:
            lo, hi, _ = PARAM_TYPES[t]
            for bad in (lo - 1, hi + 1, 1.5, "3", None):
                with pytest.raises(ProtocolError):
                    d.encode(cmd.name, **{**lo_vals, n: bad})


def test_missing_unknown_and_bad_names():
    with pytest.raises(ProtocolError, match="missing"):
        MOTION.encode("queue_step", oid=1, interval=2, count=3)
    with pytest.raises(ProtocolError, match="unknown param"):
        MOTION.encode("get_clock", oid=1)
    with pytest.raises(ProtocolError, match="unknown message"):
        MOTION.encode("seg", kind=0, x=0, y=0, ticks=1, power=0)  # a SCAN message
    with pytest.raises(ProtocolError, match="unknown message id"):
        MOTION.decode(encode_vlq(99))
    with pytest.raises(ProtocolError, match="unknown message id"):
        SCAN.decode(encode_vlq(0))


def test_decode_rejects_truncation_and_out_of_range():
    p = MOTION.encode("queue_step", oid=200, interval=4_000_000_000, count=65535, add=-32768)
    for k in range(1, len(p)):
        with pytest.raises(ProtocolError):
            MOTION.decode(p[:k])
    # oid is u8 on the wire; a well-formed VLQ of 256 there must not slip through
    with pytest.raises(ProtocolError, match="outside u8"):
        MOTION.decode(encode_vlq(MOTION["query_stepper"].id) + encode_vlq(256))
    with pytest.raises(ProtocolError, match="outside u32"):
        MOTION.decode(encode_vlq(MOTION["heartbeat"].id) + encode_vlq(-1))
    with pytest.raises(ProtocolError, match="outside i16"):
        MOTION.decode(encode_vlq(MOTION["queue_step"].id) + bytes([1, 1, 1]) + encode_vlq(40000))


def test_several_messages_per_payload():
    rng = random.Random(11)
    msgs = []
    payload = b""
    while True:
        cmd = rng.choice(SCAN.commands)
        values = {n: random_value(rng, t) for n, t in cmd.params}
        enc = SCAN.encode(cmd.name, **values)
        if len(payload) + len(enc) > MAX_PAYLOAD:
            break
        payload += enc
        msgs.append((cmd.name, values))
    assert len(msgs) > 2
    assert SCAN.decode(payload) == msgs
    assert SCAN.decode(b"") == []


BLOB = Dictionary(
    [
        Command(1, "blob", (("tag", "u8"), ("data", "bytes"))),
        Command(2, "pair", (("a", "bytes"), ("b", "i32")), "mcu"),
    ],
    name="test",
)


def test_bytes_params_are_length_prefixed():
    assert BLOB.encode("blob", tag=5, data=b"abc") == b"\x01\x05\x03abc"
    assert BLOB.decode(b"\x01\x05\x03abc") == [("blob", {"tag": 5, "data": b"abc"})]
    assert BLOB.encode("blob", tag=0, data=bytearray()) == b"\x01\x00\x00"
    biggest = MAX_PAYLOAD - 3  # id + tag + 1-byte length
    assert BLOB.decode(BLOB.encode("blob", tag=1, data=bytes(biggest)))[0][1]["data"] == bytes(biggest)
    with pytest.raises(ProtocolError):
        BLOB.encode("blob", tag=1, data=bytes(biggest + 1))  # message would not fit a block
    with pytest.raises(ProtocolError):
        BLOB.encode("blob", tag=1, data="text")
    with pytest.raises(ProtocolError, match="runs past"):
        BLOB.decode(b"\x01\x05\x09abc")
    with pytest.raises(ProtocolError, match="runs past"):
        BLOB.decode(b"\x01\x05\x7fabc")  # negative length
    rng = random.Random(12)
    for _ in range(200):
        a = bytes(rng.randrange(256) for _ in range(rng.randrange(40)))
        b = rng.randint(-(2**31), 2**31 - 1)
        assert BLOB.decode(BLOB.encode("pair", a=a, b=b)) == [("pair", {"a": a, "b": b})]


def test_command_and_dictionary_validation():
    with pytest.raises(ProtocolError):
        Command(1, "x", (("a", "float"),))
    with pytest.raises(ProtocolError):
        Command(1, "x", (("a", "u8"), ("a", "u8")))
    with pytest.raises(ProtocolError):
        Command(1, "not a name")
    with pytest.raises(ProtocolError):
        Command(1, "x", (), "board")
    with pytest.raises(ProtocolError):
        Dictionary([Command(1, "a"), Command(1, "b")])
    with pytest.raises(ProtocolError):
        Dictionary([Command(1, "a"), Command(2, "a")])


def test_descriptions_are_json_and_hashes_detect_changes():
    for d, desc, sha in ((MOTION, MOTION_DESCRIPTION, MOTION_SHA256), (SCAN, SCAN_DESCRIPTION, SCAN_SHA256)):
        text = json.dumps(desc)
        back = Dictionary.from_description(json.loads(text))
        assert back.sha256() == sha == d.sha256()
        assert [c.format for c in back] == [c.format for c in d]
    assert MOTION_SHA256 != SCAN_SHA256
    assert MOTION_CRC32 == MOTION.crc32() and 0 <= MOTION_CRC32 < 2**32
    # Any change to a type, a name, the order or a constant changes the hash.
    base = Dictionary([Command(1, "a", (("x", "u8"),)), Command(2, "b")])
    for other in (
        Dictionary([Command(1, "a", (("x", "u16"),)), Command(2, "b")]),
        Dictionary([Command(1, "a", (("y", "u8"),)), Command(2, "b")]),
        Dictionary([Command(2, "a", (("x", "u8"),)), Command(1, "b")]),
        Dictionary([Command(1, "a", (("x", "u8"),)), Command(2, "b", (), "mcu")]),
        Dictionary([Command(1, "a", (("x", "u8"),)), Command(2, "b")], constants={"CLOCK_FREQ": 1}),
    ):
        assert other.sha256() != base.sha256()
    with pytest.raises(ProtocolError):
        Dictionary.from_description({"format": "klipper", "version": 1, "messages": []})
    with pytest.raises(ProtocolError):
        Dictionary.from_description({"format": "tenth-mcu-dictionary", "version": 1, "messages": [{"id": 1}]})


def test_dictionary_hashes_are_pinned():
    # Pinned on purpose: if this fails, the board message list changed. Rebuild both firmwares from the new list
    # and update these values in the same change.
    assert MOTION_SHA256 == "f16405bcd5533261c23554112fff60ca3fd614b5048440f109af4b5ceff5c5e5"
    assert SCAN_SHA256 == "5b815ecfa1e17543db3ea543921d8f87c11658bbfb7ba317d5906f4b32bdc9b3"  # scan_config + dwell_move


# ---------------------------------------------------------------------------------------------------------------------
# Link


class Pipe:
    """One direction of a simulated serial line: FIFO, with optional loss, damage and latency (fixed seed)."""

    def __init__(self, rng, drop=0.0, corrupt=0.0, byte_drop=0.0, dup=0.0, latency=(0.0005, 0.003)):
        self.rng = rng
        self.drop, self.corrupt, self.byte_drop, self.dup = drop, corrupt, byte_drop, dup
        self.latency = latency
        self.now = 0.0
        self.q = deque()
        self.last = 0.0
        self.writes = []
        self.dropped = self.corrupted = 0

    def write(self, data):
        self.writes.append(bytes(data))
        rng = self.rng
        if rng.random() < self.drop:
            self.dropped += 1
            return
        data = bytearray(data)
        if rng.random() < self.corrupt:
            self.corrupted += 1
            for _ in range(rng.randrange(1, 4)):
                k = rng.randrange(len(data) * 8)
                data[k // 8] ^= 1 << (k % 8)
        if len(data) > 1 and rng.random() < self.byte_drop:
            self.corrupted += 1
            del data[rng.randrange(len(data))]
        copies = 2 if rng.random() < self.dup else 1
        for _ in range(copies):
            self.last = max(self.last, self.now + rng.uniform(*self.latency))  # never reorders
            self.q.append((self.last, bytes(data)))

    def take(self, now):
        out = bytearray()
        while self.q and self.q[0][0] <= now:
            out += self.q.popleft()[1]
        return bytes(out)


def random_message(rng, d, direction):
    cmd = rng.choice([c for c in d if c.direction == direction])
    return cmd.name, {n: random_value(rng, t) for n, t in cmd.params}


def run_pair(seed, n_each=600, window=12, drop=0.2, corrupt=0.05, byte_drop=0.0, dup=0.0, d=MOTION, limit_s=600.0):
    """Host and board links over two lossy pipes; random messages both ways. Returns what each side got."""
    rng = random.Random(seed)
    ab = Pipe(random.Random(seed + 1000), drop, corrupt, byte_drop, dup)
    ba = Pipe(random.Random(seed + 2000), drop, corrupt, byte_drop, dup)
    host = Link(d, ab.write, window=window)
    board = Link(d, ba.write, window=window)
    to_board = [random_message(rng, d, "host") for _ in range(n_each)]
    to_host = [random_message(rng, d, "mcu") for _ in range(n_each)]
    got_board, got_host = [], []
    ia = ib = 0
    t = 0.0
    dt = 0.0005
    while t < limit_s:
        t += dt
        ab.now = ba.now = t
        # bursts of sends at random moments, like a planner filling queues
        if ia < n_each and rng.random() < 0.3:
            for _ in range(rng.randrange(1, 12)):
                if ia < n_each:
                    host.send(to_board[ia][0], **to_board[ia][1])
                    ia += 1
        if ib < n_each and rng.random() < 0.3:
            for _ in range(rng.randrange(1, 6)):
                if ib < n_each:
                    board.send(to_host[ib][0], **to_host[ib][1])
                    ib += 1
        data = ab.take(t)
        if data:
            got_board += board.receive(data, t)
        data = ba.take(t)
        if data:
            got_host += host.receive(data, t)
        host.poll(t)
        board.poll(t)
        assert host.in_flight <= window and board.in_flight <= window
        if ia == ib == n_each and host.idle and board.idle and not ab.q and not ba.q:
            break
    else:
        raise AssertionError(f"link did not finish within {limit_s} simulated seconds")
    assert got_board == to_board, "host->board messages lost, repeated or reordered"
    assert got_host == to_host, "board->host messages lost, repeated or reordered"
    return host, board, ab, ba, t


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_link_survives_drops_and_corruption(seed):
    host, board, ab, ba, t = run_pair(seed)
    assert ab.dropped > 50 and ab.corrupted > 10 and ba.dropped > 50  # the pipe really was bad
    assert host.stats.retransmits > 0 and board.stats.retransmits > 0
    assert board.deframer.bad > 0 and host.deframer.bad > 0
    assert host.stats.messages_received == board.stats.messages_sent


@pytest.mark.parametrize("seed", [7, 8])
def test_link_long_run_scan_board(seed):
    host, board, ab, ba, t = run_pair(seed, n_each=5000, d=SCAN)
    assert host.stats.blocks_sent > 300 and ab.dropped > 200


@pytest.mark.parametrize("window", [1, 2, 15])
def test_link_any_window(window):
    run_pair(seed=20 + window, n_each=250, window=window, d=SCAN)


def test_link_survives_dropped_bytes_and_duplicates():
    host, board, *_ = run_pair(seed=30, n_each=400, drop=0.1, corrupt=0.03, byte_drop=0.05, dup=0.1)
    assert board.stats.out_of_order > 0  # duplicates arrived and were thrown away


def test_link_clean_pipe_needs_no_retransmits():
    host, board, ab, ba, t = run_pair(seed=40, n_each=400, drop=0.0, corrupt=0.0)
    assert host.stats.retransmits == board.stats.retransmits == 0
    assert host.deframer.bad == board.deframer.bad == 0


def test_link_packs_messages_into_full_blocks():
    out = []
    link = Link(SCAN, out.append, window=15)
    rng = random.Random(41)
    sent = []
    for _ in range(40):
        v = dict(kind=1, x=rng.randrange(65536), y=rng.randrange(65536), ticks=rng.randrange(1, 10**6), power=500)
        sent.append(SCAN.encode("seg", **v))
        link.send("seg", **v)
    link.flush(0.0)
    assert all(len(b) <= BLOCK_MAX for b in out)
    payloads = [p for _, p in Deframer().feed(b"".join(out))]
    assert b"".join(payloads) == b"".join(sent)  # nothing split across blocks, order kept
    # greedy: no block could have taken the next message as well
    i = 0
    for p in payloads[:-1]:
        n = 0
        while n < len(p):
            n += len(sent[i])
            i += 1
        assert n == len(p) and len(p) + len(sent[i]) > MAX_PAYLOAD
    assert len(payloads) < 40 / 3


def test_link_window_full_and_retransmit_timing():
    out = []
    link = Link(MOTION, out.append, window=4, retransmit_s=0.025, max_retransmit_s=0.1)
    big = dict(oid=1, interval=4_000_000_000, count=60000, add=-30000)
    per_block = MAX_PAYLOAD // len(MOTION.encode("queue_step", **big))
    for _ in range(per_block * 10):
        link.send("queue_step", **big)
    link.poll(0.0)
    assert len(out) == 4 and link.in_flight == 4 and link.window_full
    assert link.queued == per_block * 6
    first = list(out)
    link.poll(0.02)
    assert len(out) == 4  # nothing new while the window is full and the timer has not fired
    link.poll(0.025)
    assert out[4:] == [b"\x7e" + first[0]] + first[1:]  # every unacked block, led by a sync byte
    # back-off: 0.05 then 0.1 then capped at 0.1
    fires = []
    t = 0.025
    while t < 0.6:
        t = round(t + 0.001, 6)
        n = len(out)
        link.poll(t)
        if len(out) > n:
            fires.append(t)
    assert fires[:4] == pytest.approx([0.075, 0.175, 0.275, 0.375], abs=0.0015)  # 1 ms poll grid
    assert link.stats.timeouts >= 5 and link.in_flight == 4
    # an ack for 2 blocks frees 2 slots: exactly 2 new blocks go out, and the timer resets
    n = len(out)
    link.receive(frame(2, b""), 0.6)
    assert link.in_flight == 4 and len(out) == n + 2
    seqs = [Deframer().feed(b)[0][0] for b in out[n:]]
    assert seqs == [4, 5]
    n = len(out)
    link.poll(0.6 + 0.024)
    assert len(out) == n
    link.poll(0.6 + 0.025)
    assert len(out) == n + 4


def test_link_window_limits():
    for bad in (0, 16, -1):
        with pytest.raises(ProtocolError):
            Link(MOTION, lambda b: None, window=bad)
    Link(MOTION, lambda b: None, window=15)
    with pytest.raises(ProtocolError):
        Link(MOTION, lambda b: None, retransmit_s=0.0)
    with pytest.raises(ProtocolError):
        Link(MOTION, lambda b: None, retransmit_s=1.0, max_retransmit_s=0.5)


def test_link_nak_fast_retransmit_once_per_stall():
    out = []
    link = Link(MOTION, out.append, window=8)
    for i in range(8):
        link.send("heartbeat", clock=i)
        link.flush(0.0)
    assert len(out) == 8
    link.receive(frame(0, b""), 0.001)  # repeated ack 0 = nak
    assert len(out) == 16 and link.stats.fast_retransmits == 1
    link.receive(frame(0, b""), 0.002)
    assert len(out) == 16 and link.stats.naks_received == 2  # ignored: already retransmitted for this stall
    link.receive(frame(3, b""), 0.003)  # progress
    assert link.in_flight == 5
    link.receive(frame(3, b""), 0.004)  # new stall: fast retransmit again
    assert link.stats.fast_retransmits == 2 and len(out) == 16 + 5


def test_link_ignores_acks_for_unsent_blocks():
    out = []
    link = Link(MOTION, out.append)
    link.send("get_clock")
    link.flush(0.0)
    link.receive(frame(5, b""), 0.001)
    assert link.in_flight == 1 and link.stats.bad_acks == 1
    link.receive(frame(1, b""), 0.002)
    assert link.idle
    link.receive(frame(1, b""), 0.003)  # duplicate ack with nothing in flight: harmless
    assert link.idle and len(out) == 1


def test_receiver_drops_duplicates_and_out_of_order_and_naks():
    out = []
    rx = Link(MOTION, out.append)
    blk = [frame(i, MOTION.encode("heartbeat", clock=i)) for i in range(5)]
    assert rx.receive(blk[0]) == [("heartbeat", {"clock": 0})]
    assert out[-1] == frame(1, b"")
    assert rx.receive(blk[0]) == []  # duplicate: dropped, re-acked
    assert out[-1] == frame(1, b"")
    n = len(out)
    assert rx.receive(blk[1] + blk[3] + blk[4]) == [("heartbeat", {"clock": 1})]
    assert out[n:] == [frame(2, b""), frame(2, b"")]  # progress ack, then one repeat (nak) for the gap
    assert rx.receive(blk[2] + blk[3] + blk[4]) == [("heartbeat", {"clock": c}) for c in (2, 3, 4)]
    assert rx.stats.out_of_order == 3


def test_link_sequence_wraps_many_times():
    a_out, b_out = [], []
    a = Link(MOTION, a_out.append, window=15)
    b = Link(MOTION, b_out.append, window=15)
    got = []
    for i in range(16 * 20):
        a.send("heartbeat", clock=i)
        a.flush(i * 0.001)
        while a_out or b_out:
            if a_out:
                got += b.receive(a_out.pop(0))
            if b_out:
                a.receive(b_out.pop(0))
    assert [m[1]["clock"] for m in got] == list(range(16 * 20)) and a.idle


def test_link_valid_block_that_does_not_decode_is_a_fault():
    rx = Link(MOTION, lambda b: None)
    with pytest.raises(ProtocolError, match="unknown message id"):
        rx.receive(frame(0, encode_vlq(200)))


def test_link_send_checks_at_call_site_and_reset():
    out = []
    link = Link(SCAN, out.append, clock=lambda: 1.0)
    with pytest.raises(ProtocolError):
        link.send("seg", kind=1, x=70000, y=0, ticks=1, power=0)
    assert link.queued == 0
    link.send("disarm")
    link.poll()
    assert len(out) == 1 and link.in_flight == 1
    link.reset()
    assert link.idle and link.queued == 0
