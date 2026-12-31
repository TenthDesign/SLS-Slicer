"""Tenth host <-> stock Klipper firmware: dictionary, codec, link, clocks, adapter, session, firmware plans.

Everything here runs against a data dictionary WRITTEN BY HAND for these tests from Klipper's documented message
formats (MCU_Commands.html, Protocol.html, checked against the format strings of a 0.14-era build) and against
``FakeKlipperMcu``, a small model of the documented firmware behaviour, also written here. Passing says this host
is consistent with that description of Klipper. It does not say a real Octopus behaves this way: that needs the
board on the bench.
"""

from __future__ import annotations

import json
import math
import random
import zlib

import pytest

from xeroform.job.profile import MachineProfile
from xeroform.machine import firmware_images as fw
from xeroform.machine.boardmap import BoardMap, MotionShutdown, motion_config_messages
from xeroform.machine.commands import MOTION, MOTION_HZ, SCAN_CRC32, SCAN_SHA256
from xeroform.machine.klipper_mcu import (
    IDENTIFY_FORMAT,
    IDENTIFY_RESPONSE_FORMAT,
    REASON_COMMS_TIMEOUT,
    REASON_ENDSTOP_HIT,
    REASON_HOST_REQUEST,
    REQUIREMENTS,
    SHUTDOWN_REASONS,
    ClockError,
    ClockEstimator,
    ClockWidener,
    DictionaryMismatch,
    IdentifyReader,
    KlipperDictionary,
    KlipperError,
    KlipperHostLink,
    KlipperMotionAdapter,
    MotionBoardSession,
    MotionLayout,
    MoveQueue,
    PinSpec,
    PwmLine,
    TmcSetup,
    check_dictionary,
    check_schedule,
    expand_enumerations,
    layout_from_profile,
    parse_format,
    tmc_crc8,
    tmc_read_reply,
    tmc_read_request,
    tmc_write_datagram,
    uart_frame_bits,
    uart_unframe_bits,
)
from xeroform.machine.motion import axes_from_profile, homing_messages
from xeroform.machine.protocol import Deframer, frame
from xeroform.machine.thermal import Thermistor

MASK = 0xFFFF_FFFF

# ---------------------------------------------------------------------------------------------------------------------
# Hand-written fixture dictionary (formats from Klipper's documentation; ids, version and build strings invented)

FIXTURE_COMMANDS = [
    "get_config",
    "allocate_oids count=%c",
    "finalize_config crc=%u",
    "get_clock",
    "get_uptime",
    "emergency_stop",
    "clear_shutdown",
    "reset",
    "config_stepper oid=%c step_pin=%c dir_pin=%c invert_step=%c step_pulse_ticks=%u",
    "queue_step oid=%c interval=%u count=%hu add=%hi",
    "set_next_step_dir oid=%c dir=%c",
    "reset_step_clock oid=%c clock=%u",
    "stepper_get_position oid=%c",
    "stepper_stop_on_trigger oid=%c trsync_oid=%c",
    "config_endstop oid=%c pin=%c pull_up=%c",
    "endstop_home oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u pin_value=%c trsync_oid=%c"
    " trigger_reason=%c",
    "endstop_query_state oid=%c",
    "config_trsync oid=%c",
    "trsync_start oid=%c report_clock=%u report_ticks=%u expire_reason=%c",
    "trsync_set_timeout oid=%c clock=%u",
    "trsync_trigger oid=%c reason=%c",
    "config_analog_in oid=%c pin=%u",
    "query_analog_in oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u bytes_per_report=%c"
    " min_value=%hu max_value=%hu range_check_count=%c",
    "config_digital_out oid=%c pin=%u value=%c default_value=%c max_duration=%u",
    "set_digital_out_pwm_cycle oid=%c cycle_ticks=%u",
    "queue_digital_out oid=%c clock=%u on_ticks=%u",
    "update_digital_out oid=%c value=%c",
    "set_digital_out pin=%u value=%c",
    "config_pwm_out oid=%c pin=%u cycle_ticks=%u value=%hu default_value=%hu max_duration=%u",
    "queue_pwm_out oid=%c clock=%u value=%hu",
    "config_tmcuart oid=%c rx_pin=%u pull_up=%c tx_pin=%u bit_time=%u",
    "tmcuart_send oid=%c write=%*s read=%c",
    "debug_ping data=%*s",
    "config_spi oid=%c pin=%u cs_active_high=%c",
    "spi_set_bus oid=%c spi_bus=%u mode=%u rate=%u",
    "config_buttons oid=%c button_count=%c",
    "buttons_add oid=%c pos=%c pin=%u pull_up=%c",
    "buttons_query oid=%c clock=%u rest_ticks=%u retransmit_count=%c invert=%c",
    "buttons_ack oid=%c count=%c",
]
FIXTURE_RESPONSES = [
    "config is_config=%c crc=%u is_shutdown=%c move_count=%hu",
    "clock clock=%u",
    "uptime high=%u clock=%u",
    "shutdown clock=%u static_string_id=%hu",
    "is_shutdown static_string_id=%hu",
    "stats count=%u sum=%u sumsq=%u",
    "starting",
    "stepper_position oid=%c pos=%i",
    "endstop_state oid=%c homing=%c next_clock=%u pin_value=%c",
    "trsync_state oid=%c can_trigger=%c trigger_reason=%c clock=%u",
    "analog_in_state oid=%c next_clock=%u values=%*s",
    "tmcuart_response oid=%c read=%*s",
    "pong data=%*s",
    "buttons_state oid=%c ack_count=%c state=%*s",
]
FIXTURE_OUTPUT = ["Got %u bytes at %c%%"]
STATIC_STRINGS = [
    "Shutdown cleared when not shutdown",
    "Timer too close",
    "Command request",
    "ADC out of range",
    "Move queue overflow",
    "Scheduled digital out event will exceed max_duration",
    "Can't assign oid",
    "Already finalized",
    "oids already allocated",
    "Invalid count parameter",
]
KCONFIG = "CONFIG_LOW_LEVEL_OPTIONS=y\nCONFIG_MACH_STM32=y\nCONFIG_MACH_STM32F446=y\nCONFIG_STM32_CLOCK_REF_12M=y\n"


def make_data(seed: int = 0, *, replace: dict | None = None, drop=(), extra_config=None, **top) -> dict:
    """A Klipper-shaped data dictionary. Ids: identify_response 0, identify 1, the rest shuffled from 2, with filler
    messages so ids pass 95 (2-byte VLQ) and two negative ids (Klipper's "standard form" allows them)."""
    rng = random.Random(seed)
    cmds = [c for c in FIXTURE_COMMANDS if parse_format(c)[0] not in drop]
    resps = [r for r in FIXTURE_RESPONSES if parse_format(r)[0] not in drop]
    for old, new in (replace or {}).items():
        cmds = [new if parse_format(c)[0] == old else c for c in cmds]
        resps = [new if parse_format(r)[0] == old else r for r in resps]
    filler = [f"filler_{i} oid=%c value=%u" for i in range(110)]
    msgs = [("c", c) for c in cmds + filler] + [("r", r) for r in resps] + [("o", o) for o in FIXTURE_OUTPUT]
    rng.shuffle(msgs)
    ids = list(range(2, 2 + len(msgs)))
    ids[rng.randrange(len(ids))] = -5
    ids[rng.randrange(len(ids))] = -300
    commands, responses, output = {IDENTIFY_FORMAT: 1}, {IDENTIFY_RESPONSE_FORMAT: 0}, {}
    for (kind, fmt), i in zip(msgs, ids):
        {"c": commands, "r": responses, "o": output}[kind][fmt] = i
    config = {
        "CLOCK_FREQ": MOTION_HZ,
        "MCU": "stm32f446xx",
        "ADC_MAX": 4095,
        "PWM_MAX": 32768,
        "STATS_SUMSQ_BASE": 256,
        "STEPPER_STEP_BOTH_EDGE": 1,
        "RESERVE_PINS_USB": "PA11,PA12",
    }
    config.update(extra_config or {})
    data = {
        "app": "Klipper",
        "license": "GNU GPLv3",
        "version": "v0.14.0-12-g57330fa",
        "build_versions": "gcc: (15:13.2.rel1-2) 13.2.1 20231009 binutils: (2.42-1) 2.42",
        "commands": commands,
        "responses": responses,
        "output": output,
        "config": config,
        "kconfig": KCONFIG,
        "enumerations": {
            "pin": {f"P{port}0": [16 * i, 16] for i, port in enumerate("ABCDEFGHI")},
            "static_string_id": {s: i + 2 for i, s in enumerate(STATIC_STRINGS)},
            "spi_bus": {"spi1": 0, "spi2": 1, "spi2_PB14_PB15_PB13": 2},
        },
    }
    data.update(top)
    return data


def compress(data: dict) -> bytes:
    return zlib.compress(json.dumps(data, separators=(",", ":"), sort_keys=True).encode(), 9)


def fixture_kd(seed: int = 0, **kw) -> KlipperDictionary:
    return KlipperDictionary.from_compressed(compress(make_data(seed, **kw)))


# ---------------------------------------------------------------------------------------------------------------------
# Tenth's own config messages, as motion.py and thermal.py make them


def tenth_config(machine: MachineProfile | None = None) -> list[tuple[str, dict]]:
    """The service's own config list (boardmap.motion_config_messages): one source for both."""
    return motion_config_messages(machine or MachineProfile())


BM = BoardMap.for_profile(MachineProfile())  # the oids the service sends (boardmap.BoardMap)
BED_READY, PERMIT, BUILD_ENABLE = BM.bed_ready_out, BM.permit_out, BM.enable_outs[0]
BUILD_END, FEED_END = BM.build_endstop, BM.feed_endstop
HEATER = [p for _, p, _ in BM.heaters]
ADC = [a for _, _, a in BM.heaters if a is not None]


def make_adapter(seed: int = 0, layout: MotionLayout | None = None, **kw) -> KlipperMotionAdapter:
    ad = KlipperMotionAdapter(fixture_kd(seed, **kw), layout or layout_from_profile())
    ad.build_config(tenth_config())
    return ad


# ---------------------------------------------------------------------------------------------------------------------
# A fake board: the documented firmware behaviour, enough to exercise the host


