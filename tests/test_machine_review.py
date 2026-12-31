"""Independent review of the machine backend: bugs found by probing, each pinned by a small test.

Everything here is simulated, like the rest of tests/test_machine_*. A test marked ``xfail(strict=True)`` records a
real bug or gap that is not fixed yet: it fails today, and it will turn the suite red (XPASS) once someone fixes the
bug, so the marker can then be removed. The others pin bugs that were fixed during the review.
"""

import pytest

from xeroform.machine.__main__ import main as machine_cli
from xeroform.machine.bundle import write_bundle
from xeroform.machine.commands import LayerState, SegKind
from xeroform.machine.galvo import CENTER_CODE
from xeroform.machine.klipper_mcu import SHUTDOWN_REASONS, KlipperError, layout_from_profile
from xeroform.machine.safety import FaultKind
from xeroform.machine.scanmcu import FAULT_DWELL, REFUSE_CONFIG, ScanController
from xeroform.machine.service import BoardMap, MotionShutdown, PrintService, ServiceConfig
from xeroform.machine.sim import Operator, Simulator, demo_job

JUMP, MARK = int(SegKind.JUMP), int(SegKind.MARK)


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    job, machine = demo_job(seed=4)
    return write_bundle(job, machine, tmp_path_factory.mktemp("review") / "plain.tenthjob"), machine


def _start(path, machine, seed=7):
    sim = Simulator(machine, seed=seed, operator=Operator(resume_after_s=2.0))
    svc = PrintService(machine, sim.motion_port, sim.scan_port, ServiceConfig(allow_laser=True, preheat_rate=0))
    assert svc.load(path), svc.events
    sim.temp_targets = dict(svc.bundle.process["temps"])
    svc.start()
    return sim, svc


# ---------------------------------------------------------------------------------------------------------------------
# service.py: a fault that latches before the scan used to hang the job forever at ARM (fixed in _gate/_scan_layer)


def test_door_opened_during_the_spread_wait_does_not_hang_the_job(plain):
    """The door opens while a scanned layer waits out spread_wait (SETTLE). The pause came at the ARM gate, dropped
    bed-ready, and the resume went straight back to ARM, whose SCAN gate then waited for bed-ready forever."""
    path, machine = plain
    sim, svc = _start(path, machine)
    sim.run(svc, stop=lambda: svc.finished or (svc.state == "SETTLE" and svc.current_scan == 2), until=600.0)
    sim.fault(FaultKind.DOOR_OPEN, sim.t + 0.3, 0.5)
    sim.run(svc, stop=lambda: svc.finished, until=sim.t + 400.0)
    assert svc.state == "DONE", (svc.state, svc._waiting_for)
    assert sim.violations == []


def test_laser_link_lost_between_scans_does_not_hang_the_job(plain):
    """The laser board's USB drops for a second during a recoat. SCAN_LINK_LOST latches (it blocks only the laser
    steps), so the pause came at the next ARM gate, with the same endless wait for bed-ready afterwards."""
    path, machine = plain
    sim, svc = _start(path, machine)
    sim.run(svc, stop=lambda: svc.finished or (svc.state == "RECOAT" and svc.layer == 2), until=600.0)
    sim.fault("scan_tx_lost", sim.t + 0.5, 1.0)
    sim.run(svc, stop=lambda: svc.finished, until=sim.t + 400.0)
    assert svc.state == "DONE", (svc.state, svc._waiting_for)
    assert sim.violations == []


# ---------------------------------------------------------------------------------------------------------------------
# service.py + protocol.py: a second job on boards that stayed powered


@pytest.mark.xfail(
    strict=True,
    reason="_connect() resets the host's Link to sequence 0, but nothing resets the board's link, so the second "
    "job's blocks are out of sequence and the boards never answer (protocol.Link.reset says both ends must reset "
    "together; there is no resync message or Klipper-style seq learning)",
)
def test_a_second_job_runs_on_the_same_powered_boards(tmp_path):
    job, machine = demo_job(seed=4, base=2, scanned=2, cover=1)
    path = write_bundle(job, machine, tmp_path / "short.tenthjob")
    sim = Simulator(machine, seed=7, operator=Operator(resume_after_s=2.0))
    svc = PrintService(machine, sim.motion_port, sim.scan_port, ServiceConfig(allow_laser=True, preheat_rate=0))
    for _ in range(2):
        assert svc.load(path)
        sim.temp_targets = dict(svc.bundle.process["temps"])
        svc.start()
        sim.run(svc, stop=lambda: svc.finished, until=sim.t + 900.0)
        assert svc.state == "DONE", svc.outcome_reason


# ---------------------------------------------------------------------------------------------------------------------
# __main__.py (fixed)


def test_cli_fault_that_needs_a_target_is_a_usage_error_not_a_traceback():
    with pytest.raises(SystemExit) as e:
        machine_cli(["demo", "--fault", "relay_welded@40"])
    assert e.value.code == 2


def test_cli_fails_when_the_sim_saw_light_with_a_precondition_false(capsys):
    """A forced-on scan firmware gives light during scans that the service can't see; the job still ends DONE,
    but the run must not report success."""
    code = machine_cli(["demo", "--laser-on-sim", "--fault", "scan_firmware_stuck_on@60"])
    out = capsys.readouterr().out
    assert "Result: DONE" in out and "light with a precondition false: 0" not in out
    assert code == 1


# ---------------------------------------------------------------------------------------------------------------------
# klipper_mcu.py vs service.py: the stock-Klipper path is not wired to what the service sends


