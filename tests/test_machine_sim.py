"""The simulated printer's parts (sim.py), checked on their own: clocks, lossy pipes, the motion board model, the
scan board's fast path, the powder account and the fault hooks.

All simulated. These check that the simulator is a faithful harness for the service, not that a real board does
the same.
"""

import random

import numpy as np
import pytest

from xeroform.job.profile import builtin_profile
from xeroform.machine import motion as mo
from xeroform.machine.bundle import ScanLayer, VecRun, write_bundle
from xeroform.machine.commands import MOTION, MOTION_HZ, SCAN, SCAN_TICK_HZ, LayerState
from xeroform.machine.galvo import (
    WATCHDOG_MAX_TICKS,
    Delays,
    GalvoCalibration,
    ScanConfig,
    expand_segments,
    layer_messages,
    plan_layer,
)
from xeroform.machine.protocol import Deframer, Link, frame
from xeroform.machine.safety import FaultInjector, FaultKind, Injection
from xeroform.machine.scanmcu import FAULT_WATCHDOG, ScanController
from xeroform.machine.service import MotionShutdown, ServiceConfig
from xeroform.machine.sim import (
    BoardClock,
    LinkConfig,
    LossyPipe,
    Operator,
    PowderModel,
    Simulator,
    SimStepper,
    WorldConfig,
    demo_job,
    run_print,
)

MASK = 0xFFFFFFFF


class Host:
    """A bare host: two Links on the sim's ports, polled every 2 ms. Collects (time, board, name, params)."""

    def __init__(self, sim):
        self.sim = sim
        self.m = Link(MOTION, sim.motion_port.write)
        self.s = Link(SCAN, sim.scan_port.write)
        self.got = []
        self.beat = False
        self.next_beat = 0.0

    def poll(self, t):
        for name, link, port in (("m", self.m, self.sim.motion_port), ("s", self.s, self.sim.scan_port)):
            data = port.read()
            if data:
                self.got += [(t, name, n, p) for n, p in link.receive(data, t)]
            link.poll(t)
        if self.beat and t >= self.next_beat:
            self.m.send("heartbeat", clock=0)
            self.s.send("heartbeat", clock=0)
            self.next_beat = t + 0.05
        return t + 0.005

    def last(self, board, name):
        return [p for _, b, n, p in self.got if b == board and n == name]

    def mclock(self, ahead_s):
        return (self.sim.motion.clock.ticks(self.sim.t) + round(ahead_s * MOTION_HZ)) & MASK


def sim_and_host(lossy=False, seed=1, **world):
    cfg = LinkConfig(drop=0.1, corrupt=0.05) if lossy else LinkConfig()
    sim = Simulator(builtin_profile(), seed=seed, world=WorldConfig(motion_link=cfg, scan_link=cfg, **world))
    return sim, Host(sim)


# ---------------------------------------------------------------------------------------------------------------------
# clocks and pipes


@pytest.mark.parametrize("hz,ppm,offset", [(MOTION_HZ, 30.0, 123_456_789), (SCAN_TICK_HZ, -20.0, 4321)])
def test_board_clock_time_and_ticks_round_trip(hz, ppm, offset):
    c = BoardClock(hz, ppm, offset)
    rng = np.random.default_rng(0)
    for tick in rng.integers(offset, offset + hz * 20_000, 2000):
        assert c.ticks(c.time(int(tick))) == int(tick)
    assert c.ticks(0.0) == offset and c.rate == pytest.approx(hz * (1 + ppm * 1e-6))


def test_pipe_keeps_order_and_every_damaged_block_fails_its_crc():
    t = [0.0]
    rng = random.Random(5)
    pipe = LossyPipe("x", lambda: t[0], random.Random(1), LinkConfig(drop=0.2, corrupt=0.3))
    sent = []
    for i in range(3000):
        t[0] = i * 1e-4
        block = frame(i, bytes(rng.randrange(256) for _ in range(rng.randrange(0, 59))))
        sent.append(block)
        pipe.write(block)
    arrived = pipe.due(10.0)
    assert pipe.dropped > 450 and pipe.corrupted > 600 and len(arrived) == 3000 - pipe.dropped
    good = 0
    for data in arrived:
        d = Deframer()
        out = d.feed(data)
        if data in sent:
            assert len(out) == 1
            good += 1
        else:
            assert out == []  # a burst of up to 16 bits never passes CRC-16
    assert good == len(arrived) - pipe.corrupted
    times = [x for x, _ in pipe.queue]
    assert times == sorted(times)