class FakeTmc:
    def __init__(self, powered: bool = True):
        self.powered, self.regs, self.ifcnt = powered, {}, 0

    def transfer(self, write: bytes, read: int) -> bytes:
        if not self.powered:
            return b"\xff" * read  # line stays high: no start bits
        if read == 0:
            dg = uart_unframe_bits(write, 8)
            assert dg[0] == 0x05 and dg[2] & 0x80 and tmc_crc8(dg[:7]) == dg[7]
            self.regs[dg[2] & 0x7F] = int.from_bytes(dg[3:7], "big")
            self.ifcnt = (self.ifcnt + 1) & 0xFF
            return b""
        rq = uart_unframe_bits(write, 4)
        assert tmc_crc8(rq[:3]) == rq[3]
        value = self.ifcnt if rq[2] == 0x02 else self.regs.get(rq[2], 0)
        body = bytes((0x05, 0xFF, rq[2])) + value.to_bytes(4, "big")
        return uart_frame_bits(body + bytes((tmc_crc8(body),)))


IN_SHUTDOWN = {"identify", "get_config", "get_clock", "get_uptime", "emergency_stop", "clear_shutdown", "reset"}


class FakeKlipperMcu:
    """Klipper firmware as its docs describe it: in-order blocks, ack/nak with the next expected sequence, responses
    unacked, config phase then finalize, a move queue, shutdown that keeps only HF_IN_SHUTDOWN commands working."""

    def __init__(
        self,
        data: dict,
        *,
        seq0: int = 7,
        ppm: float = 30.0,
        start: int = (1 << 32) - 200_000_000,
        move_count: int = 480,
        tmc_powered: bool = True,
        temps=None,
        configured_crc: int | None = None,
    ):
        self.data, self.blob = data, compress(data)
        self.kd = KlipperDictionary(data)
        self.seq, self.ppm, self.start, self.move_count = seq0 & 15, ppm, start, move_count
        self.deframer, self.out = Deframer(), []
        self.shutdown_text: str | None = None
        self.is_config = configured_crc is not None
        self.crc = configured_crc or 0
        self.oid_count: int | None = None
        self.objects: dict[int, tuple[str, dict]] = {}
        self.config_log: list[tuple[str, dict]] = []
        self.log: list[tuple[str, dict]] = []
        self.tmc: dict[int, FakeTmc] = {}
        self.tmc_powered = tmc_powered
        self.temps = temps or {}
        self.adc: dict[int, dict] = {}
        self.trsync: dict[int, dict] = {}
        self.endstops: dict[int, dict] = {}
        self.switch_at: dict[int, int] = {}  # endstop oid -> 64-bit clock its switch closes
        self.positions: dict[int, int] = {}
        self.next_dir: dict[int, int] = {}
        self.t = 0.0
        self.received = 0

    def clock64(self, t: float) -> int:
        return int(self.start + MOTION_HZ * (1 + self.ppm * 1e-6) * t)

    def widen(self, c32: int) -> int:
        now = self.clock64(self.t)
        d = (c32 - now) & MASK
        return now + (d - (1 << 32) if d >= 1 << 31 else d)

    def send(self, name: str, **f) -> None:
        self.out.append(frame(self.seq, self.kd.encode(name, **f)))

    def take(self) -> list[bytes]:
        out, self.out = self.out, []
        return out

    def feed(self, data: bytes, t: float) -> None:
        self.t = t
        bad = self.deframer.bad
        for seq, payload in self.deframer.feed(data):
            if seq != self.seq:
                self.out.append(frame(self.seq, b""))  # nak
                continue
            self.seq = (seq + 1) & 15
            for name, f in self.kd.decode(payload):
                self.received += 1
                self.dispatch(name, f)
            self.out.append(frame(self.seq, b""))  # ack
        if self.deframer.bad > bad:
            self.out.append(frame(self.seq, b""))

    def shutdown(self, text: str) -> None:
        if self.shutdown_text is None:
            self.shutdown_text = text
            self.send("shutdown", clock=self.clock64(self.t) & MASK, static_string_id=text)

    def dispatch(self, name: str, f: dict) -> None:
        if self.shutdown_text is not None and name not in IN_SHUTDOWN:
            self.send("is_shutdown", static_string_id=self.shutdown_text)
            return
        now = self.clock64(self.t)
        if name == "identify":
            self.send("identify_response", offset=f["offset"], data=self.blob[f["offset"] : f["offset"] + f["count"]])
        elif name == "get_config":
            self.send("config", is_config=int(self.is_config), crc=self.crc,
                      is_shutdown=int(self.shutdown_text is not None),
                      move_count=self.move_count if self.is_config else 0)  # fmt: skip
        elif name == "get_clock":
            self.send("clock", clock=now & MASK)
        elif name == "get_uptime":
            self.send("uptime", high=now >> 32, clock=now & MASK)
        elif name == "emergency_stop":
            self.shutdown("Command request")
        elif name == "allocate_oids":
            if self.oid_count is not None:
                return self.shutdown("oids already allocated")
            self.oid_count = f["count"]
            self.config_log.append((name, f))
        elif name.startswith("config_") or name == "set_digital_out_pwm_cycle":
            if self.is_config:
                return self.shutdown("Already finalized")
            if self.oid_count is None or f["oid"] >= self.oid_count:
                return self.shutdown("Can't assign oid")
            self.config_log.append((name, f))
            if name != "set_digital_out_pwm_cycle":
                self.objects[f["oid"]] = (name, f)
            if name == "config_tmcuart":
                self.tmc[f["oid"]] = FakeTmc(self.tmc_powered)
        elif name == "finalize_config":
            self.is_config, self.crc = True, f["crc"]
        elif name == "tmcuart_send":
            self.send("tmcuart_response", oid=f["oid"], read=self.tmc[f["oid"]].transfer(f["write"], f["read"]))
        elif name == "query_analog_in":
            self.adc[f["oid"]] = dict(f, next=self.widen(f["clock"]), bad=0)
        elif name == "trsync_start":
            self.trsync[f["oid"]] = {"can": 1, "report": self.widen(f["report_clock"]), "ticks": f["report_ticks"],
                                     "expire": None, "reason": f["expire_reason"], "steppers": []}  # fmt: skip
        elif name == "stepper_stop_on_trigger":
            self.trsync[f["trsync_oid"]]["steppers"].append(f["oid"])
        elif name == "trsync_set_timeout":
            self.trsync[f["oid"]]["expire"] = self.widen(f["clock"])
            self.log.append((name, f))
        elif name == "trsync_trigger":
            self.fire(f["oid"], f["reason"])
        elif name == "endstop_home":
            e = self.endstops.setdefault(f["oid"], {"nextwake": 0, "hit": 0})
            e.update(homing=f["sample_count"] > 0, start=self.widen(f["clock"]), rest=f["rest_ticks"],
                     trsync=f["trsync_oid"], reason=f["trigger_reason"])  # fmt: skip
        elif name == "endstop_query_state":
            e = self.endstops[f["oid"]]
            self.send("endstop_state", oid=f["oid"], homing=int(e["homing"]), next_clock=e["nextwake"] & MASK,
                      pin_value=e["hit"])  # fmt: skip
        elif name == "set_next_step_dir":
            self.next_dir[f["oid"]] = f["dir"]
            self.log.append((name, f))
        elif name == "queue_step":
            if f["count"] == 0:
                return self.shutdown("Invalid count parameter")
            sign = 1 if self.next_dir.get(f["oid"], 0) else -1
            self.positions[f["oid"]] = self.positions.get(f["oid"], 0) + sign * f["count"]
            self.log.append((name, f))
        elif name == "stepper_get_position":
            self.send("stepper_position", oid=f["oid"], pos=self.positions.get(f["oid"], 0))
        else:
            self.log.append((name, f))

    def fire(self, toid: int, reason: int) -> None:
        ts = self.trsync[toid]
        if ts["can"]:
            ts["can"] = 0
            self.send("trsync_state", oid=toid, can_trigger=0, trigger_reason=reason, clock=self.clock64(self.t) & MASK)

    def tick(self, t: float) -> None:
        self.t = t
        now = self.clock64(t)
        for oid, a in self.adc.items():
            while a["next"] <= now and self.shutdown_text is None:
                pin = self.objects[oid][1]["pin"]
                temp = self.temps.get(pin, 25.0)
                reading = round(Thermistor().adc_from_temp(temp) * 4095 / 65535)
                s = reading * a["sample_count"]
                a["next"] += a["rest_ticks"]
                ok = a["min_value"] <= s <= a["max_value"]
                a["bad"] = 0 if ok else a["bad"] + 1
                if a["bad"] >= a["range_check_count"]:
                    self.shutdown("ADC out of range")
                    break
                self.send("analog_in_state", oid=oid, next_clock=a["next"] & MASK, values=s.to_bytes(2, "little"))
        for toid, ts in self.trsync.items():
            if not ts["can"]:
                continue
            if ts["expire"] is not None and ts["expire"] <= now:
                self.fire(toid, ts["reason"])
                continue
            while ts["can"] and ts["report"] <= now:
                self.send("trsync_state", oid=toid, can_trigger=1, trigger_reason=0, clock=ts["report"] & MASK)
                ts["report"] += ts["ticks"]
        for eoid, e in self.endstops.items():
            sw = self.switch_at.get(eoid)
            if e.get("homing") and sw is not None and sw <= now and self.trsync[e["trsync"]]["can"]:
                first = e["start"] + math.ceil(max(0, sw - e["start"]) / e["rest"]) * e["rest"]
                e["nextwake"], e["hit"] = first + e["rest"], 1
                self.fire(e["trsync"], e["reason"])


class Pipe:
    """Ordered, delayed, optionally lossy pipe: each write is one unit that may be dropped or damaged."""

    def __init__(self, rng: random.Random, drop=0.0, corrupt=0.0, delay=(0.0001, 0.0004)):
        self.rng, self.drop, self.corrupt, self.delay = rng, drop, corrupt, delay
        self.q: list[tuple[float, bytes]] = []
        self.last = 0.0

    def write(self, data: bytes, t: float) -> None:
        if self.rng.random() < self.drop:
            return
        if self.rng.random() < self.corrupt and data:
            b = bytearray(data)
            b[self.rng.randrange(len(b))] ^= 1 << self.rng.randrange(8)
            data = bytes(b)
        self.last = max(self.last, t + self.rng.uniform(*self.delay))
        self.q.append((self.last, data))

    def read(self, t: float) -> bytes:
        out = bytearray()
        while self.q and self.q[0][0] <= t:
            out += self.q.pop(0)[1]
        return bytes(out)


