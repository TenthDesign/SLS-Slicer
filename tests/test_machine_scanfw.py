"""Scan board firmware: the Python reference model (scanmcu) and the C core (firmware/scan) side by side.

Simulated only. These tests compile firmware/scan/*.c for this PC with gcc and check it matches the model tick for
tick. They say nothing about the Teensy's real timing, the DAC, the galvo or the laser: see firmware/scan/README.md.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import types

import numpy as np
import pytest

from xeroform.machine import scanmcu as sm
from xeroform.machine.commands import SCAN
from xeroform.machine.galvo import (
    DWELL,
    JUMP,
    MARK,
    MAX_STEP_PER_TICK,
    SCAN_MAX_SEGMENTS,
    Delays,
    GalvoCalibration,
    Segment,
    TwoMirrorGeometry,
    expand_segments,
    layer_crc,
    layer_messages,
    layer_ticks,
    plan_layer,
)
from xeroform.machine.protocol import MAX_PAYLOAD

FW = pathlib.Path(__file__).resolve().parents[1] / "firmware" / "scan"
SOURCES = ["scan_core.c", "scan_proto.c", "host_harness.c"]
CFLAGS = ["-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2"]

CONFIG = ("scan_config", {"max_power": 1000, "watchdog_ticks": 400, "dwell_limit_ticks": 50, "dwell_move": 16})
HB_EVERY = 150


# ---------------------------------------------------------------------------------------------------------------------
# scripts: the same event list drives the model and the C harness


def pack(msgs) -> list[bytes]:
    """Greedy packing into block payloads, the way protocol.Link fills blocks."""
    out, cur = [], b""
    for name, params in msgs:
        m = SCAN.encode(name, **params)
        if len(cur) + len(m) > MAX_PAYLOAD:
            out.append(cur)
            cur = b""
        cur += m
    if cur:
        out.append(cur)
    return out


class Script:
    def __init__(self, total: int):
        self.total = total
        self.events: list[tuple[int, str, object]] = []

    def send(self, tick: int, *msgs):
        for p in pack(msgs):
            self.events.append((tick, "payload", p))
        return self

    def raw(self, tick: int, payload: bytes):
        self.events.append((tick, "payload", bytes(payload)))
        return self

    def inputs(self, tick: int, interlock: bool, bed: bool):
        self.events.append((tick, "inputs", (bool(interlock), bool(bed))))
        return self

    def heartbeats(self, start: int, stop: int, every: int = HB_EVERY):
        for t in range(start, stop, every):
            self.send(t, ("heartbeat", {"clock": t}))
        return self

    def sorted_events(self):
        return [e for _, e in sorted(enumerate(self.events), key=lambda ie: (ie[1][0], ie[0]))]

    def text(self) -> str:
        lines = [f"T {self.total}"]
        for tick, what, data in self.sorted_events():
            if what == "inputs":
                lines.append(f"I {tick} {int(data[0])} {int(data[1])}")
            else:
                lines.append(f"P {tick} {data.hex()}")
        return "\n".join(lines) + "\n"


class Result:
    def __init__(self, x, y, laser, events, summary):
        self.x, self.y, self.laser, self.events, self.summary = x, y, laser, events, summary

    def names(self, name):
        return [(c, p) for c, n, p in self.events if n == name]

    def faults(self):
        return [p["code"] for _, p in self.names("fault")]

    def states(self):
        return [p["state"] for _, p in self.names("layer_state")]


def run_model(script: Script, **kw) -> Result:
    c = sm.ScanController(**kw)
    x, y, laser = c.run_script(script.sorted_events(), script.total)
    summary = {"state": c.state, "layer": c.layer, "cur": c.cur, "skipped": c.skipped, "clock": c.clock}
    return Result(x, y, laser, list(c.outbox), summary)


def run_c(binary: pathlib.Path, script: Script, tmp: pathlib.Path) -> Result:
    sp, to, eo = tmp / "script.txt", tmp / "ticks.bin", tmp / "events.txt"
    sp.write_text(script.text())
    proc = subprocess.run([str(binary), str(sp), str(to), str(eo)], capture_output=True, text=True, timeout=120)  # noqa: S603
    assert proc.returncode == 0, proc.stderr
    raw = np.fromfile(to, dtype="<u2").reshape(-1, 3).astype(np.int64)
    events = []
    for line in eo.read_text().splitlines():
        clock, hexpayload = line.split()
        msgs = SCAN.decode(bytes.fromhex(hexpayload))
        assert len(msgs) == 1
        events.append((int(clock), msgs[0][0], msgs[0][1]))
    words = proc.stdout.split()
    summary = {words[i]: int(words[i + 1]) for i in range(0, len(words), 2)}
    return Result(raw[:, 0], raw[:, 1], raw[:, 2], events, summary)


def assert_same(py: Result, c: Result):
    assert len(py.x) == len(c.x)
    for name in ("x", "y", "laser"):
        a, b = getattr(py, name), getattr(c, name)
        if not np.array_equal(a, b):
            i = int(np.flatnonzero(a != b)[0])
            raise AssertionError(f"{name} differs first at tick {i}: model {a[i]} C {b[i]}")
    assert py.events == c.events
    assert py.summary == c.summary


# ---------------------------------------------------------------------------------------------------------------------
# layers


def small_segs(laser_on=True, power=6.0):
    """Three short runs (a bend in the first) at 1000 mm/s: about 2000 ticks with delays."""
    runs = [
        types.SimpleNamespace(
            points=np.array([[-3.0, -3.0], [2.0, -3.0], [2.0, 1.0]]), power=power, speed=1000.0, jump=3000.0
        ),
        types.SimpleNamespace(points=np.array([[-4.0, 2.0], [3.0, 2.0]]), power=power, speed=1500.0, jump=3000.0),
        types.SimpleNamespace(points=np.array([[0.0, 4.0], [-4.0, 4.0]]), power=power / 2, speed=800.0, jump=3000.0),
    ]
    lay = types.SimpleNamespace(number=1, z=0.1, runs=runs)
    return plan_layer(lay, GalvoCalibration(), Delays(100, 150, 200, 100, 30), 100_000, 10.0, laser_on=laser_on)


SEGS = small_segs()
SEGS_OFF = small_segs(laser_on=False)
START = 10  # layer_start clock in the standard script


def standard(segs=SEGS, *, arm=True, total=None, layer=1, config=CONFIG, hb=True) -> Script:
    total = total or layer_ticks(segs) + START + 60
    s = Script(total)
    s.inputs(0, True, True)
    if config:
        s.send(0, config)
    s.send(0, *layer_messages(layer, segs))
    if arm:
        s.send(1, ("arm", {"layer": layer}))
    s.send(1, ("layer_start", {"layer": layer, "clock": START}))
    if hb:
        s.heartbeats(0, total)
    return s


def mark_ticks(segs, start=START):
    """Absolute ticks where an uninterrupted armed run of ``segs`` started at ``start`` has the laser on."""
    _, _, laser = expand_segments(segs)
    return np.flatnonzero(laser) + start


def kind_at(segs, start=START):
    kinds = np.repeat([s.kind for s in segs], [s.ticks for s in segs])
    return lambda t: int(kinds[t - start])


def handcrafted(hold_ticks, power=500):
    """JUMP, laser-on hold of ``hold_ticks``, JUMP home: exercises the dwell guard directly."""
    return [
        Segment(JUMP, 33000, 33000, 20, 0),
        Segment(MARK, 33000, 33000, hold_ticks, power),
        Segment(JUMP, 32768, 32768, 20, 0),
    ]


# ---------------------------------------------------------------------------------------------------------------------
# scenarios: each returns a Script; the model tests check behaviour, the C test checks C == model for all of them

T_MARK = int(mark_ticks(SEGS)[200])  # a tick in the middle of a mark


def sc_normal():
    return standard()


def sc_dry_run():
    return standard(arm=False)


def sc_arm_before_load():
    s = Script(layer_ticks(SEGS) + 80).inputs(0, True, True).send(0, CONFIG, ("arm", {"layer": 1}))
    s.send(1, *layer_messages(1, SEGS)).send(2, ("layer_start", {"layer": 1, "clock": START}))
    return s.heartbeats(0, s.total)


def sc_no_config():
    s = Script(200).inputs(0, True, True)
    s.send(0, *layer_messages(1, SEGS_OFF))  # zero-power layer loads without config
    s.send(1, ("arm", {"layer": 1}), ("layer_start", {"layer": 1, "clock": 5}))
    s.send(2, *layer_messages(2, SEGS))  # powered segment: refused, max_power is 0 until configured
    return s


def sc_interlock_drop():
    t = T_MARK
    s = standard(total=layer_ticks(SEGS) + START + 600)
    s.inputs(t, False, True).inputs(t + 50, True, True)
    s.send(t + 120, ("layer_start", {"layer": 1, "clock": t + 130}))
    return s


def sc_bed_drop():
    t = T_MARK
    s = standard(total=layer_ticks(SEGS) + START + 600)
    s.inputs(t, True, False).inputs(t + 40, True, True)
    s.send(t + 60, ("layer_start", {"layer": 1, "clock": t + 60}))
    return s


def sc_resume_refused_while_open():
    t = T_MARK
    s = standard(total=layer_ticks(SEGS) + START + 800)
    s.inputs(t, False, True)
    s.send(t + 20, ("layer_start", {"layer": 1, "clock": t + 25}))  # door still open: dropped
    s.inputs(t + 100, True, True)  # door shut: still no resume until the host asks
    s.send(t + 300, ("layer_start", {"layer": 1, "clock": t + 300}))
    return s


def sc_start_dropped():
    s = standard(total=400)
    s.inputs(5, True, False)  # bed not ready at the start tick
    return s


def sc_watchdog():
    s = standard(hb=False, total=1500)
    s.send(0, ("heartbeat", {"clock": 0}))
    s.send(800, ("arm", {"layer": 1}))  # latched: refused
    s.send(900, CONFIG, *layer_messages(2, SEGS), ("arm", {"layer": 2}))  # config clears the latch
    return s.heartbeats(900, 1500)  # the host is back


def sc_heartbeats_keep_alive():
    return standard()  # same as normal: heartbeats every 150 ticks under a 400-tick watchdog


def sc_dwell_trip():
    segs = handcrafted(51)
    return standard(segs, total=150)


def sc_dwell_ok():
    segs = handcrafted(50)
    return standard(segs, total=150)


def sc_crc_mismatch():
    msgs = layer_messages(1, SEGS)
    msgs[0][1]["crc"] ^= 1
    s = Script(300).inputs(0, True, True).send(0, CONFIG, *msgs)
    return s.send(1, ("arm", {"layer": 1}), ("layer_start", {"layer": 1, "clock": 5})).heartbeats(0, 300)


def _bad_seg(seg: Segment, at: int = 1):
    segs = list(SEGS[:4])
    segs.insert(at, seg)
    msgs = layer_messages(1, segs)
    return Script(100).inputs(0, True, True).send(0, CONFIG, *msgs).send(1, ("arm", {"layer": 1}))


def sc_bounds_power_over_max():
    s = Script(100).inputs(0, True, True)
    s.send(0, ("scan_config", {"max_power": 400, "watchdog_ticks": 400, "dwell_limit_ticks": 50, "dwell_move": 16}))
    return s.send(0, *layer_messages(1, SEGS))  # SEGS have 600 permille


def sc_bounds_power_on_jump():
    p = SEGS[0]
    return _bad_seg(Segment(JUMP, p.x + 10, p.y, 5, 100))


def sc_bounds_first_not_jump():
    return _bad_seg(Segment(MARK, 32768, 32768, 5, 100), at=0)


def sc_bounds_dwell_moves():
    p = SEGS[0]
    return _bad_seg(Segment(DWELL, p.x + 1, p.y, 5, 0))


def sc_bounds_too_fast():
    p = SEGS[0]
    return _bad_seg(Segment(JUMP, p.x + MAX_STEP_PER_TICK * 3 + 1, p.y, 3, 0))


def sc_bounds_zero_ticks():
    p = SEGS[0]
    return _bad_seg(Segment(JUMP, p.x, p.y, 0, 0))


def sc_bounds_bad_kind():
    p = SEGS[0]
    return _bad_seg(Segment(3, p.x, p.y, 5, 0))


def sc_count_short():
    msgs = layer_messages(1, SEGS)
    del msgs[3]
    return Script(50).inputs(0, True, True).send(0, CONFIG, *msgs)


def sc_count_extra():
    msgs = layer_messages(1, SEGS)
    msgs.insert(-1, msgs[-2])
    return Script(50).inputs(0, True, True).send(0, CONFIG, *msgs)


def sc_count_wrong_layer():
    msgs = layer_messages(1, SEGS)
    msgs[-1] = ("layer_commit", {"layer": 2})
    return Script(50).inputs(0, True, True).send(0, CONFIG, *msgs)


def sc_count_zero():
    return Script(20).send(0, CONFIG, ("layer_begin", {"layer": 4, "segments": 0, "crc": 0}))


def sc_too_big():
    s = Script(20).send(0, CONFIG, ("layer_begin", {"layer": 4, "segments": SCAN_MAX_SEGMENTS + 1, "crc": 0}))
    s.send(1, ("seg", {"kind": 0, "x": 1, "y": 1, "ticks": 1, "power": 0}), ("layer_commit", {"layer": 4}))
    return s.send(2, ("seg", {"kind": 0, "x": 1, "y": 1, "ticks": 1, "power": 0}))  # stray: refused


def sc_load_while_running():
    s = standard()
    s.send(T_MARK, ("layer_begin", {"layer": 2, "segments": 3, "crc": 0}), CONFIG)
    return s


def sc_abort():
    return standard().send(T_MARK, ("abort", {}))


def sc_estop():
    s = standard().send(T_MARK, ("emergency_stop", {}))
    return s.send(T_MARK + 10, CONFIG).send(T_MARK + 11, *layer_messages(2, SEGS), ("arm", {"layer": 2}))


def sc_max_power_gate():
    s = Script(layer_ticks(SEGS) + START + 60).inputs(0, True, True)
    s.send(0, CONFIG, *layer_messages(1, SEGS))
    s.send(1, ("scan_config", {"max_power": 400, "watchdog_ticks": 400, "dwell_limit_ticks": 50, "dwell_move": 16}))
    s.send(2, ("arm", {"layer": 1}), ("layer_start", {"layer": 1, "clock": START}))
    return s.heartbeats(0, s.total)


def sc_protocol_garbage():
    s = standard()
    s.raw(T_MARK - 100, bytes([0x63]))  # id 99: unknown
    s.raw(T_MARK - 90, SCAN.encode("abort") + bytes([0x83]))  # valid abort, then a cut-off number: nothing runs
    s.raw(T_MARK - 80, SCAN.encode("seg", kind=0, x=1, y=1, ticks=1, power=0)[:-1] + bytes([0x7F]))  # power -1
    s.raw(T_MARK - 70, bytes(MAX_PAYLOAD + 1))  # longer than a block
    return s


def sc_start_in_past():
    s = Script(layer_ticks(SEGS) + 120).inputs(0, True, True).send(0, CONFIG, *layer_messages(1, SEGS))
    s.send(50, ("arm", {"layer": 1}), ("layer_start", {"layer": 1, "clock": 3}))
    return s.heartbeats(0, s.total)


def sc_disarm_mid_run():
    return standard().send(T_MARK, ("disarm", {}))


def sc_config_while_running():
    return standard().send(T_MARK, CONFIG)


def sc_get_clock():
    return Script(30).send(7, ("get_clock", {}), ("identify", {})).send(9, ("clock", {"clock": 5}))


SCENARIOS = {name[3:]: fn for name, fn in dict(globals()).items() if name.startswith("sc_")}


@pytest.fixture(scope="module")
def results():
    return {name: run_model(fn()) for name, fn in SCENARIOS.items()}


# ---------------------------------------------------------------------------------------------------------------------
# model behaviour


def test_normal_run_matches_the_plan(results):
    r = results["normal"]
    ex, ey, el = expand_segments(SEGS)
    n = len(ex)
    assert np.array_equal(r.x[START : START + n], ex) and np.array_equal(r.y[START : START + n], ey)
    assert np.array_equal(r.laser[START : START + n], el)
    assert not r.laser[:START].any() and not r.laser[START + n :].any()
    assert r.states() == [sm.LOADING, sm.LOADED, sm.RUNNING, sm.DONE]
    assert r.names("layer_state")[-1] == (START + n - 1, {"layer": 1, "state": sm.DONE, "done": len(SEGS)})
    assert r.faults() == []


def test_laser_never_on_during_jump_or_dwell(results):
    kind = kind_at(SEGS)
    r = results["normal"]
    for t in np.flatnonzero(r.laser):
        assert kind(int(t)) == MARK


def test_dry_run_moves_mirrors_with_laser_off(results):
    r, n = results["dry_run"], layer_ticks(SEGS)
    assert not r.laser.any()
    assert np.array_equal(r.x[START : START + n], expand_segments(SEGS)[0])
    assert r.states()[-1] == sm.DONE


def test_arm_needs_a_loaded_layer(results):
    r = results["arm_before_load"]
    assert r.faults() == [sm.REFUSE_STATE]
    assert not r.laser.any() and r.states()[-1] == sm.DONE  # ran, but only as a dry run


def test_nothing_fires_before_scan_config(results):
    r = results["no_config"]
    assert r.faults() == [sm.REFUSE_CONFIG, sm.REFUSE_CONFIG, sm.REFUSE_SEGMENT]
    assert not r.laser.any() and r.summary["state"] == sm.EMPTY


@pytest.mark.parametrize("name", ["interlock_drop", "bed_drop"])
def test_input_drop_turns_laser_off_same_tick_and_resumes(results, name):
    r, t = results[name], T_MARK
    assert r.laser[t - 1] > 0 and r.laser[t] == 0  # off in the very tick the input dropped
    assert (t, {"layer": 1, "state": sm.PAUSED, "done": r.names("layer_state")[-3][1]["done"]}) in r.names(
        "layer_state"
    )
    resume_at = [c for c, p in r.names("layer_state") if p["state"] == sm.RUNNING][-1]
    assert not r.laser[t:resume_at].any()  # nothing until the host's layer_start
    assert len(set(zip(r.x[t:resume_at], r.y[t:resume_at]))) == 1  # mirrors held where they stopped
    assert r.summary["state"] == sm.DONE and r.summary["skipped"] > 0
    # after the resume the board replays the plan from the next JUMP: identical ticks except that first jump's path
    paused = [p["done"] for c, p in r.names("layer_state") if p["state"] == sm.PAUSED][0]
    j = [p["done"] for c, p in r.names("layer_state") if p["state"] == sm.RUNNING][-1]
    assert j > paused and SEGS[j].kind == JUMP
    start_pos = (int(r.x[resume_at - 1]), int(r.y[resume_at - 1]))
    ex, ey, el = expand_segments(SEGS[j:], start_pos)
    n = len(ex)
    assert np.array_equal(r.x[resume_at : resume_at + n], ex) and np.array_equal(r.laser[resume_at : resume_at + n], el)
    # the laser never restarts on stopped mirrors: the first lit tick after resume comes after a JUMP and a DWELL
    first_on = resume_at + int(np.flatnonzero(el)[0])
    kinds = np.repeat([s.kind for s in SEGS[j:]], [s.ticks for s in SEGS[j:]])
    assert JUMP in kinds[: first_on - resume_at] and DWELL in kinds[: first_on - resume_at]


def test_resume_needs_inputs_and_the_host(results):
    r, t = results["resume_refused_while_open"], T_MARK
    states = [(c, p["state"]) for c, p in r.names("layer_state")]
    assert (t, sm.PAUSED) in states and (t + 25, sm.PAUSED) in states  # dropped start re-reports PAUSED
    assert not r.laser[t : t + 300].any()
    assert (t + 300, sm.RUNNING) in states and r.summary["state"] == sm.DONE


def test_start_is_dropped_if_an_input_is_off(results):
    r = results["start_dropped"]
    assert r.names("layer_state")[-1] == (START, {"layer": 1, "state": sm.LOADED, "done": 0})
    assert not r.laser.any() and r.summary["state"] == sm.LOADED


def test_heartbeat_watchdog(results):
    r = results["watchdog"]
    t = 401  # last heartbeat at 0, watchdog_ticks 400: the first tick more than 400 ticks later
    assert r.names("fault")[0] == (t, {"code": sm.FAULT_WATCHDOG, "clock": t})
    assert r.laser[t - 1] > 0 or r.laser[:t].any()
    assert not r.laser[t:].any()
    assert sm.ABORTED in r.states()
    assert r.faults() == [sm.FAULT_WATCHDOG, sm.REFUSE_LATCHED]  # arm at 800 refused; config at 900 clears it
    assert r.summary["state"] == sm.LOADED and r.summary["layer"] == 2


def test_heartbeats_keep_the_layer_alive(results):
    r = results["heartbeats_keep_alive"]
    assert r.faults() == [] and r.summary["state"] == sm.DONE


def test_dwell_guard(results):
    r = results["dwell_trip"]
    hold_start = START + 20
    assert r.laser[hold_start : hold_start + 50].all() and r.laser[hold_start + 50] == 0
    assert r.names("fault") == [(hold_start + 50, {"code": sm.FAULT_DWELL, "clock": hold_start + 50})]
    assert r.summary["state"] == sm.ABORTED
    ok = results["dwell_ok"]
    assert ok.faults() == [] and ok.summary["state"] == sm.DONE and ok.laser.sum() == 50 * 500


def test_crc_mismatch_refuses_the_layer(results):
    r = results["crc_mismatch"]
    assert r.faults() == [sm.REFUSE_CRC, sm.REFUSE_STATE, sm.REFUSE_STATE]
    assert r.summary["state"] == sm.EMPTY and not r.laser.any()


@pytest.mark.parametrize(
    "name",
    [
        "bounds_power_over_max",
        "bounds_power_on_jump",
        "bounds_first_not_jump",
        "bounds_dwell_moves",
        "bounds_too_fast",
        "bounds_zero_ticks",
        "bounds_bad_kind",
    ],
)
def test_bounds_refuse_the_layer(results, name):
    r = results[name]
    assert r.faults()[0] == sm.REFUSE_SEGMENT
    assert r.summary["state"] == sm.EMPTY and not r.laser.any()
    assert all(f >= 16 for f in r.faults())  # refusals, not hard faults


@pytest.mark.parametrize("name", ["count_short", "count_extra", "count_wrong_layer", "count_zero"])
def test_count_mismatch_refuses_the_layer(results, name):
    r = results[name]
    assert r.faults() == [sm.REFUSE_COUNT] and r.summary["state"] == sm.EMPTY


def test_layer_too_big(results):
    r = results["too_big"]
    # its seg and commit belong to the refused layer and are dropped quietly; a later stray seg is refused
    assert r.faults() == [sm.REFUSE_TOO_BIG, sm.REFUSE_STATE]
    assert r.names("layer_state") == [(0, {"layer": 4, "state": sm.EMPTY, "done": 0})]


def test_layer_too_big_boundary():
    """A board built for 16 segments takes 16 and refuses 17, before storing any."""
    segs = [Segment(JUMP, 32768 + i, 32768, 1, 0) for i in range(17)]
    fits = Script(5).send(0, CONFIG, *layer_messages(1, segs[:16]))
    big = Script(5).send(0, CONFIG, *layer_messages(1, segs))
    assert run_model(fits, max_segments=16).summary["state"] == sm.LOADED
    r = run_model(big, max_segments=16)
    assert r.faults()[0] == sm.REFUSE_TOO_BIG and r.summary["state"] == sm.EMPTY


def test_loading_while_running_is_refused(results):
    r = results["load_while_running"]
    assert r.faults() == [sm.REFUSE_STATE, sm.REFUSE_STATE] and r.summary["state"] == sm.DONE
    assert np.array_equal(r.laser, results["normal"].laser)


def test_abort_turns_laser_off_same_tick(results):
    r = results["abort"]
    assert r.laser[T_MARK - 1] > 0 and not r.laser[T_MARK:].any()
    assert r.names("layer_state")[-1][1]["state"] == sm.ABORTED and r.faults() == []


def test_emergency_stop_latches_until_reset(results):
    r = results["estop"]
    assert not r.laser[T_MARK:].any()
    assert r.faults() == [sm.FAULT_ESTOP, sm.REFUSE_LATCHED, sm.REFUSE_LATCHED]
    assert r.summary["state"] == sm.LOADED  # loading is allowed, firing is not


def test_max_power_is_also_gated_at_run_time(results):
    r = results["max_power_gate"]
    # ceiling lowered to 400 after loading: the 600 permille runs stay dark, the 300 permille run still marks
    el = expand_segments(SEGS)[2]
    assert np.array_equal(r.laser[START : START + len(el)], np.where(el <= 400, el, 0))
    assert r.laser.max() == 300 and r.summary["state"] == sm.DONE
    assert np.array_equal(r.x, results["normal"].x)


def test_bad_payloads_are_refused_whole(results):
    r = results["protocol_garbage"]
    assert r.faults() == [sm.REFUSE_PROTOCOL] * 4
    assert np.array_equal(r.laser, results["normal"].laser)  # the abort inside a bad payload never ran


def test_start_clock_in_the_past_starts_now(results):
    r = results["start_in_past"]
    assert r.names("layer_state")[2] == (50, {"layer": 1, "state": sm.RUNNING, "done": 0})


def test_disarm_mid_run(results):
    r = results["disarm_mid_run"]
    assert r.laser[T_MARK - 1] > 0 and not r.laser[T_MARK:].any()
    assert r.summary["state"] == sm.DONE and np.array_equal(r.x, results["normal"].x)


def test_config_refused_while_running(results):
    assert results["config_while_running"].faults() == [sm.REFUSE_STATE]


def test_get_clock_and_ignored_messages(results):
    assert results["get_clock"].events == [(7, "clock", {"clock": 7})]


def test_wrap_safe_start_compare():
    c = sm.ScanController()
    c.clock = 0xFFFFFFF0
    assert sm._due(5, 0xFFFFFFF0) and not sm._due(0xFFFFFFF0, 5)


@pytest.mark.parametrize("seed", range(8))
def test_model_never_lights_outside_marks_random(seed):
    """Random layers and random interlock / bed-ready blips: the laser is only ever on in an armed MARK tick
    with both inputs on, and never above the segment's power."""
    s, segs = random_script(seed)
    r = run_model(s)
    inputs = np.ones((s.total, 2), bool)
    for tick, what, data in s.sorted_events():
        if what == "inputs":
            inputs[tick:] = data
    lit = np.flatnonzero(r.laser)
    assert inputs[lit].all()
    assert r.laser.max(initial=0) <= max(sg.power for sg in segs)