def test_links_over_the_sims_pipes_deliver_every_message_once_in_order():
    sim, host = sim_and_host(lossy=True, seed=4)
    for i in range(300):
        host.s.send("get_clock")
        host.m.send("query_stepper", oid=i % 4)
    sim.run(host, until=5.0)
    assert len(host.last("s", "clock")) == 300
    assert [p["oid"] for p in host.last("m", "stepper_position")] == [i % 4 for i in range(300)]
    clocks = [p["clock"] for p in host.last("s", "clock")]
    assert clocks == sorted(clocks)
    assert sim.s_down.dropped and sim.m_up.corrupted


# ---------------------------------------------------------------------------------------------------------------------
# one stepper


def test_stepper_executes_queue_step_exactly_and_respects_stops_and_stalls():
    st = SimStepper("x", 0, phys=100, lo=-5, hi=150)
    st.base = 1000
    st.next_dir = -1
    cmds = [(700, 30, 3), (500, 50, -2), (300, 40, 0)]
    for c in cmds:
        assert st.queue(*c, now=0) is None
    want = mo.expand(1000, cmds)
    assert np.array_equal(np.concatenate([m[0] for m in st.moves]), want)
    st.run_to(int(want[59]))
    assert st.count == -60 and st.phys == 40 and st.last_step == int(want[59])
    st.run_to(int(want[-1]))
    assert st.count == -120 and st.phys == -5 and st.lost_steps == 15  # against the hard stop
    st.next_dir = 1
    st.skip = 10  # a stall only loses steps toward the switch
    st.queue(100, 20, 0, now=0)
    st.run_to(10**12)
    assert st.phys == 15 and st.skip == 10 and st.count == -100


@pytest.mark.parametrize("seed", range(6))
def test_stepper_predicts_its_switch_edges_exactly(seed):
    rng = np.random.default_rng(seed)
    st = SimStepper("x", 0, phys=int(rng.integers(-3, 60)), lo=-8, hi=200)
    st.base = 0
    for _ in range(4):
        st.next_dir = int(rng.choice([-1, 1]))
        st.queue(int(rng.integers(50, 400)), int(rng.integers(1, 60)), 0, now=0)
    st.skip = int(rng.integers(0, 6))
    edges = []
    while st.moves:
        e = st.next_edge()
        before = st.pressed()
        if e is None:
            st.run_to(10**12)
            assert st.pressed() == before
            break
        st.run_to(e - 1)
        assert st.pressed() == before
        st.run_to(e)
        assert st.pressed() != before
        edges.append(e)
    assert edges == sorted(edges)


# ---------------------------------------------------------------------------------------------------------------------
# the motion board


def test_motion_board_runs_a_planned_move_over_a_lossy_link_exactly():
    sim, host = sim_and_host(lossy=True, seed=2)
    host.beat = True
    axes = mo.axes_from_profile(sim.machine)
    for name, p in axes.config_messages():
        host.m.send(name, **p)
    st = axes.build
    st.set_position_mm(40.0)
    start = sim.motion.clock.ticks(0.0) + round(0.5 * MOTION_HZ)
    plans = [st.plan(10.0, start, MOTION_HZ, override=True)]
    plans.append(st.plan(25.5, plans[-1].end_clock, MOTION_HZ, override=True))
    for plan in plans:
        for name, p in plan.messages():
            host.m.send(name, **{**p, "clock": p["clock"] & MASK} if "clock" in p else p)
    sim.run(host, until=start / MOTION_HZ + 20.0)
    assert sim.motion.shutdown_reason is None
    assert sim.build.count == round((25.5 - 40.0) * sim.spm_build) and sim.build.phys == round(25.5 * sim.spm_build)
    assert host.last("m", "moves_done")