class Rig:
    def __init__(self, mcu: FakeKlipperMcu, seed=1, drop=0.0, corrupt=0.0, dt=0.0002, **session_kw):
        rng = random.Random(seed)
        self.mcu, self.t, self.dt = mcu, 0.0, dt
        self.h2m, self.m2h = Pipe(rng, drop, corrupt), Pipe(rng, drop, corrupt)
        self.session = MotionBoardSession(lambda b: self.h2m.write(b, self.t), layout_from_profile(),
                                          tenth_config(), **session_kw)  # fmt: skip

    def step(self) -> None:
        self.t += self.dt
        data = self.h2m.read(self.t)
        if data:
            self.mcu.feed(data, self.t)
        self.mcu.tick(self.t)
        for block in self.mcu.take():
            self.m2h.write(block, self.t)
        back = self.m2h.read(self.t)
        if back:
            self.session.receive(back, self.t)
        self.session.poll(self.t)

    def run_until(self, cond, t_max: float) -> None:
        end = self.t + t_max
        while not cond() and self.t < end:
            self.step()


def connect(mcu: FakeKlipperMcu, t_max=12.0, **kw) -> Rig:
    rig = Rig(mcu, **kw)
    rig.run_until(lambda: rig.session.state in ("ready", "error"), t_max)
    return rig


# ---------------------------------------------------------------------------------------------------------------------
# Formats and codec


def test_parse_format_and_errors():
    assert parse_format("queue_step oid=%c interval=%u count=%hu add=%hi") == (
        "queue_step",
        (("oid", "%c"), ("interval", "%u"), ("count", "%hu"), ("add", "%hi")),
    )
    assert parse_format("get_clock") == ("get_clock", ())
    for bad in ("", "x oid", "x oid=%q", "x a=%c a=%c", "9x", "x 1a=%c"):
        with pytest.raises(KlipperError):
            parse_format(bad)


def test_enumerations_expand_ranges_and_reject_conflicts():
    e = expand_enumerations({"pin": {"PA0": [0, 16], "PB3": [19, 2], "extra": 99}})["pin"]
    assert e["PA0"] == 0 and e["PA15"] == 15 and "PA16" not in e
    assert e["PB3"] == 19 and e["PB4"] == 20 and "PB5" not in e and e["extra"] == 99
    with pytest.raises(KlipperError):
        expand_enumerations({"pin": {"PA0": [0, 2], "PA1": 7}})
    with pytest.raises(KlipperError):
        expand_enumerations({"pin": {"PA0": [0]}})


def test_every_fixture_message_round_trips_with_random_values():
    rng = random.Random(11)
    for seed in range(4):
        kd = fixture_kd(seed)
        pins = sorted(kd.enumerations["pin"])
        for name, mf in list(kd.commands.items()) + list(kd.responses.items()):
            for _ in range(5):
                values = {}
                for p, code in mf.params:
                    if code in ("%*s", "%.*s", "%s"):
                        values[p] = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 12)))
                    elif p.endswith("pin") or p == "pin":
                        values[p] = rng.choice(pins)
                    elif p == "static_string_id":
                        values[p] = rng.choice(STATIC_STRINGS)
                    elif p == "spi_bus":
                        values[p] = rng.choice(["spi1", "spi2", "spi2_PB14_PB15_PB13"])
                    else:
                        lo, hi = {"%u": (0, MASK), "%i": (-(2**31), 2**31 - 1), "%hu": (0, 65535),
                                  "%hi": (-32768, 32767), "%c": (0, 255)}[code]  # fmt: skip
                        values[p] = rng.choice([lo, hi, rng.randint(lo, hi), 0])
                payload = kd.encode(name, **values)
                assert kd.decode(payload) == [(name, values)]
        # several messages in one block, ids past one VLQ byte and negative ids
        two = kd.encode("get_clock") + kd.encode("queue_step", oid=3, interval=12345678, count=7, add=-9)
        assert kd.decode(two) == [("get_clock", {}), ("queue_step", {"oid": 3, "interval": 12345678, "count": 7,
                                                                      "add": -9})]  # fmt: skip
    assert any(mf.msgid > 95 for mf in kd.by_id.values()) and any(mf.msgid < 0 for mf in kd.by_id.values())


def test_codec_range_unknown_and_truncation_errors():
    kd = fixture_kd()
    with pytest.raises(KlipperError, match="outside"):
        kd.encode("queue_step", oid=0, interval=1, count=70000, add=0)
    with pytest.raises(KlipperError, match="outside"):
        kd.encode("queue_step", oid=256, interval=1, count=1, add=0)
    with pytest.raises(KlipperError, match="missing"):
        kd.encode("queue_step", oid=0, interval=1, count=1)
    with pytest.raises(KlipperError, match="unknown param"):
        kd.encode("get_clock", oid=1)
    with pytest.raises(KlipperError, match="pin"):
        kd.encode("config_analog_in", oid=0, pin="PZ9")
    with pytest.raises(KlipperError, match="no command"):
        kd.encode("make_coffee")
    assert kd.decode(kd.encode("config_analog_in", oid=1, pin=5)) == [("config_analog_in", {"oid": 1, "pin": "PA5"})]
    payload = kd.encode("queue_step", oid=0, interval=5_000_000, count=3, add=0)
    with pytest.raises(Exception):  # noqa: B017 - ProtocolError (VLQ) or KlipperError
        kd.decode(payload[:-1])
    unused = next(i for i in range(200, 4000) if i not in kd.by_id)
    from xeroform.machine.protocol import encode_vlq

    with pytest.raises(KlipperError, match="unknown message id"):
        kd.decode(encode_vlq(unused))
    bytes_out = kd.decode(kd.encode("analog_in_state", oid=2, next_clock=5, values=b"\x01\x02"))
    assert bytes_out[0][1]["values"] == b"\x01\x02"
    out = kd.decode(kd.encode("shutdown", clock=9, static_string_id="Timer too close"))
    assert out == [("shutdown", {"clock": 9, "static_string_id": "Timer too close"})]


def test_output_messages_decode():
    kd = fixture_kd()
    mf = next(m for m in kd.by_id.values() if m.kind == "output")
    from xeroform.machine.protocol import encode_vlq

    payload = mf.id_bytes + encode_vlq(4000000000) + encode_vlq(7)
    assert kd.decode(payload) == [("#output", {"format": "Got %u bytes at %c%%", "args": [4000000000, 7]})]


def test_dictionary_validation():
    data = make_data()
    good = KlipperDictionary(data)
    assert good.constant("CLOCK_FREQ") == MOTION_HZ and good.reserved_pins() == {"PA11": "USB", "PA12": "USB"}
    assert good.kconfig["CONFIG_STM32_CLOCK_REF_12M"] == "y"
    bad = json.loads(json.dumps(data))
    bad["commands"][IDENTIFY_FORMAT] = 7
    with pytest.raises(KlipperError, match="identify"):
        KlipperDictionary(bad)
    bad = json.loads(json.dumps(data))
    k = next(iter(c for c in bad["commands"] if c != IDENTIFY_FORMAT))
    bad["commands"][k] = bad["responses"]["clock clock=%u"]
    with pytest.raises(KlipperError, match="is used by"):
        KlipperDictionary(bad)
    bad = json.loads(json.dumps(data))
    bad["commands"][k] = 20000  # would need 3 VLQ bytes
    with pytest.raises(KlipperError, match="VLQ"):
        KlipperDictionary(bad)
    bad = json.loads(json.dumps(data))
    del bad["responses"]
    with pytest.raises(KlipperError, match="responses"):
        KlipperDictionary(bad)
    with pytest.raises(KlipperError, match="JSON"):
        KlipperDictionary.from_json(b"{nope")


# ---------------------------------------------------------------------------------------------------------------------
# Identify


def test_identify_reader_reassembles_chunks_and_ignores_stale_answers():
    data = make_data(3)
    blob = compress(data)
    r = IdentifyReader()
    assert r.request() == {"offset": 0, "count": 40}
    while not r.done:
        off = r.request()["offset"]
        assert r.feed(off + 40, b"x" * 40) is False  # a late answer for another offset is ignored
        r.feed(off, blob[off : off + 40])
    assert r.ignored > 0 and bytes(r.data) == blob
    kd = r.dictionary()
    assert kd.version == "v0.14.0-12-g57330fa" and kd.sha256 and len(kd.commands) > 100


def test_identify_rejects_damaged_or_hostile_dictionaries():
    blob = compress(make_data())
    with pytest.raises(KlipperError, match="cut short"):
        KlipperDictionary.from_compressed(blob[:-10])
    with pytest.raises(KlipperError, match="decompress"):
        KlipperDictionary.from_compressed(b"\x00" * 50)
    bomb = zlib.compress(b"0" * (9 << 20), 9)
    with pytest.raises(KlipperError, match="8 MiB"):
        KlipperDictionary.from_compressed(bomb)
    r = IdentifyReader(max_bytes=100)
    with pytest.raises(KlipperError, match="never ended"):
        for i in range(10):
            r.feed(i * 40, b"y" * 40)
    with pytest.raises(KlipperError, match="40-byte"):
        IdentifyReader().feed(0, b"z" * 41)


# ---------------------------------------------------------------------------------------------------------------------
# What the host needs: refuse on anything missing or different


def test_fixture_passes_every_requirement():
    kd = fixture_kd()
    lay = layout_from_profile()
    rep = check_dictionary(kd, lay.features() | {"hard_pwm"}, lay.pins_used())
    assert rep.ok, rep.problems
    assert rep.version == (0, 14, 0) and rep.warnings == []
    assert set(rep.chosen) == {r.name for r in REQUIREMENTS}


@pytest.mark.parametrize(
    "name", sorted({r.name for r in REQUIREMENTS if not r.feature} - {"identify", "identify_response"})
)
def test_missing_required_message_refuses(name):
    with pytest.raises(DictionaryMismatch) as exc:
        make_adapter(drop=(name,))
    assert any(repr(name) in p for p in exc.value.problems)