# ---------------------------------------------------------------------------------------------------------------------
# randomized scripts


def random_script(seed: int):
    rng = np.random.default_rng(seed)
    geom = TwoMirrorGeometry(rng.uniform(200, 240), rng.uniform(5, 15))
    cal = GalvoCalibration(grid=geom.card_grid(17, 100), rotation_deg=rng.uniform(-2, 2), flip_x=bool(rng.integers(2)))
    runs = []
    for _ in range(int(rng.integers(2, 7))):
        k = int(rng.integers(2, 5))
        c = rng.uniform(-35, 35, 2)
        pts = c + rng.uniform(-8, 8, (k, 2))
        runs.append(
            types.SimpleNamespace(
                points=pts, power=rng.uniform(0, 10), speed=rng.uniform(800, 3000), jump=rng.uniform(1500, 3000)
            )
        )
    lay = types.SimpleNamespace(number=1, z=0.1, runs=runs)
    delays = Delays(*rng.uniform(0, 250, 4), rng.uniform(0, 60))
    segs = plan_layer(lay, cal, delays, 100_000, 10.0, laser_on=True, dwell_limit_ticks=50)
    n = layer_ticks(segs)
    total = n + 3000
    s = Script(total).inputs(0, True, True)
    wd = int(rng.integers(300, 900))
    top = max(sg.power for sg in segs)
    ceiling = int(rng.integers(top, 1001)) if rng.random() < 0.9 else int(rng.integers(0, top))  # 1 in 10: refused
    s.send(0, ("scan_config", {"max_power": ceiling, "watchdog_ticks": wd, "dwell_limit_ticks": 50, "dwell_move": 16}))
    layer_no = int(rng.integers(1, 2**32))
    s.send(0, *layer_messages(layer_no, segs))
    start = int(rng.integers(1, 50))
    if rng.random() < 0.85:
        s.send(1, ("arm", {"layer": layer_no}))
    s.send(1, ("layer_start", {"layer": layer_no, "clock": start}))
    hb_stop = total if rng.random() < 0.8 else int(rng.integers(start, start + n))  # sometimes the host dies
    s.heartbeats(0, hb_stop, int(rng.integers(50, wd)))
    t = start
    for _ in range(int(rng.integers(0, 4))):  # interlock or bed blips, each followed by a host resume
        t = int(rng.integers(t + 1, t + max(2, n // 2)))
        if t >= total - 600:
            break
        which = rng.integers(2)
        s.inputs(t, bool(which), not which)
        back = t + int(rng.integers(1, 200))
        s.inputs(back, True, True)
        s.send(back + int(rng.integers(0, 50)), ("layer_start", {"layer": layer_no, "clock": back + 60}))
        t = back + 60
    if rng.random() < 0.15:
        s.send(int(rng.integers(start, start + n)), ("abort", {}))
    if rng.random() < 0.1:
        s.send(int(rng.integers(start, start + n)), ("emergency_stop", {}))
    return s, segs


# ---------------------------------------------------------------------------------------------------------------------
# the C build


def _compile(out: pathlib.Path, extra=()):
    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc is not installed")
    cmd = [gcc, *CFLAGS, *extra, "-o", str(out), *(str(FW / f) for f in SOURCES)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)  # noqa: S603
    return proc


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    out = tmp_path_factory.mktemp("scanfw") / "host_harness"
    proc = _compile(out)
    assert proc.returncode == 0, proc.stderr  # -Wall -Wextra -Werror: any warning fails the build
    return out


@pytest.fixture(scope="module")
def harness_small(tmp_path_factory):
    out = tmp_path_factory.mktemp("scanfw16") / "host_harness"
    proc = _compile(out, ["-DSCAN_MAX_SEGMENTS=16u"])
    assert proc.returncode == 0, proc.stderr
    return out


@pytest.fixture(scope="module")
def harness_sanitized(tmp_path_factory):
    out = tmp_path_factory.mktemp("scanfwsan") / "host_harness"
    proc = _compile(out, ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
    if proc.returncode != 0:
        pytest.skip(f"this gcc can't build with sanitizers: {proc.stderr[:200]}")
    return out


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_c_matches_model_scenario(harness, tmp_path, name):
    s = SCENARIOS[name]()
    assert_same(run_model(s), run_c(harness, s, tmp_path))


@pytest.mark.parametrize("seed", range(40))
def test_c_matches_model_random_layers(harness, tmp_path, seed):
    s, _ = random_script(seed)
    assert_same(run_model(s), run_c(harness, s, tmp_path))


def test_c_layer_too_big_boundary(harness_small, tmp_path):
    segs = [Segment(JUMP, 32768 + i, 32768, 1, 0) for i in range(17)]
    for n in (16, 17):
        s = Script(30).inputs(0, True, True).send(0, CONFIG, *layer_messages(1, segs[:n]))
        s.send(1, ("layer_start", {"layer": 1, "clock": 2}))
        assert_same(run_model(s, max_segments=16), run_c(harness_small, s, tmp_path))


@pytest.mark.parametrize("name", ["normal", "interlock_drop", "watchdog", "protocol_garbage", "too_big"])
def test_c_sanitizers_clean(harness_sanitized, tmp_path, name):
    s = SCENARIOS[name]()
    assert_same(run_model(s), run_c(harness_sanitized, s, tmp_path))


def test_c_sanitizers_random(harness_sanitized, tmp_path):
    for seed in range(100, 106):
        s, _ = random_script(seed)
        assert_same(run_model(s), run_c(harness_sanitized, s, tmp_path))


# ---------------------------------------------------------------------------------------------------------------------
# the C headers say the same as the Python


def _defines(text):
    return {m[1]: int(m[2]) for m in re.finditer(r"#define\s+(\w+)\s+(\d+)u?\b", text)}


def test_c_constants_match_python():
    core = (FW / "scan_core.h").read_text()
    d = _defines(core)
    for name in ("FAULT_WATCHDOG", "FAULT_DWELL", "FAULT_ESTOP"):
        assert d[f"SCAN_{name}"] == getattr(sm, name)
    for name in ("STATE", "CRC", "SEGMENT", "TOO_BIG", "COUNT", "CONFIG", "LATCHED", "PROTOCOL"):
        assert d[f"SCAN_REFUSE_{name}"] == getattr(sm, f"REFUSE_{name}")
    assert d["SCAN_MAX_SEGMENTS"] == SCAN_MAX_SEGMENTS and d["SCAN_MAX_STEP"] == MAX_STEP_PER_TICK
    assert d["SCAN_TICK_HZ"] == 100_000 and d["SCAN_CENTER_CODE"] == 32768
    enums = {m[1]: int(m[2]) for m in re.finditer(r"\bSCAN_(\w+)\s*=\s*(\d+)", core)}
    for state in ("EMPTY", "LOADING", "LOADED", "RUNNING", "PAUSED", "DONE", "ABORTED"):
        assert enums[state] == getattr(sm, state)
    assert (enums["JUMP"], enums["MARK"], enums["DWELL"]) == (JUMP, MARK, DWELL)


def test_c_message_table_matches_dictionary():
    ids = {
        k[len("SCAN_MSG_") :].lower(): v
        for k, v in _defines((FW / "scan_proto.h").read_text()).items()
        if k.startswith("SCAN_MSG_")
    }
    assert ids == {c.name: c.id for c in SCAN}
    table = re.findall(r"\{SCAN_MSG_(\w+), (\d), \{([^}]*)\}\}", (FW / "scan_proto.c").read_text())
    got = {}
    for name, n, types_ in table:
        ts = [t.strip()[len("SCAN_T_") :].lower() for t in types_.split(",") if t.strip() not in ("", "0")]
        assert len(ts) == int(n)
        got[name.lower()] = ts
    assert got == {c.name: [t for _, t in c.params] for c in SCAN}


def test_crc_matches_zlib_through_the_board():
    """The board's running CRC equals galvo.layer_crc for a planned layer (else every layer would be refused)."""
    c = sm.ScanController()
    c.handle(*CONFIG)
    for name, p in layer_messages(1, SEGS):
        c.handle(name, p)
    assert c.state == sm.LOADED and c.crc == layer_crc(SEGS)


def test_random_scripts_cover_the_interesting_paths():
    """Guard against the random suite quietly testing nothing: count what its 40 scripts actually do."""
    seen = {"lit": 0, "paused": 0, "skipped": 0, "done": 0, "aborted": 0, "watchdog": 0, "refused": 0}
    for seed in range(40):
        s, _ = random_script(seed)
        r = run_model(s)
        seen["lit"] += bool(r.laser.any())
        seen["paused"] += sm.PAUSED in r.states()
        seen["skipped"] += r.summary["skipped"] > 0
        seen["done"] += r.summary["state"] == sm.DONE
        seen["aborted"] += r.summary["state"] == sm.ABORTED
        seen["watchdog"] += sm.FAULT_WATCHDOG in r.faults()
        seen["refused"] += sm.REFUSE_SEGMENT in r.faults()
    assert all(v >= 2 for v in seen.values()), seen


# ---------------------------------------------------------------------------------------------------------------------
# the whole board (core + messages + link) against the Python host Link, through ctypes


BOARD_SOURCES = ["scan_core.c", "scan_proto.c", "scan_link.c", "scan_board.c", "host_sim.c"]


@pytest.fixture(scope="module")
def board_lib(tmp_path_factory):
    import ctypes

    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc is not installed")
    out = tmp_path_factory.mktemp("scanboard") / "libscanboard.so"
    cmd = [gcc, *CFLAGS, "-shared", "-fPIC", "-o", str(out), *(str(FW / f) for f in BOARD_SOURCES)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)  # noqa: S603
    assert proc.returncode == 0, proc.stderr
    lib = ctypes.CDLL(str(out))
    lib.sim_rx.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32]
    lib.sim_poll.argtypes = [ctypes.c_uint32]
    lib.sim_ticks.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint16)]
    lib.sim_take.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.sim_take.restype = ctypes.c_size_t
    lib.sim_stat.argtypes = [ctypes.c_int]
    lib.sim_stat.restype = ctypes.c_uint32
    lib.scan_crc16.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.scan_crc16.restype = ctypes.c_uint16
    lib.scan_link_frame.argtypes = [ctypes.c_uint8, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
    lib.scan_link_frame.restype = ctypes.c_size_t
    lib.scan_vlq_encode.argtypes = [ctypes.c_int64, ctypes.c_char_p]
    lib.scan_vlq_encode.restype = ctypes.c_size_t
    lib.scan_vlq_decode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int64)]
    lib.scan_vlq_decode.restype = ctypes.c_size_t
    return lib