@pytest.mark.xfail(
    strict=True,
    reason="klipper_mcu.layout_from_profile numbers oids its own way (endstops 0-3, pwm 0-4, digital 0-5) and has "
    "no lines for the 13 safety inputs; service.BoardMap uses endstops 10-13, inputs 14-26, pwm 30+, outputs 50/51",
)
def test_every_oid_the_service_uses_exists_in_the_klipper_layout():
    _, machine = demo_job()
    bm = BoardMap.for_profile(machine)
    lay = layout_from_profile(machine)
    assert set(bm.all_inputs) <= {e.tenth_oid for e in lay.endstops}
    assert {p for _, p, _ in bm.heaters} <= {p.tenth_oid for p in lay.pwm}
    assert {bm.bed_ready_out, bm.permit_out} <= {d.tenth_oid for d in lay.digital}


def _adapter():
    from test_machine_klipper_mcu import _ready_adapter  # the hand-written fixture dictionary

    return _ready_adapter()


@pytest.mark.xfail(
    strict=True,
    reason="the service reads every input with endstop_home sample_count=0 and waits for endstop_state; the adapter "
    "sends trsync_trigger + endstop_home(sample_count 0), to which stock Klipper sends no endstop_state",
)
def test_an_input_query_through_the_klipper_adapter_asks_the_board_for_the_pin():
    out = _adapter().translate(
        "endstop_home", {"oid": 0, "stepper_oid": 0, "clock": 0, "sample_ticks": 1, "sample_count": 0, "pin_value": 1}
    )
    assert "endstop_query_state" in [name for name, _ in out]


@pytest.mark.xfail(
    strict=True,
    reason="the safety case leans on the motor board holding bed-ready low while steps are queued (sim's "
    "SimMotionMCU.bed_ready_pin); stock Klipper has no such rule and the adapter passes bed-ready on regardless",
)
def test_the_klipper_path_keeps_bed_ready_low_while_a_bed_has_steps_queued():
    ad = _adapter()
    bed_ready = next(d.tenth_oid for d in ad.layout.digital if d.name == "bed_ready")
    ad.translate("reset_step_clock", {"oid": 0, "clock": 1000})
    ad.translate("queue_step", {"oid": 0, "interval": 9000, "count": 1000, "add": 0})  # steps until ~9e6
    with pytest.raises(KlipperError):
        ad.translate("set_digital_out", {"oid": bed_ready, "clock": 2000, "value": 1})


@pytest.mark.xfail(
    strict=True,
    reason="klipper_mcu.SHUTDOWN_REASONS and service.MotionShutdown number shutdowns differently (Klipper's "
    "'Command request' is 1, which the service reads as HEARTBEAT_LOST; 4, 5 and 6 disagree too), so the operator "
    "is told the wrong cause. Every shutdown still aborts the job",
)
def test_klipper_shutdown_codes_mean_the_same_to_the_service():
    assert MotionShutdown(SHUTDOWN_REASONS["Command request"]) is MotionShutdown.EMERGENCY_STOP
    assert MotionShutdown(SHUTDOWN_REASONS["Can't reset time when stepper active"]) is MotionShutdown.RESET_WHILE_MOVING
    assert MotionShutdown(SHUTDOWN_REASONS["Timer too close"]) is MotionShutdown.TIMER_TOO_CLOSE


# ---------------------------------------------------------------------------------------------------------------------
# scanmcu.py (and scan_core.c, which matches it tick for tick): guards that trust the host too much


def _armed_board(dwell=50, watchdog=25_000):
    b = ScanController()
    b.set_inputs(True, True)
    b.handle("heartbeat", {"clock": 0})
    b.handle("scan_config", {"max_power": 1000, "watchdog_ticks": watchdog, "dwell_limit_ticks": dwell})
    return b


def _load(b, segs, layer=1):
    import struct
    import zlib

    crc = 0
    for s in segs:
        crc = zlib.crc32(struct.pack("<BHHIH", *s), crc)
    b.handle("layer_begin", {"layer": layer, "segments": len(segs), "crc": crc & 0xFFFFFFFF})
    for k, x, y, t, p in segs:
        b.handle("seg", {"kind": k, "x": x, "y": y, "ticks": t, "power": p})
    b.handle("layer_commit", {"layer": layer})
    assert b.state == int(LayerState.LOADED)
    b.handle("arm", {"layer": layer})
    b.handle("layer_start", {"layer": layer, "clock": b.clock})


@pytest.mark.xfail(
    strict=True,
    reason="the dwell guard only counts ticks with an unchanged code, so marks that dither by one code (1.8 um) "
    "keep full power on one spot for as long as the host likes",
)
def test_the_dwell_guard_catches_full_power_dithering_on_one_spot():
    b = _armed_board(dwell=50)
    c = CENTER_CODE
    segs = [(JUMP, c, c, 10, 0)] + [(MARK, c + (i % 2), c, 1, 1000) for i in range(1, 401)]
    _load(b, segs)
    _, _, laser = b.run(450)
    assert (laser > 0).sum() > 50  # the light really was on
    assert any(name == "fault" and p["code"] == FAULT_DWELL for _, name, p in b.outbox)


@pytest.mark.xfail(
    strict=True,
    reason="scan_config takes any watchdog_ticks / dwell_limit_ticks up to 2**32-1 (11.9 h), so one host bug can "
    "switch off both board-side guards; the firmware has no ceiling of its own",
)
def test_the_board_refuses_a_watchdog_too_long_to_protect_anything():
    b = ScanController()
    b.handle("scan_config", {"max_power": 1000, "watchdog_ticks": 2**32 - 1, "dwell_limit_ticks": 2**32 - 1})
    assert any(name == "fault" and p["code"] == REFUSE_CONFIG for _, name, p in b.outbox)