def test_homing_stops_each_motor_on_its_own_switch():
    sim, host = sim_and_host(lossy=True, seed=3, recoater_start_mm=(80.0, 95.0))
    host.beat = True
    axes = mo.axes_from_profile(sim.machine)
    for name, p in axes.config_messages():
        host.m.send(name, **p)
    start = sim.motion.clock.ticks(0.0) + round(0.5 * MOTION_HZ)
    for st, endstop in zip(axes.recoater.sides, (12, 13)):
        plan = st.home_plan(start, MOTION_HZ, v=40.0)
        for name, p in mo.homing_messages(plan, endstop, MOTION_HZ):
            host.m.send(name, **p)
    sim.run(host, until=5.0)
    states = host.last("m", "endstop_state")
    assert sorted(p["oid"] for p in states) == [12, 13] and all(p["triggered"] == 1 for p in states)
    for side in sim.recoater:
        assert -1 <= side.phys <= 0 and side.home_phys == side.phys and not side.busy
    # the two sides started 15 mm apart and are square now
    assert sim.recoater[0].count - sim.recoater[1].count == pytest.approx(15.0 * sim.spm_rec, abs=2)


def test_homing_reports_a_miss_when_the_switch_never_triggers():
    sim, host = sim_and_host()
    host.beat = True
    sim.build.stuck_pressed = False
    sim.build.lo = sim.build.phys - 10  # a hard stop above the switch: it can never reach it
    axes = mo.axes_from_profile(sim.machine)
    plan = axes.build.home_plan(sim.motion.clock.ticks(0.0) + round(0.2 * MOTION_HZ), MOTION_HZ, distance_mm=1.0)
    for name, p in mo.homing_messages(plan, 10, MOTION_HZ):
        host.m.send(name, **p)
    sim.run(host, until=3.0)
    (miss,) = host.last("m", "endstop_state")
    assert (miss["oid"], miss["triggered"]) == (10, 0)  # homing ended without the switch
    assert sim.build.phys == sim.build.lo and not sim.build.busy


@pytest.mark.parametrize(
    "case,reason",
    [
        ("reset_while_moving", MotionShutdown.RESET_WHILE_MOVING),
        ("step_in_past", MotionShutdown.STEP_IN_PAST),
        ("timer_too_close", MotionShutdown.TIMER_TOO_CLOSE),
        ("no_step_clock", MotionShutdown.NO_STEP_CLOCK),
        ("unknown_oid", MotionShutdown.UNKNOWN_OID),
        ("estop", MotionShutdown.EMERGENCY_STOP),
        ("heartbeat", MotionShutdown.HEARTBEAT_LOST),
        ("pwm_timeout", MotionShutdown.PWM_TIMEOUT),
        ("adc_range", MotionShutdown.ADC_OUT_OF_RANGE),
    ],
)
def test_motion_board_shuts_down_with_every_output_at_its_default(case, reason):
    sim, host = sim_and_host()
    m = host.m
    host.beat = True
    m.send("config_digital_out", oid=51, value=0)
    m.send("set_digital_out", oid=51, clock=host.mclock(0.05), value=1)
    max_s = 0.8 if case == "pwm_timeout" else 20.0
    m.send("config_pwm", oid=30, max_duration=round(max_s * MOTION_HZ), shutdown_value=0)
    m.send("config_analog_in", oid=40, sample_ticks=round(0.3 * MOTION_HZ), min_value=1000, max_value=64000,
           range_check_count=2)  # fmt: skip
    m.send("set_pwm", oid=30, clock=host.mclock(0.05), value=30000)
    m.send("reset_step_clock", oid=0, clock=host.mclock(0.1))
    m.send("set_next_step_dir", oid=0, dir=1)
    m.send("queue_step", oid=0, interval=round(0.01 * MOTION_HZ), count=200, add=0)
    sim.run(host, until=0.5)
    assert sim.motion.shutdown_reason is None and sim.motion.permit_pin() and sim.motion.duty("build_piston") > 0
    if case == "reset_while_moving":
        m.send("reset_step_clock", oid=0, clock=host.mclock(0.1))
    elif case == "step_in_past":
        m.send("reset_step_clock", oid=1, clock=host.mclock(-0.2))  # its steps would start 0.2 s ago
        m.send("queue_step", oid=1, interval=100, count=5, add=0)
    elif case == "timer_too_close":
        m.send("set_digital_out", oid=51, clock=host.mclock(-0.1), value=1)
    elif case == "no_step_clock":
        m.send("queue_step", oid=3, interval=100, count=5, add=0)
    elif case == "unknown_oid":
        m.send("set_pwm", oid=99, clock=host.mclock(0.1), value=1)
    elif case == "estop":
        m.send("emergency_stop")
    elif case == "heartbeat":
        host.beat = False  # the board heard heartbeats before: now they stop
    elif case == "pwm_timeout":
        pass  # set_pwm is never refreshed; max_duration is 0.5 s
    elif case == "adc_range":
        sim.rig.sensors["build_piston"].shorted = True
    sim.run(host, until=3.0)
    assert sim.motion.shutdown_reason is reason
    assert host.last("m", "shutdown")[0]["reason"] == int(reason)
    assert not sim.motion.permit_pin() and sim.motion.duty("build_piston") == 0
    assert not any(s.busy for s in sim.motion.steppers.values())
    before = sim.build.count
    m.send("reset_step_clock", oid=0, clock=host.mclock(0.1))  # ignored once shut down
    m.send("queue_step", oid=0, interval=100, count=5, add=0)
    sim.run(host, until=4.0)
    assert sim.build.count == before and sim.motion.ignored >= 2