def test_c_framing_vlq_and_crc_match_python(board_lib):
    import ctypes

    from xeroform.machine.protocol import crc16_ccitt, decode_vlq, encode_vlq, frame

    assert board_lib.scan_crc16(b"123456789", 9) == 0x6F91 == crc16_ccitt(b"123456789")
    rng = np.random.default_rng(5)
    for n in [0, 1, 2, 30, 58, 59]:
        payload = rng.integers(0, 256, n, dtype=np.uint8).tobytes()
        out = ctypes.create_string_buffer(64)
        size = board_lib.scan_link_frame(n % 16, payload, n, out)
        assert out.raw[:size] == frame(n % 16, payload)
    assert board_lib.scan_link_frame(0, bytes(60), 60, ctypes.create_string_buffer(70)) == 0
    edges = [0, 1, -1, 95, 96, -32, -33, 12287, 12288, -4096, -4097, 2**31 - 1, -(2**31), 2**32 - 1]
    for v in edges + [int(x) for x in rng.integers(-(2**31), 2**32, 300)]:
        out = ctypes.create_string_buffer(8)
        n = board_lib.scan_vlq_encode(v, out)
        assert out.raw[:n] == encode_vlq(v)
        got = ctypes.c_int64()
        assert board_lib.scan_vlq_decode(out.raw[:n], n, ctypes.byref(got)) == n
        assert got.value == decode_vlq(encode_vlq(v))[0]
    assert board_lib.scan_vlq_decode(b"\x81", 1, ctypes.byref(ctypes.c_int64())) == 0  # cut off
    assert board_lib.scan_vlq_decode(b"\x81\x81\x81\x81\x81\x01", 6, ctypes.byref(ctypes.c_int64())) == 0  # > 5 bytes


