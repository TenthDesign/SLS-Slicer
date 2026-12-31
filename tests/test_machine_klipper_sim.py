"""Whole Tenth jobs on a motion board running STOCK Klipper firmware, and the pieces that make that path safe.

Everything here is simulated. The board is ``sim_klipper.SimKlipperMCU``: a model of Klipper's MCU firmware written
from its documentation and from reading what its source does (no Klipper code), on the same simulated printer as
``sim.SimMotionMCU``. The print service is unchanged; it talks to the board through
``klipper_mcu.KlipperMotionPort``. Passing says the service, the adapter and that description of Klipper agree,
over lossy links and under the same faults as tests/test_machine_fulljob.py. It can't say a real Octopus behaves
this way, and nothing here touches wiring: the bed-ready series switches are a model of a harness not yet built.
"""

from __future__ import annotations

import random
from collections import Counter

import numpy as np
import pytest
from test_machine_fulljob import check_layer, lit_by_plan, mid_mark

from xeroform.machine import thermal as th
from xeroform.machine.boardmap import BoardMap, MotionShutdown
from xeroform.machine.bundle import write_bundle
from xeroform.machine.commands import MOTION_HZ, SCAN_TICK_HZ
from xeroform.machine.klipper_mcu import SHUTDOWN_REASONS, KlipperMotionPort, shutdown_reason
from xeroform.machine.protocol import Deframer, frame
from xeroform.machine.safety import Fault, FaultKind
from xeroform.machine.service import PrintService, ServiceConfig
from xeroform.machine.sim import BoardClock, LinkConfig, Operator, Simulator, SimStepper, WorldConfig, demo_job
from xeroform.machine.sim_klipper import KLIPPER_SHUTDOWN_STRINGS, SimKlipperMCU

LOSSY = LinkConfig(drop=0.02, corrupt=0.01)
MASK = 0xFFFF_FFFF


def write(tmp, name, **kw):
    job, machine = demo_job(**kw)
    return write_bundle(job, machine, tmp / name), machine


def start(path, machine, *, seed=1, cfg=None, op=None, lossy=True, **world):
    lc = LOSSY if lossy else LinkConfig()
    w = WorldConfig(motion_link=lc, scan_link=lc, motion_firmware="klipper", **world)
    sim = Simulator(machine, seed=seed, world=w, operator=op or Operator(resume_after_s=2.0))
    svc = PrintService(machine, sim.motion_port, sim.scan_port, cfg or ServiceConfig(allow_laser=True, preheat_rate=0))
    assert isinstance(sim.motion_port, KlipperMotionPort)
    assert svc.load(path), svc.events
    sim.temp_targets = dict(svc.bundle.process["temps"])
    svc.start()
    return sim, svc


def finish(sim, svc, limit=6000.0):
    sim.run(svc, stop=lambda: svc.finished, until=limit)


def run_until(sim, svc, pred, limit=6000.0):
    sim.run(svc, stop=lambda: svc.finished or pred(), until=limit)


def sign(sim, st) -> int:
    """Stock Klipper counts steps in pin-level direction; the host flips the direction of an inverted motor, so a
    board count times this is Tenth's count."""
    m = sim.machine
    invert = {"build_bed": m.build.invert, "feed_bed": m.feed.invert}.get(st.name)
    if invert is None:
        invert = m.recoater.invert[0 if st.name == "recoater_left" else 1]
    return -1 if invert else 1


def board_log(sim, *names):
    return [(c, n, f) for c, n, f in sim.motion.log if not names or n in names]


# ---------------------------------------------------------------------------------------------------------------------
# the heated job, laser armed in the sim, over lossy links, on stock Klipper


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kfull")
    path, machine = write(tmp, "full.tenthjob", seed=2, piston_c=60.0, walls_c=55.0, cool_rate=2.0, open_temp=50.0)
    sim, svc = start(path, machine, seed=2)
    finish(sim, svc)
    return sim, svc, machine, path


def test_full_heated_job_on_stock_klipper_runs_to_done(full):
    sim, svc, machine, path = full
    port = sim.motion_port
    assert svc.state == "DONE" and svc.outcome == "DONE", svc.outcome_reason
    assert svc.laser_enabled and sim.light_s > 0
    assert svc.fault_log == [] and not [e for e in svc.events if e.level == "fault"]
    assert sim.motion.shutdown_text is None and port.error is None and port.refused == []
    assert port.sessions == 1 and port.session.reconfigured
    assert [r.number for r in svc.layers] == list(range(1, 15)) and all(r.t_end is not None for r in svc.layers)


def test_final_positions_equal_the_job_totals_on_klipper(full):
    sim, svc, machine, path = full
    last = svc.targets[-1]
    for st, want in ((sim.build, last.build_steps), (sim.feed, last.feed_steps)):
        assert sign(sim, st) * (st.count - st.home_count) == want  # the board's own count
        assert st.phys - st.home_phys == want and st.lost_steps == 0  # where the bed really is
        assert -3 <= st.home_phys <= 0  # Klipper confirms the switch over 4 samples, 15 us apart, after a 100 us poll
    for st in sim.recoater:
        assert st.count == st.home_count and st.phys == st.home_phys and st.lost_steps == 0