def test_bed_ready_wire_needs_the_command_both_park_switches_no_moves_and_the_lower_door():
    sim, host = sim_and_host()
    host.beat = True
    for s in sim.recoater:
        s.phys = 0  # parked
    host.m.send("config_digital_out", oid=50, value=0)
    host.m.send("set_digital_out", oid=50, clock=host.mclock(0.05), value=1)
    sim.run(host, until=0.2)
    assert sim.bed_ready_wire()
    sim.recoater[1].phys = 5  # right side off its switch
    assert not sim.bed_ready_wire()
    sim.recoater[1].phys = 0
    host.m.send("reset_step_clock", oid=0, clock=host.mclock(0.05))
    host.m.send("queue_step", oid=0, interval=round(0.01 * MOTION_HZ), count=20, add=0)
    sim.run(host, until=0.3)
    assert sim.build.busy and not sim.bed_ready_wire()  # a bed has steps queued
    sim.run(host, until=1.0)
    assert not sim.build.busy and sim.bed_ready_wire()
    sim.lower_door_closed = False
    assert not sim.bed_ready_wire()


def test_inputs_are_reported_on_every_change_once_asked_for():
    sim, host = sim_and_host()
    host.beat = True
    for oid in (17, 18, 19):  # door A, door B, chain sense
        host.m.send("endstop_home", oid=oid, stepper_oid=0, clock=0, sample_ticks=1, sample_count=0, pin_value=1)
    sim.run(host, until=0.1)
    assert [p["triggered"] for p in host.last("m", "endstop_state")] == [1, 1, 0]  # chain not latched yet
    sim.fault(FaultKind.DOOR_OPEN, 0.2, 0.3)
    sim.run(host, until=1.0)
    door_a = [p["triggered"] for p in host.last("m", "endstop_state") if p["oid"] == 17]
    assert door_a == [1, 0, 1]


# ---------------------------------------------------------------------------------------------------------------------
# the scan board


def small_layer(seed=0):
    rng = np.random.default_rng(seed)
    runs = [VecRun(rng.uniform(-10, 10, (4, 2)), float(rng.uniform(2, 8)), 400.0, 2500.0) for _ in range(3)]
    return plan_layer(ScanLayer(1, 0.1, runs), GalvoCalibration(), Delays(), SCAN_TICK_HZ, 10.0, laser_on=True)


def test_scan_board_fast_path_gives_the_same_ticks_as_the_reference_model():
    segs = small_layer(1)
    cfg = ScanConfig(watchdog_ticks=WATCHDOG_MAX_TICKS)
    script = [cfg.message(), *layer_messages(1, segs), ("arm", {"layer": 1})]
    sim, host = sim_and_host(seed=5)
    sim.operator.auto_reset = False
    sim.chain.press_reset()
    sim.chain.permit = True
    for name, p in script:
        host.s.send(name, **p)
    sim.run(host, until=0.05)
    sim.scan.set_inputs(True, True)  # hold both inputs on (the sim would otherwise follow its own chain)
    sim.scan.light_ok = True
    start = sim.scan.tick + 2000
    sim.scan.ctrl.handle("layer_start", {"layer": 1, "clock": start & MASK})
    sim._propagate = lambda: None  # freeze the world: only the board's own ticks matter here
    sim.run(host, until=sim.scan.clock.time(start) + sum(s.ticks for s in segs) / SCAN_TICK_HZ + 0.05)
    assert sim.scan.ctrl.state == int(LayerState.DONE)
    lit = np.array(sim.scan.lit)
    x, y, p = expand_segments(segs)
    on = np.flatnonzero(p > 0)
    assert np.array_equal(lit[:, 0] - start, on)  # every laser tick at exactly its planned tick
    assert np.array_equal(lit[:, 4], x[on]) and np.array_equal(lit[:, 5], y[on]) and np.array_equal(lit[:, 6], p[on])
    # the same stream through a bare ScanController, ticked one by one
    ref = ScanController()
    events = [(0, "inputs", (True, True))] + [(0, "msg", (n, q)) for n, q in script]
    events.append((10, "msg", ("layer_start", {"layer": 1, "clock": 2000})))
    rx, ry, rp = ref.run_script(events, 2000 + sum(s.ticks for s in segs) + 10)
    assert np.array_equal(np.flatnonzero(rp > 0) - 2000, on)