class LossyPipe:
    """Drops or damages whole writes, the way a bad cable loses blocks. Fixed seed."""

    def __init__(self, rng, drop=0.05, damage=0.03):
        self.rng, self.drop, self.damage = rng, drop, damage
        self.chunks: list[bytes] = []

    def write(self, data: bytes):
        r = self.rng.random()
        if r < self.drop:
            return
        if r < self.drop + self.damage and data:
            b = bytearray(data)
            b[int(self.rng.integers(len(b)))] ^= 1 << int(self.rng.integers(8))
            data = bytes(b)
        self.chunks.append(data)

    def take(self) -> bytes:
        out, self.chunks = b"".join(self.chunks), []
        return out


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_whole_board_over_a_lossy_link(board_lib, seed):
    """Host Link -> lossy pipe -> C link -> C core, and back. The layer loads, arms, runs and reports DONE, and the
    board's per-tick output from its RUNNING tick is exactly the plan."""
    import ctypes

    from xeroform.machine.protocol import Link

    rng = np.random.default_rng(seed)
    to_board, to_host = LossyPipe(rng, 0.1, 0.05), LossyPipe(rng, 0.1, 0.05)
    host = Link(SCAN, to_board.write)
    board_lib.sim_init()
    runs = [
        types.SimpleNamespace(points=rng.uniform(-40, 40, (3, 2)), power=rng.uniform(1, 10), speed=2500.0, jump=3000.0)
        for _ in range(40)
    ]
    lay = types.SimpleNamespace(number=9, z=0.9, runs=runs)
    segs = plan_layer(lay, GalvoCalibration(), Delays(100, 150, 200, 100, 30), 100_000, 10.0, laser_on=True)
    host.send(
        "scan_config", max_power=1000, watchdog_ticks=50_000, dwell_limit_ticks=50, dwell_move=16
    )  # 0.5 s watchdog
    for name, p in layer_messages(9, segs):
        host.send(name, **p)
    ticks = np.zeros((0, 3), np.int64)
    buf = (ctypes.c_uint16 * 300)()
    take = ctypes.create_string_buffer(1 << 16)
    seen: list[tuple[str, dict]] = []
    started = False
    for ms in range(5000):
        now = ms / 1000
        if ms % 20 == 0:
            host.send("heartbeat", clock=ms * 100)
        host.poll(now)
        data = to_board.take()
        if data:
            board_lib.sim_rx(data, len(data), ms)
        board_lib.sim_poll(ms)
        board_lib.sim_ticks(100, 1, 1, buf)
        ticks = np.vstack([ticks, np.frombuffer(buf, dtype=np.uint16).reshape(100, 3).astype(np.int64)])
        board_lib.sim_poll(ms)
        n = board_lib.sim_take(take, len(take))
        to_host.write(take.raw[:n])
        for name, p in host.receive(to_host.take(), now):
            seen.append((name, p))
            if name == "layer_state" and p["state"] == sm.LOADED and not started:
                host.send("arm", layer=9)
                host.send("layer_start", layer=9, clock=0)
                started = True
        if any(n == "layer_state" and p["state"] == sm.DONE for n, p in seen):
            break
    states = [p["state"] for n, p in seen if n == "layer_state"]
    assert states == [sm.LOADING, sm.LOADED, sm.RUNNING, sm.DONE], seen
    assert [p for n, p in seen if n == "fault"] == []
    assert host.stats.retransmits > 0 and board_lib.sim_stat(4) > 0  # host->board loss happened and was repaired
    assert host.deframer.bad + board_lib.sim_stat(5) > 0  # and the board's side of the link worked too
    assert board_lib.sim_stat(7) == 0 and board_lib.sim_stat(8) == 0 and board_lib.sim_stat(9) == 0
    # line the board's ticks up with the plan by its first lit tick, then compare every tick
    ex, ey, el = expand_segments(segs)
    lit = np.flatnonzero(ticks[:, 2])
    first_lit_planned = int(np.flatnonzero(el)[0])
    start = int(lit[0]) - first_lit_planned
    n = len(ex)
    assert np.array_equal(ticks[start : start + n, 0], ex) and np.array_equal(ticks[start : start + n, 1], ey)
    assert np.array_equal(ticks[start : start + n, 2], el)
    assert not ticks[:start, 2].any() and not ticks[start + n :, 2].any()


def test_whole_board_refuses_a_payload_that_does_not_decode(board_lib):
    from xeroform.machine.protocol import Link, frame

    board_lib.sim_init()
    got = []
    host = Link(SCAN, lambda b: None)
    board_lib.sim_rx(frame(0, bytes([0x63])), 6, 0)  # CRC-good block with unknown id 99
    board_lib.sim_poll(0)
    import ctypes

    take = ctypes.create_string_buffer(4096)
    n = board_lib.sim_take(take, len(take))
    got = host.receive(take.raw[:n], 0.0)
    assert got == [("fault", {"code": sm.REFUSE_PROTOCOL, "clock": 0})]