def test_every_scanned_layer_scanned_once_in_order_on_klipper(full):
    sim, svc, machine, path = full
    assert [ld.layer for ld in sim.scan.loads] == [1, 2, 3, 4, 5, 6]
    last_tick = -1
    for n in range(1, 7):
        plan, rows = lit_by_plan(sim, svc, path, machine, n)
        on, missing = check_layer(plan, rows)
        assert missing.size == 0 and len(rows) == len(on)
        assert rows[0, 5] > last_tick
        last_tick = rows[-1, 5]


def test_no_light_with_a_precondition_false_and_heat_held_on_klipper(full):
    sim, svc, *_ = full
    assert sim.violations == []
    assert sim.powder.shorts == [] and len(sim.powder.spreads) == 14
    windows = [(r.t_scan_start, r.t_scan_end) for r in svc.layers if r.scan]
    targets = {"piston": 60.0, "walls": 55.0}
    for a, b in windows:
        for t, temps, _ in sim.thermal_log:
            if a - 0.3 <= t <= b + 0.3:
                for name, temp in temps.items():
                    want = targets.get(sim.heater_group[name], 0.0)
                    if want:
                        assert abs(temp - want) < 2.5, (name, temp)


def test_the_job_used_only_stock_klipper_commands_over_lossy_links(full):
    sim, svc, *_ = full
    used = Counter(n for _, n, _ in sim.motion.log)
    # homing on Klipper's trsync, renewed by the host; safety inputs on buttons; drains by position queries
    assert used["trsync_start"] == 4 and used["trsync_set_timeout"] > 40 and used["endstop_home"] >= 8
    assert used["buttons_add"] == 13 and used["buttons_query"] >= 2 and used["buttons_ack"] >= 5
    assert used["endstop_query_state"] >= 14 * 2 and used["stepper_get_position"] >= 14 * 3
    assert used["queue_step"] > 1000 and used["queue_digital_out"] > 1000
    assert sim.motion.dropped_steps == 0 and sim.motion.protocol_errors == 0
    for p in sim.link_stats().values():
        assert p["dropped"] > 20 and p["corrupted"] > 10
    assert sim.motion_port.session.link.stats.retransmits > 0