def test_changed_formats_refuse_and_known_variants_pass():
    with pytest.raises(DictionaryMismatch, match="queue_step"):
        make_adapter(replace={"queue_step": "queue_step oid=%c interval=%u count=%u add=%hi"})
    with pytest.raises(DictionaryMismatch, match="endstop_home"):
        make_adapter(replace={"endstop_home": "endstop_home oid=%c clock=%u sample_ticks=%u sample_count=%c"
                                              " rest_ticks=%u pin_value=%c"})  # fmt: skip
    # param order is free: the codec follows the board's order
    ad = make_adapter(replace={"config": "config crc=%u move_count=%hu is_config=%c is_shutdown=%c"})
    assert ad.report.ok
    # the older single-value ADC form (before bytes_per_report) is a known variant
    old = make_adapter(replace={
        "query_analog_in": "query_analog_in oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u"
                           " min_value=%hu max_value=%hu range_check_count=%c",
        "analog_in_state": "analog_in_state oid=%c next_clock=%u value=%hu",
    })  # fmt: skip
    assert not old.adc_batched
    cmd = old.init_commands(10**9)[0]
    assert "bytes_per_report" not in cmd[1]
    old.kd.encode(*cmd[:1], **cmd[1])
    raw16 = Thermistor().adc_from_temp(160.0)
    s = round(raw16 * 4095 / 65535) * 8
    got = old.handle("analog_in_state", {"oid": cmd[1]["oid"], "next_clock": 5 * 10**8, "value": s}).motion
    assert abs(got[0][1]["value"] - raw16) <= 10 and got[0][1]["clock"] == 5 * 10**8 - cmd[1]["rest_ticks"]


def test_feature_commands_are_only_needed_when_used():
    with pytest.raises(DictionaryMismatch, match="tmcuart_send"):
        make_adapter(drop=("tmcuart_send",))
    no_tmc = KlipperMotionAdapter(fixture_kd(drop=("tmcuart_send", "config_tmcuart", "tmcuart_response")),
                                  layout_from_profile(tmc=False))  # fmt: skip
    assert no_tmc.report.ok and no_tmc.tmc_commands() == []
    soft = make_adapter(drop=("config_pwm_out", "queue_pwm_out"))  # heaters use software PWM by default
    assert soft.report.ok and soft.pwm_max is None
    from dataclasses import replace as dc_replace

    lay = layout_from_profile()
    hard = dc_replace(lay, pwm=tuple(PwmLine(p.tenth_oid, p.name, p.pin, hardware=True) for p in lay.pwm))
    with pytest.raises(DictionaryMismatch, match="config_pwm_out"):
        KlipperMotionAdapter(fixture_kd(drop=("config_pwm_out",)), hard)


def test_firmware_level_checks():
    lay = layout_from_profile()
    feats, pins = lay.features(), lay.pins_used()

    def problems(**kw):
        return check_dictionary(fixture_kd(**kw), feats, pins).problems

    assert any("CLOCK_FREQ" in p for p in problems(extra_config={"CLOCK_FREQ": 168_000_000}))
    assert any("MCU" in p for p in problems(extra_config={"MCU": "stm32f429xx"}))
    assert any("Klipper" in p for p in problems(app="Kalico"))
    assert any("12 MHz" in p for p in problems(kconfig=KCONFIG.replace("CLOCK_REF_12M", "CLOCK_REF_8M")))
    assert any("8000" in p for p in problems(kconfig=KCONFIG + "CONFIG_STM32_FLASH_START_0000=y\n"))
    assert any("STM32F446" in p for p in problems(kconfig=KCONFIG.replace("STM32F446", "STM32F429")))
    rep = check_dictionary(fixture_kd(kconfig="", version="custom-build"), feats, pins)
    assert rep.ok and any("kconfig" in w for w in rep.warnings) and any("release tag" in w for w in rep.warnings)
    rep = check_dictionary(fixture_kd(version="v0.9.1-3"), feats, pins)
    assert any("older" in w for w in rep.warnings)
    rep = check_dictionary(fixture_kd(), feats, ["PA11", "PZ1"])
    assert any("PA11" in p and "USB" in p for p in rep.problems) and any("PZ1" in p for p in rep.problems)
    assert any("PWM_MAX" in p for p in check_dictionary(fixture_kd(extra_config={"PWM_MAX": 0}), {"hard_pwm"}).problems)
    rep = check_dictionary(fixture_kd(drop=("clear_shutdown",)), feats, pins)
    assert rep.ok and any("clear_shutdown" in w for w in rep.warnings)


# ---------------------------------------------------------------------------------------------------------------------
# Configuration and its CRC


def test_config_uses_octopus_pins_and_tenth_windows():
    ad = make_adapter()
    cfg = ad.build_config(tenth_config())
    cmds = cfg.commands
    assert cmds[0] == ("allocate_oids", {"count": ad.oid_count})
    koids = [f["oid"] for n, f in cmds if n.startswith("config_")]
    assert len(koids) == len(set(koids)) == ad.oid_count and max(koids) == ad.oid_count - 1
    steppers = [f for n, f in cmds if n == "config_stepper"]
    assert [(f["step_pin"], f["dir_pin"]) for f in steppers] == [("PF13", "PF12"), ("PG0", "PG1"), ("PF11", "PG3"),
                                                                ("PG4", "PC1")]  # fmt: skip
    assert all(f["step_pulse_ticks"] == 360 and f["invert_step"] == 0 for f in steppers)
    ends = [f for n, f in cmds if n == "config_endstop"]
    assert [f["pin"] for f in ends] == ["PG6", "PG9", "PG10", "PG11"] and all(f["pull_up"] == 1 for f in ends)
    assert sum(n == "config_trsync" for n, _ in cmds) == 4
    uarts = [f for n, f in cmds if n == "config_tmcuart"]
    assert [f["rx_pin"] for f in uarts] == ["PC4", "PD11", "PC6", "PC7"] and all(f["bit_time"] == 4500 for f in uarts)
    heaters = {f["pin"]: f for n, f in cmds if n == "config_digital_out" and f["pin"] in ("PA2", "PA3", "PB10",
                                                                                         "PB11", "PA1")}  # fmt: skip
    assert set(heaters) == {"PA2", "PA3", "PB10", "PB11", "PA1"}
    assert all(f["max_duration"] == round(3.0 * MOTION_HZ) and f["default_value"] == 0 for f in heaters.values())
    cycles = [f for n, f in cmds if n == "set_digital_out_pwm_cycle"]
    assert len(cycles) == 5 and all(f["cycle_ticks"] == round(0.1 * MOTION_HZ) for f in cycles)
    enables = {f["pin"]: f for n, f in cmds if n == "config_digital_out" and f["pin"] in ("PF14", "PF15", "PG5", "PA0")}
    assert all(f["value"] == 1 and f["default_value"] == 1 and f["max_duration"] == 0 for f in enables.values())
    deadman = [f for n, f in cmds if n == "config_digital_out" and f["pin"] in ("PE8", "PE9")]
    assert len(deadman) == 2 and all(f["max_duration"] == MOTION_HZ for f in deadman)
    assert [f["pin"] for n, f in cmds if n == "config_analog_in"] == ["PF4", "PF5", "PF6", "PF7"]  # no chamber
    # the thirteen safety inputs are two buttons objects (the firmware takes at most 8 pins each)
    assert [f["button_count"] for n, f in cmds if n == "config_buttons"] == [8, 5]
    adds = [f for n, f in ad.init_commands(10**9) if n == "buttons_add"]
    assert [f["pin"] for f in adds] == [w.pin.lstrip("^!") for w in BM.wires_of("input")]
    assert all(f["pull_up"] == (w.pin.startswith("^")) for f, w in zip(adds, BM.wires_of("input")))
    assert ad.kd.encode("finalize_config", **cfg.finalize[1])
    for n, f in cmds:
        ad.kd.encode(n, **f)  # every command encodes with the board's own ids


def test_adc_window_is_never_wider_than_tenths():
    ad = make_adapter()
    tenth = {f["oid"]: f for n, f in tenth_config() if n == "config_analog_in"}
    for a in ad._analog.values():
        lo16, hi16 = tenth[a["tenth_oid"]]["min_value"], tenth[a["tenth_oid"]]["max_value"]
        for s in range(max(0, a["min"] - 3), a["min"] + 3):
            inside = a["min"] <= s <= a["max"]
            assert not inside or lo16 <= s / a["scale"]
        for s in range(a["max"] - 3, a["max"] + 3):
            inside = a["min"] <= s <= a["max"]
            assert not inside or s / a["scale"] <= hi16
        # and it really trips at the heater's trip temperature: a reading at max_temp is outside
        th = Thermistor()
        hot = round(th.adc_from_temp(174.0) * 4095 / 65535) * 8
        cold = round(th.adc_from_temp(-1.0) * 4095 / 65535) * 8
        assert not a["min"] <= hot <= a["max"] or a["tenth_oid"] == 4  # chamber's window ends at 150 C
        assert not a["min"] <= cold <= a["max"]


def test_config_crc_is_stable_and_sensitive():
    base = make_adapter(0).build_config(tenth_config()).crc
    shuffled = tenth_config()
    random.Random(5).shuffle(shuffled)
    assert make_adapter(0).build_config(shuffled).crc == base
    # another build: different ids and a different param order in config_stepper -> same CRC
    other = make_adapter(9, replace={"config_stepper": "config_stepper step_pulse_ticks=%u oid=%c dir_pin=%c"
                                                       " step_pin=%c invert_step=%c"})  # fmt: skip
    assert other.build_config(tenth_config()).crc == base
    # direction inversion lives on the host (it flips set_next_step_dir), so the board's config doesn't change
    flipped = tenth_config()
    flipped[0] = ("config_stepper", {"oid": 0, "invert_dir": 1})
    assert make_adapter(0).build_config(flipped).crc == base
    longer = [(n, dict(f, max_duration=f["max_duration"] + 1)) if n == "config_pwm" and f["oid"] == HEATER[1] else (n, f)
              for n, f in tenth_config()]  # fmt: skip
    assert make_adapter(0).build_config(longer).crc != base
    window = [(n, dict(f, max_value=f["max_value"] - 50)) if n == "config_analog_in" and f["oid"] == ADC[0] else (n, f)
              for n, f in tenth_config()]  # fmt: skip
    # the ADC window is sent after finalize with query_analog_in (it carries a start clock), at every connect,
    # so it isn't part of the CRC, as in Klipper; it still reaches the board
    ad = make_adapter(0)
    assert ad.build_config(window).crc == base
    before = make_adapter(0).init_commands(10**9)[0][1]["max_value"]
    assert ad.init_commands(10**9)[0][1]["max_value"] < before
    lay = layout_from_profile()
    pwm = list(lay.pwm)
    pwm[0] = PwmLine(pwm[0].tenth_oid, pwm[0].name, pwm[0].pin, cycle_s=0.05)
    from dataclasses import replace as dc_replace

    assert make_adapter(0, layout=dc_replace(lay, pwm=tuple(pwm))).build_config(tenth_config()).crc != base