def test_scan_board_watchdog_trips_on_the_same_tick_when_skipping_ahead():
    segs = small_layer(2)
    wd = 3000
    sim, host = sim_and_host(seed=6)
    for name, p in [ScanConfig(watchdog_ticks=wd).message(), *layer_messages(1, segs), ("arm", {"layer": 1})]:
        host.s.send(name, **p)
    host.s.send("heartbeat", clock=0)
    sim.run(host, until=0.05)
    hb = sim.scan.ctrl.last_hb
    sim.run(host, until=0.2)  # armed, no layer_start, no more heartbeats: the board skips ahead to the trip tick
    assert sim.scan.ctrl.latched == FAULT_WATCHDOG
    faults = host.last("s", "fault")
    assert faults and faults[0]["code"] == FAULT_WATCHDOG
    assert (faults[0]["clock"] - hb) & MASK == wd + 1  # the first tick past the watchdog, as tick by tick
    ref = ScanController()  # the same, ticked one by one from the last heartbeat
    ref.handle("scan_config", ScanConfig(watchdog_ticks=wd).message()[1])
    for name, p in [*layer_messages(1, segs), ("arm", {"layer": 1}), ("heartbeat", {"clock": 0})]:
        ref.handle(name, p)
    ref.run(wd + 5)
    assert [(c, p["code"]) for c, n, p in ref.outbox if n == "fault"] == [(wd + 1, FAULT_WATCHDOG)]