def test_bed_ready_went_on_only_after_the_board_confirmed_every_queue_drained(full):
    """From the board's own log: before every "bed-ready on", each stepper that had steps since the last one was
    asked for its position after its last step, and bed-ready's own clock is after every last step."""
    sim, svc, *_ = full
    port = sim.motion_port
    ad = port.session.adapter
    br = ad.k_digital[port.map.bed_ready_out]
    steppers = set(ad.k_stepper.values())
    raises = 0
    moved: set[int] = set()
    asked_after: dict[int, bool] = {}
    last_step: dict[int, int] = {}
    widen = lambda c32, now: now + ((((c32 - now) & MASK) ^ 0x80000000) - 0x80000000)  # noqa: E731
    for c, n, f in sim.motion.log:
        if n == "reset_step_clock":
            last_step[f["oid"]] = widen(f["clock"], c)
        elif n == "queue_step":
            k, i, a = f["count"], f["interval"], f["add"]
            last_step[f["oid"]] = last_step[f["oid"]] + k * i + a * (k * (k - 1) // 2)
            moved.add(f["oid"])
            asked_after[f["oid"]] = False
        elif n == "stepper_get_position" and f["oid"] in last_step and c > last_step[f["oid"]]:
            asked_after[f["oid"]] = True
        elif n == "queue_digital_out" and f["oid"] == br and f["on_ticks"]:
            raises += 1  # a raise, or the host refreshing an "on" before its 1 s deadman
            assert all(asked_after.get(o, True) for o in moved & steppers), (c, moved, asked_after)
            assert all(widen(f["clock"], c) > s for s in last_step.values())
    assert raises >= 6  # at least one per scanned layer


# ---------------------------------------------------------------------------------------------------------------------
# faults mid-print, on stock Klipper


@pytest.fixture(scope="module")
def jobs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kjobs")
    slow = dict(runs=8, speed_mm_s=(300.0, 500.0))
    return {
        "slow": write(tmp, "slow.tenthjob", seed=3, **slow),
        "plain": write(tmp, "plain.tenthjob", seed=4),
        "hot": write(tmp, "hot.tenthjob", seed=7, piston_c=60.0, walls_c=55.0, cool_rate=2.0),
        "short": write(tmp, "short.tenthjob", seed=4, base=2, scanned=2, cover=1),
    }


def test_door_opened_mid_scan_on_klipper_light_off_same_tick_then_resumes_without_double_marking(jobs):
    path, machine = jobs["slow"]
    sim, svc = start(path, machine, seed=3)
    tick = mid_mark(sim, svc, path, machine, layer=4)
    t_door = sim.scan.clock.time(tick) - 0.5 / SCAN_TICK_HZ
    sim.fault(FaultKind.DOOR_OPEN, t_door, 1.0)
    finish(sim, svc)
    assert svc.state == "DONE", svc.outcome_reason
    assert [r.fault for r in svc.fault_log] == [Fault.LASER_DOOR_OPEN]
    plan, rows = lit_by_plan(sim, svc, path, machine, 4)
    before = rows[rows[:, 5] < tick]
    assert before[-1, 5] == tick - 1
    assert sim.violations == []
    check_layer(plan, rows, interruptions=1)
    # the host heard the door through Klipper's buttons reports (door_a, door_b), both ways
    door = svc.map.input_oid("door_a")
    assert svc.inputs[door] == 1 and sim.motion.shutdown_text is None


def test_emergency_stop_mid_scan_on_klipper_aborts_with_everything_off(jobs):
    path, machine = jobs["slow"]
    sim, svc = start(path, machine, seed=5)
    tick = mid_mark(sim, svc, path, machine, layer=2)
    t_stop = sim.scan.clock.time(tick)
    sim.fault(FaultKind.ESTOP, t_stop)
    finish(sim, svc)
    sim.run(svc, until=sim.t + 3.0)
    assert svc.state == "FAULT" and Fault.ESTOP_PRESSED in {r.fault for r in svc.fault_log}
    lit = np.array(sim.scan.lit)
    assert lit[lit[:, 7] > 0, 0].max() < sim.scan.clock.ticks(t_stop) + 1
    assert not sim.chain.signals.supply_on and not sim.bed_ready_wire() and not sim.motion.permit_pin()
    assert all(sim.motion.duty(n) == 0 for n in sim.rig.plants)
    assert not svc.axes.build.homed
    assert sim.violations == []


def test_lost_motion_link_on_klipper_the_board_shuts_itself_down_by_max_duration(jobs):
    """Stock Klipper has no heartbeat: with the Pi gone, permit's (and the heaters') max_duration runs out and the
    firmware shuts down with "Missed scheduling of next digital out event" (OUTPUT_TIMEOUT)."""
    path, machine = jobs["plain"]
    sim, svc = start(path, machine, seed=7)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    t_cut = sim.t + 1.0
    sim.fault(FaultKind.MOTION_LINK_LOST, t_cut, 5.0)
    finish(sim, svc)
    assert svc.state == "FAULT" and Fault.MOTION_LINK_LOST in {r.fault for r in svc.fault_log}
    assert svc.now - t_cut < 1.0
    sim.run(svc, until=sim.t + 3.0)
    assert sim.motion.shutdown_text == "Missed scheduling of next digital out event"
    assert sim.motion.shutdown_reason is MotionShutdown.OUTPUT_TIMEOUT
    t_down = sim.motion.time(sim.motion.shutdown_clock)
    assert t_cut < t_down < t_cut + 1.0 + 0.5  # permit's 1 s deadman, from its last refresh before the cut
    assert not sim.motion.permit_pin() and not sim.chain.signals.latched and not sim.bed_ready_wire()
    lit = np.array(sim.scan.lit)
    assert (lit[:, 0] < sim.scan.clock.ticks(t_cut)).all()
    assert sim.violations == []


def test_frozen_host_on_klipper_the_board_drops_permit_by_itself(jobs):
    path, machine = jobs["plain"]
    sim, svc = start(path, machine, seed=11)
    run_until(sim, svc, lambda: svc.state == "SETTLE" and svc.layer == 6)
    t_freeze = sim.t + 0.05
    sim.fault(FaultKind.HOST_FROZEN, t_freeze)
    sim.run(svc, until=sim.t + 3.0)
    assert sim.motion.shutdown_reason is MotionShutdown.OUTPUT_TIMEOUT
    assert not sim.motion.permit_pin() and not sim.chain.signals.latched
    assert all(sim.motion.duty(n) == 0 for n in sim.rig.plants)
    assert sim.violations == []


def test_heater_runaway_on_klipper_opens_the_heaters_and_the_bed_cools(jobs):
    path, machine = jobs["hot"]
    sim, svc = start(path, machine, seed=8)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    t_fault = sim.t + 1.0
    sim.fault("heater_runaway", t_fault, target="build_piston")
    finish(sim, svc, limit=8000)
    assert svc.state == "FAULT" and Fault.HEATER_FAULT in {r.fault for r in svc.fault_log}
    assert svc.group.fault.heater == "build_piston"
    assert svc.group.fault.kind in (th.OUT_OF_RANGE, th.NOT_HEATING, th.UNDER_TEMP)
    t_abort = next(e.t for e in svc.events if e.message.startswith("Stopping:"))
    assert t_abort - t_fault < 60
    after = [(t, d) for t, _, d in sim.thermal_log if t > t_abort + 0.6]
    assert after and all(all(v == 0 for v in d.values()) for _, d in after)
    peak = max(max(v.values()) for _, v, _ in sim.thermal_log)
    assert peak < machine.heaters[0].max_temp - 5
    assert sim.violations == []


def test_recoater_that_misses_park_on_klipper_pauses_rehomes_and_finishes(jobs):
    path, machine = jobs["plain"]
    sim, svc = start(path, machine, seed=9)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    sim.fault("recoater_stall", sim.t + 9.0, target="left")
    finish(sim, svc)
    assert svc.state == "DONE", svc.outcome_reason
    paused = [e for e in svc.events if e.state == "PAUSED" and "not confirmed in its park" in e.message]
    assert len(paused) == 1 and paused[0].layer == 7
    assert any(e.message == "Homing the recoater again." for e in svc.events)
    left = sim.recoater[0]
    assert left.lost_steps == round(6.0 * sim.spm_rec)
    assert left.phys == left.home_phys and -2 <= left.home_phys <= 0
    assert sim.violations == [] and sim.powder.shorts == [] and len(sim.scan.loads) == 6
    # the park check read each switch with endstop_query_state (a fresh pin read), not a cached homing result
    assert sim.motion_port.refused == []


def test_thermistor_out_of_its_window_on_klipper_reads_as_a_temperature_fault(jobs):
    path, machine = jobs["hot"]
    sim, svc = start(path, machine, seed=12)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 6)
    sim.at(sim.t + 0.5, lambda: setattr(sim.rig.sensors["feed_walls"], "shorted", True), "short a thermistor")
    finish(sim, svc, limit=8000)
    assert sim.motion.shutdown_text == "ADC out of range"
    assert svc.motion_shutdown is MotionShutdown.ADC_OUT_OF_RANGE
    assert any("a temperature reading left its safe range" in e.message for e in svc.events)
    assert not any("stopped hearing from the Pi" in e.message for e in svc.events)
    assert svc.state == "FAULT" and all(sim.motion.duty(n) == 0 for n in sim.rig.plants)
    assert sim.violations == []