def test_config_refuses_bad_input():
    ad = make_adapter()
    cfg = tenth_config()
    with pytest.raises(KlipperError, match="no MOTION config"):
        ad.build_config([c for c in cfg if c[0] != "config_pwm"])
    with pytest.raises(KlipperError, match="twice"):
        ad.build_config(cfg + [cfg[0]])
    with pytest.raises(KlipperError, match="isn't a MOTION config"):
        ad.build_config(cfg + [("queue_step", {"oid": 0})])
    with pytest.raises(KlipperError, match="Tenth oid 9"):
        ad.build_config(cfg + [("config_stepper", {"oid": 9, "invert_dir": 0})])
    bad = [(n, dict(f, shutdown_value=100)) if n == "config_pwm" else (n, f) for n, f in cfg]
    with pytest.raises(KlipperError, match="fully off"):
        ad.build_config(bad)
    with pytest.raises(KlipperError, match="used twice"):
        lay = layout_from_profile()
        MotionLayout(lay.steppers, lay.endstops, lay.pwm, lay.analog, lay.digital + (lay.digital[0].__class__(
            9, "x", PinSpec.parse("PF13")),))  # fmt: skip
    with pytest.raises(KlipperError):
        PinSpec.parse("~PA1")
    with pytest.raises(KlipperError):
        PinSpec.parse("GPIO17")
    assert PinSpec.parse("^!PG6") == PinSpec("PG6", True, True)


# ---------------------------------------------------------------------------------------------------------------------
# MOTION -> Klipper -> MOTION


def _ready_adapter(**kw) -> KlipperMotionAdapter:
    ad = make_adapter(**kw)
    ad.widen = ClockWidener(10**10).widen
    return ad


def test_every_motion_host_message_has_a_translation():
    ad = _ready_adapter()
    covered_by_config = {"config_stepper", "config_pwm", "config_analog_in", "config_digital_out"}
    samples = {
        "identify": {},
        "get_clock": {},
        "heartbeat": {"clock": 123},
        "emergency_stop": {},
        "set_next_step_dir": {"oid": 0, "dir": 1},
        "reset_step_clock": {"oid": 0, "clock": 1000},
        "queue_step": {"oid": 0, "interval": 9000, "count": 10, "add": -3},
        "endstop_home": {
            "oid": BUILD_END,
            "stepper_oid": 0,
            "clock": 2000,
            "sample_ticks": 2700,
            "sample_count": 4,
            "pin_value": 1,
        },  # fmt: skip
        "set_pwm": {"oid": HEATER[0], "clock": 3000, "value": 32768},
        "set_digital_out": {"oid": PERMIT, "clock": 4000, "value": 1},
        "query_stepper": {"oid": 0},
    }
    for cmd in MOTION:
        if cmd.direction != "host":
            continue
        if cmd.name in covered_by_config:
            continue
        assert cmd.name in samples, f"no test sample for MOTION {cmd.name}"
        out = ad.translate(cmd.name, samples[cmd.name])
        assert out, cmd.name
        for n, f in out:
            ad.kd.encode(n, **f)
    for name in covered_by_config:
        with pytest.raises(KlipperError, match="build_config"):
            ad.translate(name, {"oid": 0})
    with pytest.raises(KlipperError, match="no Klipper translation"):
        ad.translate("layer_begin", {})


