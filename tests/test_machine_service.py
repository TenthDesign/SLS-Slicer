"""service.PrintService against the simulated printer: refusals before anything moves, the operator's buttons,
laser-off jobs, gating by the Supervisor, clock sync, and the transport interface.

Simulated only: the boards are sim.SimMotionMCU and sim.SimScanMCU behind simulated USB links.
"""

import copy
import random

import numpy as np
import pytest

from xeroform.job.profile import builtin_profile
from xeroform.machine.bundle import write_bundle
from xeroform.machine.commands import MOTION, MOTION_HZ, SCAN_TICK_HZ
from xeroform.machine.galvo import expand_segments, Segment
from xeroform.machine.protocol import Deframer
from xeroform.machine.safety import Fault, FaultKind
from xeroform.machine.scanmcu import REFUSE_TOO_BIG, ScanController
from xeroform.machine.service import ClockSync, PrintService, ServiceConfig
from xeroform.machine.sim import Operator, Simulator, WorldConfig, demo_job

SMALL = dict(base=1, scanned=2, cover=1)
LASER = ServiceConfig(allow_laser=True, preheat_rate=0)


def write(tmp, name, **kw):
    job, machine = demo_job(**{**SMALL, **kw})
    return write_bundle(job, machine, tmp / name), machine


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    return write(tmp_path_factory.mktemp("small"), "small.tenthjob", seed=11)


def new(machine, cfg=LASER, world=None, op=None, seed=1):
    sim = Simulator(machine, seed=seed, world=world, operator=op or Operator(resume_after_s=1.0))
    return sim, PrintService(machine, sim.motion_port, sim.scan_port, cfg)


def go(sim, svc, path, until=2000.0):
    assert svc.load(path), [e.message for e in svc.events]
    svc.start()
    sim.run(svc, stop=lambda: svc.finished, until=until)
    return svc


def nothing_sent(sim):
    return sim.motion_port.written == 0 and sim.scan_port.written == 0 and sim.motion.messages == 0


# ---------------------------------------------------------------------------------------------------------------------
# refused before anything moves