def test_scan_board_drops_the_laser_in_the_tick_the_interlock_drops():
    segs = small_layer(3)
    sim, host = sim_and_host(seed=7)
    sim.operator.auto_reset = False
    sim._propagate = lambda: None
    for name, p in [
        ScanConfig(watchdog_ticks=WATCHDOG_MAX_TICKS).message(),
        *layer_messages(1, segs),
        ("arm", {"layer": 1}),
    ]:
        host.s.send(name, **p)
    sim.run(host, until=0.05)
    sim.scan.set_inputs(True, True)
    sim.scan.light_ok = True
    start = sim.scan.tick + 500
    sim.scan.ctrl.handle("layer_start", {"layer": 1, "clock": start & MASK})
    _, _, p = expand_segments(segs)
    on = np.flatnonzero(p > 0)
    cut = start + int(on[len(on) // 2])
    sim.at(sim.scan.clock.time(cut) - 0.4 / SCAN_TICK_HZ, lambda: sim.scan.set_inputs(False, True))
    sim.run(host, until=sim.scan.clock.time(cut) + 0.05)
    lit = np.array(sim.scan.lit)
    assert lit[-1, 0] == cut - 1 and sim.scan.ctrl.state == int(LayerState.PAUSED)


# ---------------------------------------------------------------------------------------------------------------------
# powder, faults and the operator


def test_powder_account_flags_a_short_recoat():
    p = PowderModel(area_mm2=100.0, feed_level_mm=1.0, feed_top_mm=114.0, build_level_mm=113.0, build_end_mm=240.0,
                    overflow_mm=260.0)  # fmt: skip
    s = p.stroke(1.0, 300.0, feed_mm=1.12, build_mm=112.9)  # 0.12 mm fed for a 0.1 mm layer
    assert not s.short and s.deposited_mm3 == pytest.approx(10.0) and p.overflow == pytest.approx(2.0)
    s = p.stroke(2.0, 300.0, feed_mm=1.20, build_mm=112.8)  # only 0.08 mm fed
    assert s.short and s.needed_mm3 - s.deposited_mm3 == pytest.approx(2.0)
    s = p.stroke(3.0, 200.0, feed_mm=1.40, build_mm=112.7)  # the roller stopped before the build bin's far edge
    assert s.short and s.deposited_mm3 == 0.0


def test_a_job_fed_too_little_powder_is_flagged_in_the_sim(tmp_path):
    machine = builtin_profile()
    machine.process.feed_ratio = 0.8  # the feed bed rises less than the build bed drops
    job, machine = demo_job(base=1, scanned=1, cover=1, seed=3, machine=machine)
    path = write_bundle(job, machine, tmp_path / "short.tenthjob")
    sim, svc = run_print(path, config=ServiceConfig(allow_laser=True, preheat_rate=0))
    assert svc.state == "DONE"  # the service can't see powder...
    assert len(sim.powder.shorts) >= 2  # ...but the sim's account does
    assert any("layer short" in why for _, why in sim.violations)


def test_fault_injector_drives_the_sim_chain():
    sim, host = sim_and_host()
    sim.injector = FaultInjector([Injection(0.5, FaultKind.DOOR_OPEN, None, 0.4)])
    sim.chain.set_permit(True)
    sim.chain.press_reset()
    sim.run(host, until=0.2)
    sim.chain.release_reset()
    sim._world_changed = True
    sim.run(host, until=0.4)
    sim.operator.auto_reset = False
    seen = []
    sim.at(0.7, lambda: seen.append(sim.chain.signals.latched))
    sim.at(1.0, lambda: seen.append(sim.chain.door_closed))
    sim.run(host, until=1.2)
    assert seen == [False, True]
    assert not sim.chain.signals.latched  # closing the door does not re-latch the chain


def test_operator_presses_reset_only_when_the_chain_looks_safe():
    sim, host = sim_and_host()
    sim.chain.set_permit(True)
    sim.chain.open_door()
    sim._world_changed = True
    sim.motion.douts[51] = [0, 1]  # permit on
    sim.run(host, until=2.0)
    assert sim.operator.resets == 0 and not sim.chain.signals.latched
    sim.chain.close_door()
    sim._world_changed = True
    sim.run(host, until=3.0)
    assert sim.operator.resets == 1 and sim.chain.signals.latched and sim.chain.signals.supply_on


def test_unknown_faults_are_refused():
    sim, _ = sim_and_host()
    with pytest.raises(ValueError):
        sim.inject("gremlins", None, True)


def test_the_operator_class_can_resume_a_paused_service():
    class Fake:
        state = "PAUSED"
        resumed = 0

        def resume(self):
            self.resumed += 1

    sim, _ = sim_and_host()
    sim.chain.set_permit(True)
    sim.chain.latched = True
    op = Operator(auto_reset=False, resume_after_s=1.0, max_resumes=2)
    fake = Fake()
    for i in range(40):
        op.act(sim, fake, i * 0.25)
    assert fake.resumed == 2


@pytest.mark.parametrize("and_gate", [True, False])
def test_the_light_checker_catches_firmware_forcing_the_laser_on_while_the_roller_moves(tmp_path, and_gate):
    """A scan firmware bug forces full power during a recoat with the doors shut and the chain latched. The AND gate
    on sense and bed-ready keeps it dark; without the gate the sim's checker must catch the light."""
    job, machine = demo_job(base=2, scanned=1, cover=0, seed=9)
    path = write_bundle(job, machine, tmp_path / "bug.tenthjob")

    def setup(sim, svc):
        sim.fault(FaultKind.SCAN_FIRMWARE_STUCK_ON, 75.0, 2.0)  # mid-recoat of layer 2 (from about 70 s)

    world = WorldConfig(and_gate=and_gate)
    sim, svc = run_print(path, config=ServiceConfig(allow_laser=True, preheat_rate=0), world=world, setup=setup)
    assert svc.state == "DONE"
    if and_gate:
        assert sim.forced_light_s == 0 and sim.violations == []
    else:
        assert sim.forced_light_s == pytest.approx(2.0, abs=0.01)
        assert sim.violations and all("firmware forced the laser on" in why for _, why in sim.violations)
        assert any("not parked or moving" in why for _, why in sim.violations)