@pytest.mark.parametrize("invert", [False, True])
def test_real_plans_translate_and_back_exactly(invert):
    m = MachineProfile()
    m.build.invert = invert
    axes = axes_from_profile(m)
    ad = KlipperMotionAdapter(fixture_kd(), layout_from_profile(m))
    cfg = tenth_config(m)
    ad.build_config(cfg)
    ad.widen = ClockWidener(0).widen
    hz = MOTION_HZ
    st = axes.build
    st.set_position_mm(110.0)
    first = st.plan(100.0, hz // 2, hz)
    plans = [first, st.plan(99.5, first.end_clock, hz, v=1.0)]
    pos_steps = 0
    for plan in plans:
        for name, f in plan.messages():
            kcmds = ad.translate(name, f)
            assert len(kcmds) == 1
            ((kname, kf),) = kcmds
            ad.kd.decode(ad.kd.encode(kname, **kf))
            assert ad.untranslate(kname, kf) == (name, f)
            if kname == "set_next_step_dir":
                assert kf["dir"] == f["dir"] ^ int(invert)
        pos_steps += plan.dir * plan.steps
    # the board counts pin-level steps; the adapter reports Tenth's direction
    pin_level = -pos_steps if invert else pos_steps
    r = ad.handle("stepper_position", {"oid": ad.k_stepper[0], "pos": pin_level})
    assert r.motion == [("stepper_position", {"oid": 0, "pos": pos_steps})]


def test_homing_translation_keepalive_and_trigger():
    m = MachineProfile()
    axes = axes_from_profile(m)
    ad = _ready_adapter()
    hz = MOTION_HZ
    plan = axes.feed.home_plan(10**9, hz)
    msgs = homing_messages(plan, endstop_oid=FEED_END, hz=hz)
    home = ad.translate(*msgs[0])
    assert [n for n, _ in home] == ["trsync_start", "stepper_stop_on_trigger", "trsync_set_timeout", "endstop_home"]
    tr, e = ad.k_trsync[FEED_END], ad.k_endstop[FEED_END]
    assert home[1][1] == {"oid": ad.k_stepper[1], "trsync_oid": tr}
    eh = home[3][1]
    assert eh["trsync_oid"] == tr and eh["trigger_reason"] == REASON_ENDSTOP_HIT and eh["pin_value"] == 1
    assert eh["sample_count"] == 4 and eh["clock"] == 10**9
    assert home[0][1]["expire_reason"] == REASON_COMMS_TIMEOUT
    assert ad.untranslate("endstop_home", eh) == msgs[0]
    for n, f in msgs[1:]:
        ad.translate(n, f)
    # keep-alive: each report while it can trigger is answered with a later timeout
    r = ad.handle("trsync_state", {"oid": tr, "can_trigger": 1, "trigger_reason": 0, "clock": 10**9 + 5})
    assert r.replies == [("trsync_set_timeout", {"oid": tr, "clock": 10**9 + 5 + round(0.25 * hz)})]
    # trigger: end it the way Klipper's host does (stop the trsync, whose report timer runs on after firing, stop
    # the endstop, then read the endstop's wake time); then the time arrives
    r = ad.handle(
        "trsync_state", {"oid": tr, "can_trigger": 0, "trigger_reason": REASON_ENDSTOP_HIT, "clock": 2 * 10**9}
    )
    assert [n for n, _ in r.replies] == ["trsync_trigger", "endstop_home", "endstop_query_state"]
    assert r.replies[0][1] == {"oid": tr, "reason": REASON_HOST_REQUEST} and r.replies[1][1]["sample_count"] == 0
    r2 = ad.handle("trsync_state", {"oid": tr, "can_trigger": 0, "trigger_reason": REASON_ENDSTOP_HIT, "clock": 0})
    assert r2.motion == [] and r2.replies == []  # the trsync_trigger answer (clock 0): already handled
    assert r.motion == []
    rest = round(100e-6 * hz)
    r = ad.handle("endstop_state", {"oid": e, "homing": 1, "next_clock": 1_900_000_000 + rest, "pin_value": 1})
    assert r.motion == [("endstop_state", {"oid": FEED_END, "triggered": 1, "clock": 1_900_000_000})]
    # a pin read after the homing ended asks for the pin only: poking the spent trsync would answer with the old
    # trigger and read as a second one (it used to, and masked the switch's real state at the park check)
    assert ad.translate("endstop_home", dict(msgs[0][1], sample_count=0)) == [("endstop_query_state", {"oid": e})]
    r = ad.handle("trsync_state", {"oid": tr, "can_trigger": 0, "trigger_reason": REASON_ENDSTOP_HIT, "clock": 5})
    assert r.motion == [] and r.replies == []
    # stop by host, during a homing: trigger the trsync, stop the endstop, then read the pin
    ad.translate(*msgs[0])
    stop = ad.translate("endstop_home", dict(msgs[0][1], sample_count=0))
    assert stop[0] == ("trsync_trigger", {"oid": tr, "reason": REASON_HOST_REQUEST}) and stop[1][1]["sample_count"] == 0
    assert stop[2] == ("endstop_query_state", {"oid": e})
    assert ad.untranslate(*stop[1]) is None
    with pytest.raises(KlipperError, match="wired to stop"):
        ad.translate("endstop_home", dict(msgs[0][1], stepper_oid=2))


def test_homing_deadman_expiry_reports_no_trigger():
    ad = _ready_adapter()
    left = BM.park_endstops[0]
    ad.translate("endstop_home", {"oid": left, "stepper_oid": 2, "clock": 5000, "sample_ticks": 100,
                                  "sample_count": 2, "pin_value": 1})  # fmt: skip
    tr = ad.k_trsync[left]
    r = ad.handle("trsync_state", {"oid": tr, "can_trigger": 0, "trigger_reason": REASON_COMMS_TIMEOUT, "clock": 77})
    assert r.motion == [("endstop_state", {"oid": left, "triggered": 0, "clock": 77})]
    assert any("deadman" in e for e in r.events)
    assert ad.handle("trsync_state", {"oid": tr, "can_trigger": 1, "trigger_reason": 0, "clock": 80}).replies == []


@pytest.mark.parametrize("hardware", [False, True])
def test_pwm_and_digital_outputs_round_trip(hardware):
    lay = layout_from_profile()
    if hardware:
        from dataclasses import replace as dc_replace

        lay = dc_replace(lay, pwm=tuple(PwmLine(p.tenth_oid, p.name, p.pin, hardware=True) for p in lay.pwm))
    ad = KlipperMotionAdapter(fixture_kd(), lay)
    ad.build_config(tenth_config())
    ad.widen = ClockWidener(0).widen
    rng = random.Random(3)
    clock = 1000
    for _ in range(200):
        v = rng.choice([0, 65535, rng.randrange(65536)])
        clock += rng.randrange(1, 10**6)
        ((kname, kf),) = ad.translate("set_pwm", {"oid": HEATER[2], "clock": clock, "value": v})
        assert kname == ("queue_pwm_out" if hardware else "queue_digital_out")
        back = ad.untranslate(kname, kf)
        step = 65535 / 32768 if hardware else 65535 / round(0.1 * MOTION_HZ)
        assert back[0] == "set_pwm" and back[1]["oid"] == HEATER[2] and back[1]["clock"] == clock
        assert abs(back[1]["value"] - v) <= step / 2 + 1
        if v == 0:
            assert kf.get("value", kf.get("on_ticks")) == 0
    with pytest.raises(KlipperError, match="time order"):
        ad.translate("set_pwm", {"oid": HEATER[2], "clock": clock, "value": 5})
    if hardware:  # an inverted hardware PWM pin gets the complement
        inv = dc_replace(lay, pwm=tuple(PwmLine(p.tenth_oid, p.name, PinSpec(p.pin.name, invert=True), hardware=True)
                                        for p in lay.pwm))  # fmt: skip
        ad2 = KlipperMotionAdapter(fixture_kd(), inv)
        ad2.build_config(tenth_config())
        ad2.widen = ClockWidener(0).widen
        ((_, kf2),) = ad2.translate("set_pwm", {"oid": HEATER[1], "clock": 10, "value": 0})
        assert kf2["value"] == 32768 and ad2.untranslate("queue_pwm_out", kf2)[1]["value"] == 0
    # stepper enable: inverted pin, Tenth 1 = enabled = pin low
    ((kname, kf),) = ad.translate("set_digital_out", {"oid": BUILD_ENABLE, "clock": 5000, "value": 1})
    assert kname == "queue_digital_out" and kf["on_ticks"] == 0
    assert ad.untranslate(kname, kf) == ("set_digital_out", {"oid": BUILD_ENABLE, "clock": 5000, "value": 1})
    ((kname, kf),) = ad.translate("set_digital_out", {"oid": BED_READY, "clock": 5000, "value": 1})
    assert kf["on_ticks"] == 1


def test_keepalive_refreshes_only_live_deadman_outputs():
    ad = _ready_adapter()
    base = 10**10
    assert ad.translate("heartbeat", {"clock": (base + 100) & MASK}) == [("get_clock", {})]
    ad.translate("set_pwm", {"oid": HEATER[0], "clock": (base + 1000) & MASK, "value": 40000})
    ad.translate("set_digital_out", {"oid": PERMIT, "clock": (base + 2000) & MASK, "value": 1})  # permit on
    ad.translate("set_digital_out", {"oid": BUILD_ENABLE, "clock": (base + 2000) & MASK, "value": 1})  # no deadman
    out = ad.translate("heartbeat", {"clock": (base + 1500) & MASK})
    assert out[0] == ("get_clock", {})
    names = {(n, f["oid"]) for n, f in out[1:]}
    assert names == {("queue_digital_out", ad.k_pwm[HEATER[0]]), ("queue_digital_out", ad.k_digital[PERMIT])}
    clocks = {f["oid"]: f["clock"] for n, f in out[1:]}
    assert clocks[ad.k_pwm[HEATER[0]]] == (base + 1500) & MASK
    assert clocks[ad.k_digital[PERMIT]] == (base + 2001) & MASK


def test_responses_to_motion():
    ad = _ready_adapter()
    th = Thermistor()
    for temp in (20.0, 100.0, 170.0):
        raw16 = th.adc_from_temp(temp)
        s = round(raw16 * 4095 / 65535) * 8
        r = ad.handle(
            "analog_in_state", {"oid": ad.k_analog[ADC[0]], "next_clock": 10**8, "values": s.to_bytes(2, "little")}
        )
        ((name, f),) = r.motion
        assert name == "analog_in_state" and f["oid"] == ADC[0] and f["clock"] == 10**8 - round(0.3 * MOTION_HZ)
        assert abs(th.temp_from_adc(f["value"]) - temp) < 0.2
    # several readings in one report
    vals = b"".join(int(v).to_bytes(2, "little") for v in (100, 200, 300))
    r = ad.handle("analog_in_state", {"oid": ad.k_analog[ADC[1]], "next_clock": 10**9, "values": vals})
    rest = round(0.3 * MOTION_HZ)
    assert [f["clock"] for _, f in r.motion] == [10**9 - 3 * rest, 10**9 - 2 * rest, 10**9 - rest]
    assert ad.handle("clock", {"clock": 55}).motion == [("clock", {"clock": 55})]
    r = ad.handle("shutdown", {"clock": 99, "static_string_id": "ADC out of range"})
    assert r.motion == [("shutdown", {"clock": 99, "reason": SHUTDOWN_REASONS["ADC out of range"]})]
    r = ad.handle("is_shutdown", {"static_string_id": 77})
    assert r.motion == [("shutdown", {"clock": 0, "reason": 255})]
    assert ad.handle("analog_in_state", {"oid": 250, "next_clock": 1, "values": b"\0\0"}).events
    with pytest.raises(KlipperError, match="never configured"):
        ad.handle("stepper_position", {"oid": 200, "pos": 1})


def test_moves_done_needs_the_board_to_confirm_every_count():
    """Klipper's firmware sends nothing when a queue empties. The host reports moves_done only when the board's own
    stepper_get_position, asked after the last step, equals what was sent; a wrong count never drains."""
    ad = _ready_adapter()
    ad.widen = ClockWidener(0).widen
    ad.translate("reset_step_clock", {"oid": 1, "clock": 1000})
    ad.translate("set_next_step_dir", {"oid": 1, "dir": 1})
    ad.translate("queue_step", {"oid": 1, "interval": 100, "count": 10, "add": 2})
    last = 1000 + 10 * 100 + 2 * 45
    assert ad.drain_due(1) == last and ad.pending == {1}
    assert ad.moves_done() == []  # nothing confirmed yet, however late it is
    gen = ad._gen[1]
    assert ad.drain_reply(1, 10, gen) == []  # first count after power-up: taken as it is
    assert ad.pending == set() and ad.moves_done() == [("moves_done", {"clock": last})]
    assert ad.moves_done() == []  # once per batch
    # the next move: an answer to a query sent before it (an older generation) proves nothing
    ad.translate("queue_step", {"oid": 1, "interval": 100, "count": 5, "add": 0})
    assert ad.drain_reply(1, 10, gen) == [] and ad.pending == {1}
    assert ad.drain_reply(1, 15, ad._gen[1]) == [] and ad.moves_done() == [("moves_done", {"clock": last + 500})]
    # a count that disagrees: drain_failed, never moves_done, and bed-ready stays refused
    ad.translate("set_next_step_dir", {"oid": 1, "dir": 0})
    ad.translate("queue_step", {"oid": 1, "interval": 100, "count": 5, "add": 0})
    assert ad.drain_reply(1, 15, ad._gen[1])  # expected 10: the board kept 5 steps it was told to undo
    assert 1 in ad.drain_failed and ad.moves_done() == []
    with pytest.raises(KlipperError, match="didn't end where it was sent"):
        ad.translate("set_digital_out", {"oid": BED_READY, "clock": 10**6, "value": 1})
    with pytest.raises(KlipperError, match="count"):
        ad.translate("queue_step", {"oid": 1, "interval": 100, "count": 0, "add": 0})


def test_move_queue_accounting():
    q = MoveQueue(3)
    q.take(100, 0)
    q.take(50, 0)
    q.take(200, 0)
    with pytest.raises(KlipperError, match="slots"):
        q.take(300, 10)
    assert q.free(60) == 1
    q.take(300, 60)
    assert q.used(1000) == 0
    ad = _ready_adapter()
    ad.move_queue, ad.now = MoveQueue(2), lambda: 0
    ad.translate("reset_step_clock", {"oid": 0, "clock": 10})
    ad.translate("queue_step", {"oid": 0, "interval": 5, "count": 1, "add": 0})
    ad.translate("queue_step", {"oid": 0, "interval": 5, "count": 1, "add": 0})
    with pytest.raises(KlipperError, match="slots"):
        ad.translate("queue_step", {"oid": 0, "interval": 5, "count": 1, "add": 0})


# ---------------------------------------------------------------------------------------------------------------------
# Clocks


def test_widener_handles_wraps_both_ways():
    w = ClockWidener((5 << 32) + 100)
    assert w.widen(100) == (5 << 32) + 100
    assert w.widen(MASK) == (5 << 32) - 1  # just behind, across the wrap
    assert w.widen(200 + (1 << 31) - 101) == (5 << 32) + 100 + (1 << 31) - 1
    assert w.widen(100 + (1 << 31)) == (5 << 32) + 100 - (1 << 31)
    rng = random.Random(4)
    for _ in range(2000):
        ref = rng.randrange(1 << 50)
        d = rng.randrange(-(1 << 31), 1 << 31)
        assert ClockWidener(ref).widen((ref + d) & MASK) == ref + d
        assert ClockWidener.narrow(ref + d) == (ref + d) & MASK


def _true_clock(t: float, c0: int, ppm0: float, amp: float, period: float) -> float:
    # rate(t) = hz * (1 + (ppm0 + amp*sin(2 pi t / period)) * 1e-6), integrated
    w = 2 * math.pi / period
    return c0 + MOTION_HZ * (t + 1e-6 * (ppm0 * t + amp * (1 - math.cos(w * t)) / w))


def test_clock_estimator_tracks_drift_jitter_and_wraps():
    rng = random.Random(2026)
    c0, ppm0, amp, period = (1 << 32) - 3_000_000_000, 42.0, 3.0, 600.0
    est = ClockEstimator(MOTION_HZ)
    w = ClockWidener(c0)
    errs, ahead, ppm_errs = [], [], []
    t = 10.0
    for _ in range(400):
        d1 = 0.00005 + rng.expovariate(1 / 0.0002)
        d2 = 0.00005 + rng.expovariate(1 / 0.0002)
        if rng.random() < 0.06:
            d2 += rng.uniform(0.002, 0.02)  # USB hiccup on the way back
        true = _true_clock(t + d1, c0, ppm0, amp, period)
        near = est.clock_at(t) if est.samples else w.reference
        c64 = w.widen(int(true) & MASK, near)
        assert c64 == int(true)  # widening never picks the wrong wrap
        est.add_sample(t, t + d1 + d2, c64)
        w.set_reference(c64)
        if rng.random() < 0.03:  # a mispaired answer: a clock 5 ms off with a fast round trip
            assert est.add_sample(t + 0.1, t + 0.1002, c64 + int(0.1 * MOTION_HZ) + int(0.005 * MOTION_HZ)) is False
        if t > 40:
            probe = t + rng.uniform(0, 1)
            errs.append(abs(est.clock_at(probe) - _true_clock(probe, c0, ppm0, amp, period)) / MOTION_HZ)
            ahead.append(abs(est.clock_at(t + 3) - _true_clock(t + 3, c0, ppm0, amp, period)) / MOTION_HZ)
            true_ppm = ppm0 + amp * math.sin(2 * math.pi * t / period)
            ppm_errs.append(abs(est.ppm - true_ppm))
        t += 1.0 + rng.uniform(-0.05, 0.05)
    wraps = (int(_true_clock(t, c0, ppm0, amp, period)) >> 32) - (c0 >> 32)
    assert wraps >= 16
    # one-way delays here have about 0.14 ms of spread, so tens of microseconds is the honest floor
    assert max(errs) < 70e-6, max(errs)
    assert sorted(errs)[len(errs) // 2] < 20e-6
    assert max(ahead) < 60e-6
    assert max(ppm_errs) < 3.0
    assert est.rejected > 0
    est.check_rate()
    assert abs(est.time_at(est.clock_at(t)) - t) < 1e-6
    # the margin is three times the samples' own spread: wider than any error seen, still well under a millisecond
    assert max(errs) * MOTION_HZ < est.uncertainty_ticks() < 0.5e-3 * MOTION_HZ


def test_clock_estimator_flags_a_wrong_crystal_and_bad_samples():
    est = ClockEstimator(MOTION_HZ)
    with pytest.raises(ClockError):
        est.clock_at(1.0)
    for i in range(6):
        t = float(i)
        est.add_sample(t, t + 0.0002, int(1.5 * MOTION_HZ * (t + 0.0001)))  # board built for an 8 MHz crystal
    assert est.ready
    with pytest.raises(ClockError, match="crystal"):
        est.check_rate()
    assert est.add_sample(5.0, 4.0, 1) is False and est.add_sample(math.nan, 1.0, 1) is False
    fresh = ClockEstimator(MOTION_HZ)
    with pytest.raises(ClockError, match="not enough"):
        fresh.check_rate()


def test_schedule_check():
    hz = MOTION_HZ
    check_schedule(10**9 + hz, 10**9, hz)
    with pytest.raises(ClockError, match="ms ahead"):
        check_schedule(10**9 + hz // 100, 10**9, hz)
    with pytest.raises(ClockError, match="32-bit"):
        check_schedule(10**9 + 11 * hz, 10**9, hz)


# ---------------------------------------------------------------------------------------------------------------------
# Link


@pytest.mark.parametrize("seq0", range(16))
def test_link_syncs_to_any_starting_sequence(seq0):
    mcu = FakeKlipperMcu(make_data(), seq0=seq0)
    rng = random.Random(seq0)
    h2m, m2h = Pipe(rng), Pipe(rng)
    t = [0.0]
    link = KlipperHostLink(lambda b: h2m.write(b, t[0]), KlipperDictionary(make_data()))
    link.start(0.0)
    got = []
    for _ in range(4000):
        t[0] += 0.0002
        d = h2m.read(t[0])
        if d:
            mcu.feed(d, t[0])
        for b in mcu.take():
            m2h.write(b, t[0])
        got += link.receive(m2h.read(t[0]), t[0])
        link.poll(t[0])
        if link.synced and not got:
            link.send("get_clock")
            got.append(("sent", {}))
        if any(n == "clock" for n, _ in got):
            break
    assert link.synced and any(n == "clock" for n, _ in got)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_link_delivers_every_command_once_in_order_over_a_lossy_pipe(seed):
    data = make_data()
    mcu = FakeKlipperMcu(data, seq0=seed * 5)
    rng = random.Random(seed)
    h2m, m2h = Pipe(rng, drop=0.1, corrupt=0.05), Pipe(rng, drop=0.1, corrupt=0.05)
    t = [0.0]
    link = KlipperHostLink(lambda b: h2m.write(b, t[0]), KlipperDictionary(data))
    link.start(0.0)
    sent, step = [], 0
    while step < 200000 and (len(sent) < 400 or not link.idle):
        step += 1
        t[0] += 0.0002
        d = h2m.read(t[0])
        if d:
            mcu.feed(d, t[0])
        for b in mcu.take():
            m2h.write(b, t[0])
        link.receive(m2h.read(t[0]), t[0])
        link.poll(t[0])
        if link.synced and len(sent) < 400 and link.queued < 20:
            f = {"oid": len(sent) % 4, "interval": 1000 + len(sent), "count": 1 + len(sent) % 50, "add": -len(sent)}
            link.send("queue_step", **f)
            sent.append(("queue_step", f))
        assert link.in_flight <= link.window
    assert link.idle
    assert mcu.log == sent
    assert link.stats.retransmits > 0 and link.stats.naks > 0


def test_link_skips_unknown_messages_before_the_dictionary_is_known():
    out = []
    link = KlipperHostLink(out.append)
    kd = fixture_kd()
    link.start(0.0)
    noise = frame(3, kd.encode("stats", count=1, sum=2, sumsq=3))
    assert link.receive(noise, 0.001) == [] and link.stats.undecoded == 1
    with pytest.raises(KlipperError, match="never answered"):
        lonely = KlipperHostLink(lambda b: None, max_probes=3)
        lonely.start(0.0)
        for i in range(1, 100):
            lonely.poll(i * 10.0)


# ---------------------------------------------------------------------------------------------------------------------
# The whole session against the fake board


@pytest.mark.parametrize("seed", [7, 21, 33])
def test_session_connects_configures_and_runs_over_a_lossy_link(seed):
    data = make_data(seed)
    temps = {"PF4": 165.0, "PF5": 140.0, "PF6": 120.0, "PF7": 100.0, "PF3": 60.0}
    mcu = FakeKlipperMcu(data, seq0=seed % 16, ppm=-35.0, temps=temps)
    rig = connect(mcu, seed=seed, drop=0.05, corrupt=0.02)
    s = rig.session
    assert s.state == "ready", (s.error, s.events[-5:])
    assert s.reconfigured and mcu.is_config and mcu.crc == s.config.crc
    assert mcu.config_log == s.config.commands
    assert s.move_count == 480 and abs(s.clock.ppm - -35.0) < 400  # a few seconds of USB-like jitter
    # TMC2209 registers landed in every driver
    for oid, _cmds in s.adapter.tmc_commands():
        line = s.adapter._line("stepper", oid)
        assert mcu.tmc[s.adapter.k_tmc[oid]].regs == dict(line.tmc.registers())
    # thermistor reports arrive as MOTION readings that read back to the right temperature
    rig.run_until(lambda: sum(n == "analog_in_state" for n, _ in s.motion) >= 10, 3.0)
    readings = [(f["oid"], f["value"]) for n, f in s.motion if n == "analog_in_state"]
    by_oid = dict(zip(ADC, (165.0, 140.0, 120.0, 100.0)))
    assert {o for o, _ in readings} == set(by_oid)
    for oid, value in readings:
        assert abs(Thermistor().temp_from_adc(value) - by_oid[oid]) < 0.5
    # a real move goes out as the board's own queue_step commands
    m = MachineProfile()
    axes = axes_from_profile(m)
    axes.feed.set_position_mm(1.0)
    start = s.clock_now() + MOTION_HZ // 2
    plan = axes.feed.plan(2.0, start, MOTION_HZ)
    mcu.log.clear()
    for name, f in plan.messages():
        s.send_motion(name, f)
    rig.run_until(lambda: s.link.idle, 2.0)
    want = [s.adapter.translate.__self__.untranslate(n, f) for n, f in mcu.log]
    assert want == plan.messages()
    # moves_done once the board's own position, asked after the last step, matches what was sent
    rig.run_until(lambda: any(n == "moves_done" for n, _ in s.motion), 3.0)
    assert any(n == "stepper_get_position" for n, _ in mcu.log) or s.adapter.pending == set()
    assert any(n == "moves_done" for n, _ in s.motion)
    # MOTION get_clock is answered from the session's estimate; heartbeat sends only output refreshes
    assert s.send_motion("get_clock") == [] and s.motion[-1][0] == "clock"
    assert abs(s.adapter.widen(s.motion[-1][1]["clock"]) - mcu.clock64(rig.t)) < 0.001 * MOTION_HZ
    hb = s.send_motion("heartbeat", {"clock": (s.clock_now() + MOTION_HZ // 10) & MASK})
    assert all(n != "get_clock" for n, _ in hb)
    # a timed message too close to now is refused before it can shut the board down
    with pytest.raises(ClockError, match="ms ahead"):
        s.send_motion("set_pwm", {"oid": HEATER[0], "clock": s.clock_now() & MASK, "value": 1000})
    # emergency stop: the board shuts down and Tenth hears it as a MOTION shutdown
    s.send_motion("emergency_stop")
    rig.run_until(lambda: any(n == "shutdown" for n, _ in s.motion), 1.0)
    assert ("shutdown", {"clock": s.motion[-1][1]["clock"], "reason": int(MotionShutdown.EMERGENCY_STOP)}) in s.motion


def test_session_homes_with_the_trsync_deadman():
    mcu = FakeKlipperMcu(make_data(), seq0=2)
    rig = connect(mcu)
    s = rig.session
    assert s.state == "ready"
    axes = axes_from_profile(MachineProfile())
    start = s.clock_now() + MOTION_HZ // 5
    plan = axes.build.home_plan(start, MOTION_HZ, distance_mm=5.0)
    mcu.switch_at[s.adapter.k_endstop[BUILD_END]] = start + int(0.6 * MOTION_HZ)
    for n, f in homing_messages(plan, endstop_oid=BUILD_END, hz=MOTION_HZ):
        s.send_motion(n, f)
    rig.run_until(lambda: any(n == "endstop_state" for n, _ in s.motion), 3.0)
    hits = [f for n, f in s.motion if n == "endstop_state"]
    assert hits and hits[0]["triggered"] == 1
    trig = s.adapter.widen(hits[0]["clock"])
    sw = mcu.switch_at[s.adapter.k_endstop[BUILD_END]]
    assert 0 <= trig - sw <= round(100e-6 * MOTION_HZ)  # first sample after the switch closed
    assert sum(n == "trsync_set_timeout" for n, _ in mcu.log) >= 5  # the host kept the deadman alive
    assert mcu.trsync[s.adapter.k_trsync[BUILD_END]]["can"] == 0


def test_session_refuses_firmware_without_what_it_needs_and_configures_nothing():
    mcu = FakeKlipperMcu(make_data(drop=("trsync_start",)))
    rig = connect(mcu)
    s = rig.session
    assert s.state == "error" and isinstance(s.error, DictionaryMismatch)
    assert "trsync_start" in str(s.error)
    assert mcu.oid_count is None and mcu.config_log == []


def test_session_reuses_a_matching_config_and_refuses_a_different_one():
    data = make_data(1)
    mcu = FakeKlipperMcu(data)
    first = connect(mcu)
    crc = first.session.config.crc
    assert first.session.reconfigured
    again = connect(mcu)  # a new host process, same board still configured from before
    assert again.session.state == "ready" and not again.session.reconfigured
    other = connect(FakeKlipperMcu(data, configured_crc=crc ^ 1))
    assert other.session.state == "error" and "different configuration" in str(other.session.error)


def test_session_stops_on_unpowered_drivers_and_on_an_old_shutdown():
    s = connect(FakeKlipperMcu(make_data(), tmc_powered=False)).session
    assert s.state == "error" and "TMC" in str(s.error)
    mcu = FakeKlipperMcu(make_data())
    mcu.shutdown_text = "Timer too close"
    s = connect(mcu).session
    assert s.state == "error" and "shutdown" in str(s.error)
    skip = connect(FakeKlipperMcu(make_data(), tmc_powered=False), tmc_setup=False).session
    assert skip.state == "ready"


def test_session_shuts_the_board_down_when_a_thermistor_leaves_its_window():
    mcu = FakeKlipperMcu(make_data(), temps={"PF4": 25.0})
    rig = connect(mcu)
    s = rig.session
    assert s.state == "ready"
    mcu.temps["PF4"] = 180.0  # over max_temp: the BOARD trips on its own ADC window
    rig.run_until(lambda: any(n == "shutdown" for n, _ in s.motion), 3.0)
    assert mcu.shutdown_text == "ADC out of range"
    assert ("shutdown", {"clock": s.motion[-1][1]["clock"], "reason": 2}) in s.motion


def test_session_not_ready_refuses_motion():
    rig = Rig(FakeKlipperMcu(make_data()))
    with pytest.raises(KlipperError, match="isn't ready"):
        rig.session.send_motion("get_clock")


# ---------------------------------------------------------------------------------------------------------------------
# TMC2209 UART


def test_tmc_crc_matches_crc8_on_bit_reversed_bytes():
    def plain_crc8(data: bytes) -> int:  # textbook CRC-8 (poly 0x07, MSB first)
        crc = 0
        for b in data:
            crc ^= b
            for _ in range(8):
                crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
        return crc

    def rev(b: int) -> int:
        return int(f"{b:08b}"[::-1], 2)

    rng = random.Random(8)
    for _ in range(300):
        data = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 9)))
        assert tmc_crc8(data) == plain_crc8(bytes(rev(b) for b in data))


def test_tmc_datagrams_and_uart_framing():
    dg = tmc_write_datagram(0, 0x6C, 0x14010053)
    assert dg[:3] == b"\x05\x00\xec" and dg[3:7] == bytes.fromhex("14010053") and tmc_crc8(dg[:7]) == dg[7]
    framed = uart_frame_bits(dg)
    assert len(framed) == 10 and uart_unframe_bits(framed, 8) == dg
    assert len(uart_frame_bits(tmc_read_request(0, 2))) == 5
    bad = bytearray(framed)
    bad[0] |= 1  # start bit of the first byte set
    with pytest.raises(KlipperError, match="start or stop"):
        uart_unframe_bits(bytes(bad), 8)
    body = bytes((0x05, 0xFF, 0x02)) + (17).to_bytes(4, "big")
    assert tmc_read_reply(body + bytes((tmc_crc8(body),)), 0x02) == 17
    with pytest.raises(KlipperError, match="CRC"):
        tmc_read_reply(body + bytes((tmc_crc8(body) ^ 1,)), 0x02)
    with pytest.raises(KlipperError, match="shape"):
        tmc_read_reply(body + bytes((tmc_crc8(body),)), 0x6C)


def test_tmc_settings():
    s = TmcSetup(0.8, 16)
    regs = dict(s.registers())
    chop = regs[0x6C]
    assert (chop >> 24) & 0xF == 4 and not chop & (1 << 28) and chop & 0xF == 3  # 16 usteps, no interpolation
    vsense = (chop >> 17) & 1
    irun, ihold = (regs[0x10] >> 8) & 0x1F, regs[0x10] & 0x1F
    assert irun == ihold and abs(s.amps(vsense, irun) - 0.8) < 0.04
    assert regs[0x00] & (1 << 2) and regs[0x00] & (1 << 6) and regs[0x00] & (1 << 7)  # spreadCycle, UART mode
    for amps in (0.1, 0.3, 0.6, 1.0, 1.4, 1.7):
        v, cs = s.current_bits(amps)
        step = s.amps(v, cs + 1) - s.amps(v, cs)
        assert 0 <= cs <= 31 and abs(s.amps(v, cs) - amps) <= step / 2 + 1e-9
    assert TmcSetup(1.0, 16).current_bits(1.0)[0] == 0  # too much for vsense=1
    with pytest.raises(KlipperError):
        TmcSetup(0.8, 12).registers()
    with pytest.raises(KlipperError):
        TmcSetup(3.0).current_bits(3.0)
    with pytest.raises(KlipperError):
        TmcSetup(0.8, hold_current=1.0).registers()


# ---------------------------------------------------------------------------------------------------------------------
# Firmware images and flash plans


def test_motion_firmware_check_from_the_board_dictionary():
    kd = fixture_kd()
    chk = fw.check_motion_firmware(kd)
    assert chk.ok and not chk.needs_flash and chk.exact is None and chk.version.startswith("v0.14")
    assert fw.check_motion_firmware(kd.raw_json).ok
    same = fw.check_motion_firmware(kd, shipped_sha256=kd.sha256)
    assert same.exact is True
    diff = fw.check_motion_firmware(kd, shipped_sha256="0" * 64)
    assert diff.ok and diff.exact is False and any("different Klipper build" in w for w in diff.warnings)
    bad = fw.check_motion_firmware(fixture_kd(kconfig=KCONFIG.replace("12M", "8M")))
    assert not bad.ok and bad.needs_flash and any("12 MHz" in r for r in bad.reasons)
    assert set(fw.expected_kconfig().items()) <= set(kd.kconfig.items())


def test_scan_firmware_check_by_dictionary_hash():
    assert fw.check_scan_firmware(SCAN_SHA256).ok and fw.check_scan_firmware(SCAN_SHA256.upper()).ok
    assert fw.check_scan_firmware(SCAN_CRC32).ok
    wrong = fw.check_scan_firmware(SCAN_CRC32 ^ 1)
    assert not wrong.ok and wrong.needs_flash
    none = fw.check_scan_firmware(None)
    assert not none.ok and not none.needs_flash and "identify" in none.reasons[0]


def test_flash_plans_are_data_marked_untested_and_safe():
    plans = [fw.motion_flash_plan(m) for m in ("sd_card", "dfu_usb", "sd_over_usb")]
    plans += [fw.scan_flash_plan(), fw.scan_flash_plan(soft_reboot=True)]
    for p in plans:
        assert p.tested is False and all(s.tested is False for s in p.steps)
        assert [s.number for s in p.steps] == list(range(1, len(p.steps) + 1))
        assert "NOT TESTED" in p.text()
        assert all(s.who in ("host", "person") for s in p.steps)
    sd, dfu, spi = plans[:3]
    for p in (sd, dfu, spi):
        assert any("heater power" in s.text.lower() for s in p.person_steps()), p.method  # heaters off first
    assert any(s.command and "firmware.bin" in s.command[-1] for s in sd.steps)
    dfu_cmd = next(s.command for s in dfu.steps if s.command and s.command[0] == "dfu-util")
    assert "0x08008000:leave" in dfu_cmd and "0483:df11" in dfu_cmd
    assert dfu.reason == "update" and sd.reason == "first install"
    assert any("Not built" in w for w in spi.warnings)
    scan, soft = plans[3:]
    loader = next(s.command for s in scan.steps if s.command and s.command[0] == "teensy_loader_cli")
    assert "--mcu=TEENSY41" in loader and "-s" not in loader
    assert "-s" in next(s.command for s in soft.steps if s.command and s.command[0] == "teensy_loader_cli")
    assert any("program button" in s.text for s in scan.person_steps())
    assert not any("program button" in s.text for s in soft.person_steps())
    assert scan.steps[0].who == "host" and "permit" in scan.steps[0].text  # laser supply dropped first
    assert [p.board for p in fw.first_install_plan()] == [fw.MOTION_FIRMWARE.board, fw.SCAN_FIRMWARE.board]
    with pytest.raises(ValueError):
        fw.motion_flash_plan("jtag")
    assert "GPLv3" in fw.MOTION_FIRMWARE.license and fw.IMAGES["scan"].license.startswith("MIT")