def test_a_damaged_job_file_is_refused_before_anything_moves(small, tmp_path):
    path, machine = small
    data = bytearray(open(path, "rb").read())
    data[len(data) // 2] ^= 0x01  # one bit, inside a laser layer's compressed bytes
    bad = tmp_path / "bad.tenthjob"
    bad.write_bytes(bytes(data))
    sim, svc = new(machine)
    assert not svc.load(bad)
    assert svc.state == "IDLE" and svc.bundle is None
    assert any(e.level == "fault" and e.message.startswith("Job refused") for e in svc.events)
    svc.start()  # nothing loaded: does nothing
    sim.run(svc, until=5.0)
    assert nothing_sent(sim)
    assert all(s.count == 0 and s.steps_done == 0 for s in sim.motion.steppers.values())


def test_a_job_whose_upload_checksum_does_not_match_is_refused(small):
    path, machine = small
    sim, svc = new(machine)
    assert not svc.load(path, expected_sha256="0" * 64)
    assert "damaged on the way" in svc.events[-1].message


def test_a_job_sliced_for_another_printer_is_refused(tmp_path):
    other = builtin_profile()
    other.laser.flip_x = True  # sliced for mirrors wired the other way round
    path, _ = write(tmp_path, "other.tenthjob", seed=12, machine=other)
    sim, svc = new(builtin_profile())
    assert not svc.load(path)
    assert "flip_x" in svc.events[-1].message
    sim.run(svc, until=2.0)
    assert nothing_sent(sim)


def test_a_job_with_layers_this_printer_cannot_step_is_refused(small):
    path, _ = small
    printer = builtin_profile()
    printer.build.lead = printer.feed.lead = 8.0  # 0.04 mm full steps: 0.1 mm layers are 2.5 steps
    sim, svc = new(printer)
    assert not svc.load(path)
    assert "whole number of motor steps" in svc.events[-1].message and nothing_sent(sim)


def test_a_board_built_from_another_message_list_is_refused_before_anything_moves(small):
    path, machine = small
    sim, svc = new(machine, world=WorldConfig(motion_firmware_sha256="0" * 64))
    go(sim, svc, path, until=10.0)
    assert svc.state == "FAULT" and "different message list" in svc.outcome_reason
    assert nothing_sent(sim)


def test_a_board_that_never_answers_ends_the_job_with_nothing_moved(small):
    path, machine = small
    sim, svc = new(machine)
    sim.s_up.down = True  # the laser board's replies never arrive
    go(sim, svc, path, until=10.0)
    assert svc.state == "FAULT" and "laser board did not answer" in svc.outcome_reason
    assert all(s.steps_done == 0 for s in sim.motion.steppers.values())
    assert not sim.motion.permit_pin()


def test_load_is_refused_while_a_job_runs(small):
    path, machine = small
    sim, svc = new(machine)
    assert svc.load(path)
    svc.start()
    sim.run(svc, stop=lambda: svc.state == "HOMING", until=30.0)
    assert not svc.load(path) and "while HOMING" in svc.events[-1].message
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    assert svc.state == "DONE"


# ---------------------------------------------------------------------------------------------------------------------
# the laser


def test_a_laser_off_job_never_emits_even_with_the_laser_allowed(tmp_path):
    path, machine = write(tmp_path, "off.tenthjob", seed=13, laser_on=False)
    sim, svc = new(machine)
    go(sim, svc, path)
    assert svc.state == "DONE" and not svc.laser_enabled
    assert sim.scan.lit == [] and sim.light_s == 0
    assert sim.scan.ctrl.max_power == 0
    assert all(s[4] == 0 for ld in sim.scan.loads for s in ld.segments)
    assert sim.scan.running_ticks > 0  # the mirrors still traced every layer (a dry run)
    assert not [e for e in svc.events if e.state == "ARM"]


def test_the_laser_stays_off_unless_the_service_is_allowed_to_arm_it(small):
    path, machine = small
    sim, svc = new(machine, cfg=ServiceConfig(preheat_rate=0))
    go(sim, svc, path)
    assert svc.state == "DONE" and not svc.laser_enabled
    assert sim.scan.lit == [] and sim.scan.ctrl.max_power == 0
    assert all(s[4] == 0 for ld in sim.scan.loads for s in ld.segments)
    assert len(sim.scan.loads) == 2 and sim.scan.running_ticks > 0


def test_without_the_reset_button_the_service_waits_and_never_arms(small):
    path, machine = small
    sim, svc = new(machine, op=Operator(auto_reset=False))
    assert svc.load(path)
    svc.start()
    sim.run(svc, until=150.0)
    assert svc.state == "SETTLE" and not svc._armed
    assert any("press the reset button" in e.message for e in svc.events)
    assert sim.scan.lit == []
    # now the person presses it (and lets go after 0.2 s): the job carries on
    sim.at(sim.t + 0.1, sim.chain.press_reset)
    sim.at(sim.t + 0.3, sim.chain.release_reset)
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    assert svc.state == "DONE" and sim.light_s > 0 and sim.violations == []


# ---------------------------------------------------------------------------------------------------------------------
# gating and the operator's buttons


def test_homing_waits_while_the_lower_door_is_open(small):
    path, machine = small
    sim, svc = new(machine)
    sim.lower_door_closed = False
    sim._world_changed = True
    assert svc.load(path)
    svc.start()
    sim.run(svc, until=20.0)
    assert svc.state == "CONNECT" and any("lower door is open" in e.message for e in svc.events)
    assert all(s.steps_done == 0 for s in sim.motion.steppers.values())
    sim.at(sim.t + 0.1, lambda: setattr(sim, "lower_door_closed", True))
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    assert svc.state == "DONE"


def test_operator_pause_and_resume_between_steps(small):
    path, machine = small
    sim, svc = new(machine, op=Operator(resume_after_s=3.0))
    assert svc.load(path)
    svc.start()
    sim.run(svc, stop=lambda: svc.state == "RECOAT" and svc.layer == 2, until=500.0)
    svc.pause()
    sim.run(svc, stop=lambda: svc.state == "PAUSED", until=500.0)
    assert svc.events[-1].message.startswith("Paused (PARK_CHECK): paused by the operator")
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    assert svc.state == "DONE" and sim.operator.resumes == 1 and sim.violations == []


def test_operator_pause_mid_scan_stops_at_a_tick_and_never_marks_twice(tmp_path):
    path, machine = write(tmp_path, "slow.tenthjob", seed=14, runs=8, speed_mm_s=(300.0, 500.0))
    sim, svc = new(machine, op=Operator(resume_after_s=2.0))
    assert svc.load(path)
    svc.start()
    sim.run(svc, stop=lambda: svc.state == "SCAN" and svc.current_scan == 1 and sim.scan.ctrl.state == 3, until=500)
    sim.run(svc, until=sim.t + 0.2)
    svc.pause()
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    assert svc.state == "DONE" and sim.violations == []
    ld = sim.scan.loads[0]
    segs = [Segment(*s) for s in ld.segments]
    x, y, p = expand_segments(segs)
    lit = np.array(sim.scan.lit)
    mine = lit[lit[:, 1] == ld.load_id]
    offs = np.r_[0, np.cumsum([s.ticks for s in segs])]
    idx = offs[mine[:, 2]] + mine[:, 3] - 1
    assert np.all(np.diff(idx) > 0) and np.array_equal(mine[:, 6], p[idx]) and np.array_equal(mine[:, 4], x[idx])
    on = np.flatnonzero(p > 0)
    missing = np.flatnonzero(~np.isin(on, idx))
    assert missing.size > 0 and np.all(np.diff(missing) == 1)  # one run cut short, nothing else lost
    assert len(sim.scan.loads) == 2  # the board paused and resumed the same load


def test_cancel_ends_the_job_with_the_laser_and_permit_off(small):
    path, machine = small
    sim, svc = new(machine)
    assert svc.load(path)
    svc.start()
    sim.run(svc, stop=lambda: svc.state == "RECOAT" and svc.layer == 2, until=500.0)
    svc.cancel()
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    sim.run(svc, until=sim.t + 1.0)
    assert svc.state == "CANCELLED" and svc.outcome == "CANCELLED"
    assert not sim.motion.permit_pin() and not sim.chain.signals.supply_on and not svc._armed


def test_events_are_a_structured_log_and_progress_says_tenth_slicer(small):
    path, machine = small
    sim, svc = new(machine)
    go(sim, svc, path)
    ts = [e.t for e in svc.events]
    assert ts == sorted(ts)
    assert {e.level for e in svc.events} <= {"info", "warning", "fault"}
    assert all(isinstance(e.state, str) and isinstance(e.layer, int) and e.message for e in svc.events)
    states = [e.state for e in svc.events]
    for s in ("LOADED", "CONNECT", "HOMING", "BUILD_DOWN", "FEED_UP", "RECOAT", "PARK_CHECK", "SETTLE", "ARM",
              "SCAN", "COOLDOWN", "DONE"):  # fmt: skip
        assert s in states, s
    p = svc.progress()
    assert p.text() == "Tenth Slicer print: layer 4 of 4 (scan 2 of 2), DONE, 100 %, about 0:00:00 left"


# ---------------------------------------------------------------------------------------------------------------------
# clocks and the transport


def test_clock_sync_follows_drift_offset_and_u32_wraps():
    hz, ppm, offset = MOTION_HZ, 47.0, (1 << 32) - 3 * MOTION_HZ  # the board's u32 clock wraps 3 s in
    rng = random.Random(3)
    sync = ClockSync(hz)
    t = 0.0
    for _ in range(60):
        sync.sent(t)
        mid = t + 0.0004 + rng.uniform(0, 0.0002)
        board = offset + round(mid * hz * (1 + ppm * 1e-6))
        t_back = mid + 0.0004 + rng.uniform(0, 0.0002)
        sync.reply(board & 0xFFFFFFFF, t_back)
        t = t_back + 1.0
    true = offset + round(t * hz * (1 + ppm * 1e-6))
    est = sync.clock(t)
    assert abs((est - true) % (1 << 32) - (0 if (est - true) % (1 << 32) < 1 << 31 else 1 << 32)) < 0.0002 * hz
    assert abs(sync.freq / hz - 1 - ppm * 1e-6) < 5e-6
    # a reported u32 clock is widened onto the same 64-bit line, across the wrap
    c64 = sync.clock(t + 0.5)
    assert sync.widen(c64 & 0xFFFFFFFF, t + 0.5) == c64
    assert sync.time(sync.clock(t)) == pytest.approx(t, abs=1e-6)


class RecordingPort:
    """Bytes only: no firmware_sha256, nothing else. What a real serial port would give the service."""

    def __init__(self, port):
        self.port, self.sent = port, bytearray()

    def write(self, data):
        self.sent += data
        self.port.write(data)

    def read(self):
        return self.port.read()


def test_the_service_needs_nothing_from_a_transport_but_write_and_read(small):
    path, machine = small
    sim = Simulator(machine, seed=2)
    motion, scan = RecordingPort(sim.motion_port), RecordingPort(sim.scan_port)
    svc = PrintService(machine, motion, scan, LASER)
    go(sim, svc, path)
    assert svc.state == "DONE" and sim.light_s > 0
    names = set()
    for _, payload in Deframer().feed(bytes(motion.sent)):
        if payload[:1] != b"\x00":  # link control blocks (the SYNC of Link.restart) carry no messages
            names |= {n for n, _ in MOTION.decode(payload)}
    assert {"queue_step", "endstop_home", "config_pwm", "config_analog_in", "heartbeat"} <= names
    assert scan.sent and SCAN_TICK_HZ == 100_000


def test_two_profiles_can_print_through_one_service_object_in_turn(small, tmp_path):
    path, machine = small
    sim, svc = new(machine)
    go(sim, svc, path)
    assert svc.state == "DONE"
    m2 = copy.deepcopy(machine)
    path2, _ = write(tmp_path, "second.tenthjob", seed=15, machine=m2)
    assert svc.load(path2) and svc.state == "LOADED" and not svc.finished


def test_a_layer_the_board_keeps_refusing_is_retried_then_ends_the_job(small):
    path, machine = small
    sim, svc = new(machine)
    small_board = ScanController(max_segments=4)  # a board built with far too little room for these layers
    small_board.clock = sim.scan.ctrl.clock
    sim.scan.ctrl = small_board
    go(sim, svc, path)
    assert svc.state == "FAULT" and "keeps refusing layer 1" in svc.outcome_reason
    assert [code for _, code in svc.refusals] == [REFUSE_TOO_BIG] * (svc.cfg.max_reloads + 1)
    sim.run(svc, until=sim.t + 1.0)  # permit off is scheduled output_lead_s ahead
    assert sim.scan.lit == [] and not sim.motion.permit_pin()


def test_a_welded_laser_relay_found_when_the_chain_drops_needs_service_and_ends_the_job(small):
    path, machine = small
    sim, svc = new(machine)
    assert svc.load(path)
    svc.start()
    sim.run(svc, stop=lambda: svc.state == "RECOAT" and svc.layer == 2, until=500.0)
    sim.inject(FaultKind.RELAY_WELDED, 0, True)  # K1's contacts weld while closed: nothing shows yet
    sim.run(svc, until=sim.t + 1.0)
    assert svc.state == "RECOAT" and svc.fault_log == []
    sim.fault(FaultKind.DOOR_OPEN, sim.t + 0.5, 0.5)  # the chain drops: K1 stays closed
    sim.run(svc, stop=lambda: svc.finished, until=2000.0)
    faults = [r.fault for r in svc.fault_log]
    assert svc.state == "FAULT" and Fault.RELAY_WELDED in faults and Fault.RELAY_WELDED.recovery.value == "service"
    assert not sim.chain.signals.supply_on  # the second relay opened the laser supply
    assert sim.violations == []