def test_emergency_stop_from_the_pi_on_klipper_is_told_as_an_emergency_stop(jobs):
    path, machine = jobs["short"]
    sim, svc = start(path, machine, seed=13, lossy=False)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 2)
    svc.motion.link.send("emergency_stop")
    finish(sim, svc)
    assert sim.motion.shutdown_text == "Command request"
    assert svc.motion_shutdown is MotionShutdown.EMERGENCY_STOP
    shut = [e.message for e in svc.events if e.message.startswith("The motor board shut down")]
    assert shut == ["The motor board shut down: the Pi sent an emergency stop."]


def test_homing_deadman_on_klipper_stops_the_motor_and_the_operator_is_told_why(jobs):
    """The board's reports stop for 0.4 s mid-homing: the trsync's deadman (0.25 s) runs out on the board, which
    stops the bed by itself; the job ends with the reason in the service's own log, not a bare "never reached"."""
    path, machine = jobs["short"]
    sim, svc = start(path, machine, seed=5, lossy=False)
    run_until(sim, svc, lambda: svc.state == "HOMING")
    t = sim.t + 1.0
    sim.fault("motion_rx_lost", t, duration_s=0.4)
    finish(sim, svc)
    assert svc.state == "FAULT" and "Homing failed" in svc.outcome_reason
    told = [e.message for e in svc.events if e.message.startswith("Motor board: homing")]
    assert told and all("deadman ran out" in m for m in told), told
    assert sim.motion.shutdown_text is None  # a deadman stop is not a shutdown: the board just stopped the motor
    st = next(o for k, o in sim.motion.objects.values() if k == "stepper" and o.st is sim.build)
    assert st.need_reset and not sim.build.busy
    assert sim.violations == []


def test_a_second_and_third_job_on_the_same_powered_klipper_board(jobs):
    """The port keeps its session between jobs: the board keeps its configuration (same CRC), its clock fit and its
    link; the service's own reset only clears the port's mailbox."""
    path, machine = jobs["short"]
    sim, svc = start(path, machine, seed=14)
    for n in range(3):
        if n:
            assert svc.load(path)
            svc.start()
        finish(sim, svc, limit=sim.t + 900)
        assert svc.state == "DONE", svc.outcome_reason
    port = sim.motion_port
    assert port.sessions == 1 and sum(n == "finalize_config" for _, n, _ in sim.motion.log) == 1
    assert sim.violations == []


# ---------------------------------------------------------------------------------------------------------------------
# the stock-Klipper board model on its own (a bare board on a bench: no printer, a host that frames by hand)


class _World:
    _world_changed = False

    def _rig_to(self, t):
        return None

    def _on_adc(self, name, t):
        return None


class Bench:
    """One SimKlipperMCU, every input a settable logical level, every block it sends kept with its board clock."""

    def __init__(self, temp16: int = 30000):
        machine = demo_job()[1]
        self.map = BoardMap.for_profile(machine)
        self.steppers = {o: SimStepper(f"s{o}", o, 10_000, -100, 10**7) for o in self.map.steppers}
        self.level = {o: 1 for o in self.map.all_inputs}  # all closed / OK
        readers = {o: (lambda o=o: self.level[o]) for o in self.map.all_inputs}
        self.sent: list[tuple[int, bytes]] = []
        self.temp16 = temp16
        self.board = SimKlipperMCU(_World(), self.map, BoardClock(MOTION_HZ), self, self.steppers, readers,
                                   lambda name: self.temp16)  # fmt: skip
        self.deframer = Deframer()
        self.out: list[tuple[int, str, dict]] = []

    def write(self, data: bytes) -> None:  # the board's to-host pipe
        self.sent.append((self.board.now, data))
        for _seq, payload in self.deframer.feed(data):
            if payload:
                self.out += [(self.board.now, n, f) for n, f in self.board.kd.decode(payload)]

    def cmd(self, name: str, **f) -> None:
        self.board.receive(frame(self.board.seq, self.board.kd.encode(name, **f)), 0.0)

    def at(self, seconds: float) -> int:
        return self.board.now + round(seconds * MOTION_HZ)

    def run(self, seconds: float) -> None:
        self.board.advance(self.at(seconds))

    def got(self, name: str) -> list[tuple[int, dict]]:
        return [(c, f) for c, n, f in self.out if n == name]

    def pin(self, wire_kind: str, name: str) -> str:
        return next(w.pin.lstrip("^!") for w in self.map.wires if w.kind == wire_kind and w.name == name)


REST = round(0.002 * MOTION_HZ)


def _buttons_bench(retransmit=8):
    b = Bench()
    b.cmd("allocate_oids", count=1)
    b.cmd("config_buttons", oid=0, button_count=2)
    b.cmd("finalize_config", crc=1)
    b.cmd("buttons_add", oid=0, pos=0, pin=b.pin("input", "estop"), pull_up=1)
    b.cmd("buttons_add", oid=0, pos=1, pin=b.pin("input", "remote"), pull_up=1)
    return b


def test_buttons_report_a_level_seen_on_two_samples_and_nothing_for_a_matching_seed():
    b = _buttons_bench()
    est = b.map.input_oid("estop")
    start = b.at(0.01)
    b.cmd("buttons_query", oid=0, clock=start & MASK, rest_ticks=REST, retransmit_count=8, invert=0)
    b.run(0.1)
    assert b.got("buttons_state") == []  # pins (active low, both OK: raw 0) equal the seed 0: nothing to report
    start = b.at(0.01)
    b.cmd("buttons_query", oid=0, clock=start & MASK, rest_ticks=REST, retransmit_count=8, invert=3)
    b.run(0.1)
    ((c, f),) = b.got("buttons_state")[:1]
    assert c == start + REST and f["state"] == b"\x00" and f["ack_count"] == 0  # the second sample confirms
    b.cmd("buttons_ack", oid=0, count=1)
    # the e-stop opens between two samples: reported at the second sample after it, raw bit 0 high
    b.out.clear()
    t_change = b.board.now + REST // 3
    b.board.advance(t_change)
    b.level[est] = 0
    b.board._sample_inputs()
    b.run(0.05)
    sends = b.got("buttons_state")  # resent every 8 samples until acked
    (c, f) = sends[0]
    first = start + -(-(t_change - start) // REST) * REST
    assert c == first + REST and f["state"] == b"\x01" and f["ack_count"] == 1
    gaps = [c2 - c1 for (c1, _), (c2, _) in zip(sends, sends[1:])]
    assert all(g == f for _, g in sends) and gaps == [8 * REST] * len(gaps)
    b.cmd("buttons_ack", oid=0, count=1)
    # a glitch shorter than one sample, between two samples, is never seen
    b.out.clear()
    g0 = start + -(-(b.board.now - start) // REST) * REST + REST // 4
    b.board.advance(g0)
    b.level[est] = 1
    b.board._sample_inputs()
    b.board.advance(g0 + REST // 2)
    b.level[est] = 0
    b.board._sample_inputs()
    b.run(0.05)
    assert b.got("buttons_state") == []


def test_buttons_resend_until_acked_and_keep_at_most_eight_reports():
    b = _buttons_bench()
    est = b.map.input_oid("estop")
    start = b.at(0.01)
    b.cmd("buttons_query", oid=0, clock=start & MASK, rest_ticks=REST, retransmit_count=8, invert=0)
    b.run(0.02)
    b.level[est] = 0
    b.board._sample_inputs()
    b.run(0.1)
    sends = b.got("buttons_state")
    assert len(sends) >= 5 and all(f["state"] == b"\x01" for _, f in sends)
    gaps = {c2 - c1 for (c1, _), (c2, _) in zip(sends, sends[1:])}
    assert gaps == {8 * REST}  # retransmit_count samples apart
    b.cmd("buttons_ack", oid=0, count=1)
    b.out.clear()
    b.run(0.1)
    assert b.got("buttons_state") == []
    # ten changes, none acked: the queue holds eight, the board's own state still follows the pins
    for _ in range(10):
        b.level[est] ^= 1
        b.board._sample_inputs()
        b.run(0.01)
    (_, f) = b.got("buttons_state")[-1]
    assert len(f["state"]) == 8 and f["ack_count"] == 1
    obj = b.board.objects[0][1]
    assert obj.pressed == (1 - b.level[est]) and len(obj.reports) == 8


def test_digital_out_max_duration_shuts_the_board_down_like_klipper():
    b = Bench()
    permit = b.pin("output", "permit")
    b.cmd("allocate_oids", count=1)
    md = round(0.1 * MOTION_HZ)
    b.cmd("config_digital_out", oid=0, pin=permit, value=0, default_value=0, max_duration=md)
    b.cmd("finalize_config", crc=1)
    on = b.at(0.01)
    b.cmd("queue_digital_out", oid=0, clock=on & MASK, on_ticks=1)
    b.run(0.05)
    assert b.board.permit_pin()
    b.cmd("queue_digital_out", oid=0, clock=(on + md // 2) & MASK, on_ticks=1)  # a refresh in time
    b.run(0.1)
    assert b.board.shutdown_text is None and b.board.permit_pin()
    b.run(0.2)  # nothing more: the output stays on past its max_duration
    assert b.board.shutdown_text == "Missed scheduling of next digital out event"
    assert b.board.shutdown_clock == on + md // 2 + md and not b.board.permit_pin()
    assert shutdown_reason(b.board.shutdown_text) is MotionShutdown.OUTPUT_TIMEOUT
    # a change scheduled after the end time is refused when it arrives
    b = Bench()
    b.cmd("allocate_oids", count=1)
    b.cmd("config_digital_out", oid=0, pin=permit, value=0, default_value=0, max_duration=md)
    b.cmd("finalize_config", crc=1)
    on = b.at(0.01)
    b.cmd("queue_digital_out", oid=0, clock=on & MASK, on_ticks=1)
    b.run(0.02)
    b.cmd("queue_digital_out", oid=0, clock=(on + md + 10) & MASK, on_ticks=1)
    assert b.board.shutdown_text == "Scheduled digital out event will exceed max_duration"
    assert shutdown_reason(b.board.shutdown_text) is MotionShutdown.MAX_DURATION_EXCEEDED


def test_soft_pwm_heater_duty_and_the_adc_range_check():
    b = Bench(temp16=30000)
    heater, therm = b.pin("heater", "build_piston"), b.pin("thermistor", "build_piston")
    b.cmd("allocate_oids", count=2)
    cycle = round(0.1 * MOTION_HZ)
    b.cmd("config_digital_out", oid=0, pin=heater, value=0, default_value=0, max_duration=round(3 * MOTION_HZ))
    b.cmd("set_digital_out_pwm_cycle", oid=0, cycle_ticks=cycle)
    b.cmd("config_analog_in", oid=1, pin=therm)
    b.cmd("finalize_config", crc=1)
    b.cmd("queue_digital_out", oid=0, clock=b.at(0.01) & MASK, on_ticks=cycle // 4)
    rest = round(0.3 * MOTION_HZ)
    raw12 = round(30000 * 4095 / 65535)
    b.cmd("query_analog_in", oid=1, clock=b.at(0.02) & MASK, sample_ticks=round(0.001 * MOTION_HZ), sample_count=8,
          rest_ticks=rest, bytes_per_report=2, min_value=raw12 * 8 - 100, max_value=raw12 * 8 + 100,
          range_check_count=3)  # fmt: skip
    b.run(1.0)
    assert b.board.duty("build_piston") == pytest.approx(0.25)
    reports = b.got("analog_in_state")  # at 0.02, 0.32, 0.62 and 0.92 s
    assert len(reports) == 4 and all(int.from_bytes(f["values"], "little") == raw12 * 8 for _, f in reports)
    b.temp16 = 20000  # out of the window: three bad sums in a row
    b.run(0.65)
    assert b.board.shutdown_text is None
    b.run(0.3)
    assert b.board.shutdown_text == "ADC out of range" and b.board.duty("build_piston") == 0.0


def test_a_trsync_stop_drops_steps_until_the_clock_is_reset_and_trsync_trigger_always_answers():
    b = Bench()
    step = b.map.wire("stepper", 0).pin
    dirp = b.map.wire("stepper", 0).dir_pin
    st = b.steppers[0]
    b.cmd("allocate_oids", count=2)
    b.cmd("config_stepper", oid=0, step_pin=step, dir_pin=dirp, invert_step=0, step_pulse_ticks=360)
    b.cmd("config_trsync", oid=1)
    b.cmd("finalize_config", crc=1)
    t0 = b.at(0.01)
    b.cmd("trsync_start", oid=1, report_clock=t0 & MASK, report_ticks=round(0.075 * MOTION_HZ), expire_reason=4)
    b.cmd("stepper_stop_on_trigger", oid=0, trsync_oid=1)
    b.cmd("trsync_set_timeout", oid=1, clock=(t0 + round(0.25 * MOTION_HZ)) & MASK)
    b.cmd("reset_step_clock", oid=0, clock=t0 & MASK)
    b.cmd("set_next_step_dir", oid=0, dir=1)
    b.cmd("queue_step", oid=0, interval=18_000, count=1000, add=0)  # 0.1 s apart... for 100 s
    b.run(0.2)
    b.cmd("trsync_trigger", oid=1, reason=2)
    (_, f), *_ = [x for x in b.got("trsync_state") if x[1]["can_trigger"] == 0]
    assert f["trigger_reason"] == 2 and f["clock"] == 0 and not st.busy  # the answer carries no time
    count = st.count
    b.cmd("trsync_trigger", oid=1, reason=3)  # already fired: answered with the first reason
    assert b.got("trsync_state")[-1][1]["trigger_reason"] == 2
    b.cmd("queue_step", oid=0, interval=18_000, count=5, add=0)
    b.run(0.2)
    assert st.count == count and b.board.dropped_steps == 1 and b.board.shutdown_text is None
    b.cmd("reset_step_clock", oid=0, clock=b.at(0.01) & MASK)
    b.cmd("set_next_step_dir", oid=0, dir=1)
    b.cmd("queue_step", oid=0, interval=18_000, count=5, add=0)
    b.run(0.2)
    assert st.count == count + 5
    # the host's own deadman: no renewal, the trsync fires by itself with its expire reason
    t1 = b.at(0.01)
    b.cmd("trsync_start", oid=1, report_clock=t1 & MASK, report_ticks=round(0.075 * MOTION_HZ), expire_reason=4)
    b.cmd("trsync_set_timeout", oid=1, clock=(t1 + round(0.25 * MOTION_HZ)) & MASK)
    b.out.clear()
    b.run(0.5)
    reports = [f for _, f in b.got("trsync_state")]
    fired = next(i for i, f in enumerate(reports) if f["can_trigger"] == 0)
    assert reports[fired] == {"oid": 1, "can_trigger": 0, "trigger_reason": 4,
                              "clock": (t1 + round(0.25 * MOTION_HZ)) & MASK}  # fmt: skip
    # the report timer runs on after firing (a host that missed the first report still hears of it) ...
    later = reports[fired + 1 :]
    assert len(later) >= 2 and all(f["can_trigger"] == 0 and f["trigger_reason"] == 4 for f in later)
    # ... until the host's trsync_trigger, which stops it
    b.cmd("trsync_trigger", oid=1, reason=3)
    b.out.clear()
    b.run(0.5)
    assert b.got("trsync_state") == []


def test_in_shutdown_only_the_allowed_commands_are_answered():
    b = Bench()
    b.cmd("allocate_oids", count=1)
    b.cmd("config_endstop", oid=0, pin=b.pin("endstop", "build_bed"), pull_up=1)
    b.cmd("finalize_config", crc=1)
    b.level[b.map.build_endstop] = 1
    b.cmd("endstop_query_state", oid=0)
    assert b.got("endstop_state")[-1][1]["pin_value"] == 1  # a fresh read: pressed reads high
    b.level[b.map.build_endstop] = 0
    b.cmd("endstop_query_state", oid=0)
    assert b.got("endstop_state")[-1][1]["pin_value"] == 0
    b.cmd("emergency_stop")
    assert b.got("shutdown")[-1][1]["static_string_id"] == "Command request"
    b.cmd("endstop_query_state", oid=0)
    b.cmd("get_clock")
    assert [n for _, n, _ in b.out[-2:]] == ["is_shutdown", "clock"]
    b.cmd("get_config")
    assert b.got("config")[-1][1]["is_shutdown"] == 1


# ---------------------------------------------------------------------------------------------------------------------
# shutdown reasons


def test_every_klipper_shutdown_string_has_a_meaning_and_none_reads_as_a_lost_heartbeat():
    for text in KLIPPER_SHUTDOWN_STRINGS:
        if text == "Shutdown cleared when not shutdown":
            continue  # only clear_shutdown raises it; Tenth's host never sends that
        assert shutdown_reason(text) is not MotionShutdown.UNKNOWN, text
    assert all(code is not MotionShutdown.HEARTBEAT_LOST for code in SHUTDOWN_REASONS.values())
    four = {"Command request": MotionShutdown.EMERGENCY_STOP, "ADC out of range": MotionShutdown.ADC_OUT_OF_RANGE,
            "Missed scheduling of next digital out event": MotionShutdown.OUTPUT_TIMEOUT,
            "Scheduled digital out event will exceed max_duration": MotionShutdown.MAX_DURATION_EXCEEDED}  # fmt: skip
    for text, code in four.items():
        assert shutdown_reason(text) is code
    assert len({code.reason for code in four.values()}) == 4  # four different things told to the operator
    assert shutdown_reason("something new") is MotionShutdown.UNKNOWN and shutdown_reason(77) is MotionShutdown.UNKNOWN


# ---------------------------------------------------------------------------------------------------------------------
# bed-ready: wired through the switches, and the host's own interlocks


def test_the_bed_ready_line_is_cut_by_either_park_switch_or_the_lower_door_whatever_the_pin_says():
    sim = Simulator(demo_job()[1], seed=1, world=WorldConfig(motion_firmware="klipper"))
    for st in sim.recoater:
        st.phys = 0  # parked
    sim.force_bed_ready = True  # the Octopus's bed-ready pin stuck high (a host bug or a broken board)
    assert sim.bed_ready_wire()
    sim.recoater[1].phys = 5  # right side off its switch
    assert not sim.bed_ready_wire()
    sim.recoater[1].phys = 0
    sim.lower_door_closed = False
    assert not sim.bed_ready_wire()
    sim.lower_door_closed = True
    sim.force_bed_ready = False
    assert not sim.bed_ready_wire()  # and nothing without the pin


class PortHost:
    """A minimal host for the port alone: polls it, keeps what it hands back."""

    def __init__(self, port):
        self.port, self.msgs, self.inputs = port, [], {}

    def poll(self, t):
        for n, f in self.port.poll(t):
            self.msgs.append((t, n, f))
            if n == "endstop_state":
                self.inputs[f["oid"]] = f["triggered"]
        return self.port.next_time()

    def got(self, name):
        return [f for _, n, f in self.msgs if n == name]


def _port_bench(seed=1, lossy=False, **world):
    lc = LinkConfig(drop=0.05, corrupt=0.02) if lossy else LinkConfig()
    sim = Simulator(demo_job()[1], seed=seed, operator=Operator(auto_reset=False),
                    world=WorldConfig(motion_firmware="klipper", motion_link=lc, **world))  # fmt: skip
    host = PortHost(sim.motion_port)
    sim.run(host, stop=lambda: sim.motion_port.ready, until=20.0)
    assert sim.motion_port.ready, sim.motion_port.events
    return sim, host


def test_the_port_refuses_bed_ready_before_the_board_confirms_the_drain_and_stops_a_move_under_bed_ready():
    sim, host = _port_bench()
    port, m = sim.motion_port, sim.map
    now = port.clock_at(sim.t)
    ahead = lambda s: (now + round(s * MOTION_HZ)) & MASK  # noqa: E731
    for name, f in (("reset_step_clock", {"oid": m.feed_stepper, "clock": ahead(0.5)}),
                    ("set_next_step_dir", {"oid": m.feed_stepper, "dir": 1}),
                    ("queue_step", {"oid": m.feed_stepper, "interval": 180_000, "count": 20, "add": 0})):  # fmt: skip
        port.send_message(name, f)
    port.send_message("set_digital_out", {"oid": m.bed_ready_out, "clock": ahead(0.51), "value": 1})  # mid-move
    port.send_message("set_digital_out", {"oid": m.bed_ready_out, "clock": ahead(0.6), "value": 1})  # after it
    assert [n for _, n, _ in port.refused] == ["set_digital_out"] * 2
    assert "still has steps" in port.refused[0][2] and "before the board confirmed" in port.refused[1][2]
    sim.run(host, stop=lambda: bool(host.got("moves_done")), until=sim.t + 3.0)
    assert host.got("moves_done") and port.session.adapter.pending == set()
    # the drain query went out after the last step, and only then did bed-ready get through
    br = port.session.adapter.k_digital[m.bed_ready_out]
    assert not any(n == "queue_digital_out" and f["oid"] == br for _, n, f in sim.motion.log)
    now = port.clock_at(sim.t)
    port.send_message("set_digital_out", {"oid": m.bed_ready_out, "clock": (now + round(0.4 * MOTION_HZ)) & MASK,
                                          "value": 1})  # fmt: skip
    sim.run(host, until=sim.t + 0.5)
    assert sim.motion.bed_ready_output() and sim.motion.shutdown_text is None
    # a move while bed-ready is on: the port stops the board rather than send part of a sequence
    port.send_message("queue_step", {"oid": m.feed_stepper, "interval": 180_000, "count": 5, "add": 0})
    sim.run(host, until=sim.t + 0.2)
    assert "while bed-ready is on" in port.refused[-1][2]
    assert sim.motion.shutdown_text == "Command request" and not sim.motion.bed_ready_output()
    assert host.got("shutdown")[0]["reason"] == int(MotionShutdown.EMERGENCY_STOP)


def test_the_port_refuses_a_config_that_differs_from_its_own():
    sim, host = _port_bench()
    port = sim.motion_port
    port.send_message("config_stepper", {"oid": 0, "invert_dir": 0})
    assert port.error is None
    port.send_message("config_pwm", {"oid": 30, "max_duration": 1, "shutdown_value": 0})
    assert "differently" in port.error


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_safety_input_changes_reach_the_host_over_a_lossy_link(seed):
    """Doors, e-stop, key, remote plug, safety power, lower door and bin levers toggled at random (bursts a few ms
    apart and quiet spells), over a link that drops 5 % and damages 2 % of writes both ways: at every quiet spell
    the host's view of all thirteen inputs equals the world's, through Klipper's buttons reports alone."""
    sim, host = _port_bench(seed=seed, lossy=True)
    sim.chain.release_reset()
    safety = set(dict(sim.map.inputs).values())
    t0 = sim.t
    sim.run(host, stop=lambda: safety <= set(host.inputs), until=t0 + 2.0)
    assert safety <= set(host.inputs), "the first buttons reports never came"
    assert sim.t - t0 < 1.0  # the first query's seed differs from a mostly-OK machine: no retry needed
    rng = random.Random(seed)
    c = sim.chain
    knobs = [
        lambda on: c.close_door() if on else c.open_door(),
        lambda on: c.release_estop() if on else c.press_estop(),
        lambda on: c.set_key(on),
        lambda on: c.set_remote(on),
        lambda on: c.set_power(on),
        lambda on: setattr(sim, "lower_door_closed", on),
        lambda on: setattr(sim, "levers_up", on),
    ]
    readers = sim.motion.inputs
    mismatches, checks = [], []

    def check():
        want = {o: int(r()) for o, r in readers.items() if o in safety}
        got = {o: host.inputs.get(o) for o in want}
        checks.append(sim.t)
        if got != want:
            mismatches.append((sim.t, {o: (got[o], want[o]) for o in want if got[o] != want[o]}))

    t = sim.t + 0.1
    for _ in range(60):
        burst = rng.random() < 0.4
        for _ in range(rng.randint(3, 9) if burst else 1):
            k, on = rng.randrange(len(knobs)), rng.random() < 0.5
            sim.at(t, lambda k=k, on=on: knobs[k](on), "toggle")
            t += rng.uniform(0.001, 0.006) if burst else rng.uniform(0.01, 0.05)
        t += 0.15
        sim.at(t, check, "check")  # 150 ms after the last change: debounce, resends and acks are done by then
        t += rng.uniform(0.0, 0.05)
    sim.run(host, until=t + 0.5)
    assert len(checks) == 60 and mismatches == [], mismatches[:3]
    ad = sim.motion_port.session.adapter
    assert sum(g.ack for g in ad.buttons) > 0 and sim.link_stats()["motion->host"]["dropped"] > 0
