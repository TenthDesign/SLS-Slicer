"""End to end: whole Tenth job files run by service.PrintService against the simulated printer (sim.Simulator).

Everything here is simulated. These tests prove that the parts agree with each other: the job file, the planners,
the protocol over lossy links, the two board models, the safety chain model and the service's procedure. They can't
prove anything about real motors, heaters, mirrors, a laser or wiring.

The heated job (base 5, scanned 6, cover 3, heat on, laser armed in the sim, 2 % of USB blocks dropped and 1 %
damaged both ways) is the slowest test in this file: it simulates about 15 minutes of printing and cooling.
"""

import numpy as np
import pytest

from xeroform.machine import thermal as th
from xeroform.machine.bundle import Bundle, write_bundle
from xeroform.machine.commands import SCAN_TICK_HZ
from xeroform.machine.galvo import JUMP, Delays, GalvoCalibration, Segment, expand_segments, plan_layer
from xeroform.machine.safety import Fault, FaultKind
from xeroform.machine.service import MotionShutdown, PrintService, ServiceConfig
from xeroform.machine.sim import LinkConfig, Operator, Simulator, WorldConfig, demo_job

LOSSY = LinkConfig(drop=0.02, corrupt=0.01)


def write(tmp, name, **kw):
    job, machine = demo_job(**kw)
    return write_bundle(job, machine, tmp / name), machine


def start(path, machine, *, seed=1, cfg=None, op=None, lossy=True):
    world = WorldConfig(motion_link=LOSSY, scan_link=LOSSY) if lossy else WorldConfig()
    sim = Simulator(machine, seed=seed, world=world, operator=op or Operator(resume_after_s=2.0))
    svc = PrintService(machine, sim.motion_port, sim.scan_port, cfg or ServiceConfig(allow_laser=True, preheat_rate=0))
    assert svc.load(path), svc.events
    sim.temp_targets = dict(svc.bundle.process["temps"])
    svc.start()
    return sim, svc


def run_until(sim, svc, pred, limit=6000.0):
    sim.run(svc, stop=lambda: svc.finished or pred(), until=limit)


def finish(sim, svc, limit=6000.0):
    sim.run(svc, stop=lambda: svc.finished, until=limit)


def planned(path, machine, n):
    """Layer n planned again here, independently of the service, with the printer's default calibration."""
    with Bundle.open(path) as b:
        layer = b.read_layer(n)
    cal = GalvoCalibration(field_mm=machine.laser.field)
    return plan_layer(layer, cal, Delays.from_laser(machine.laser), SCAN_TICK_HZ, machine.laser.max_power,
                      laser_on=True, dwell_limit_ticks=50)  # fmt: skip


def lit_by_plan(sim, svc, path, machine, layer):
    """Every lit tick of one layer, over every load of it, as (plan tick index, x, y, laser, light, board tick)."""
    full = planned(path, machine, layer)
    offs = np.r_[0, np.cumsum([s.ticks for s in full])]
    assert len(sim.scan.loads) == len(svc.loads)
    lit = np.array(sim.scan.lit, dtype=np.int64).reshape(-1, 8)
    rows = []
    for ld, (lay, prefix, first) in zip(sim.scan.loads, svc.loads):
        assert ld.layer == lay
        if lay != layer:
            continue
        got = [Segment(*s) for s in ld.segments]
        want = list(full[first:])
        assert got[prefix + 1 :] == want[1:], "the board got other segments than the plan"
        assert got[prefix].kind == JUMP and (got[prefix].x, got[prefix].y) == (want[0].x, want[0].y)
        mine = lit[lit[:, 1] == ld.load_id]
        assert (mine[:, 2] >= prefix).all(), "light during the park move of a resumed layer"
        idx = offs[first + mine[:, 2] - prefix] + mine[:, 3] - 1
        rows.append(np.c_[idx, mine[:, 4:8], mine[:, 0]])
    return full, (np.concatenate(rows) if rows else np.empty((0, 6), np.int64))


def check_layer(full, rows, interruptions=0):
    """Lit ticks are planned laser-on ticks with the planned position and power, each at most once, in order."""
    x, y, p = expand_segments(full)
    on = np.flatnonzero(p > 0)
    idx = rows[:, 0]
    assert np.all(np.diff(rows[:, 5]) > 0), "board ticks out of order"
    assert np.all(np.diff(idx) > 0), "a planned tick was lit twice, or out of order"
    assert np.array_equal(rows[:, 1], x[idx]) and np.array_equal(rows[:, 2], y[idx])
    assert np.array_equal(rows[:, 3], p[idx]) and (p[idx] > 0).all()
    assert np.array_equal(rows[:, 4], rows[:, 3]), "the light at the powder differs from the firmware output"
    missing = np.flatnonzero(~np.isin(on, idx))
    blocks = 0 if missing.size == 0 else 1 + int(np.count_nonzero(np.diff(missing) > 1))
    assert blocks <= interruptions, f"{blocks} gaps for {interruptions} interruptions"
    return on, missing


# ---------------------------------------------------------------------------------------------------------------------
# the heated job, laser armed in the sim, over lossy links


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("full")
    path, machine = write(tmp, "full.tenthjob", seed=2, piston_c=60.0, walls_c=55.0, cool_rate=2.0, open_temp=50.0)
    sim, svc = start(path, machine, seed=2)
    progress = []
    svc.on_event = lambda ev: progress.append(svc.progress()) if ev.state == "BUILD_DOWN" else None
    finish(sim, svc)
    return sim, svc, machine, path, progress


def test_full_job_runs_to_done_with_the_laser_armed_in_sim(full):
    sim, svc, machine, path, _ = full
    assert svc.state == "DONE" and svc.outcome == "DONE", svc.outcome_reason
    assert svc.laser_enabled and sim.light_s > 0
    assert svc.fault_log == [] and sim.motion.shutdown_reason is None
    assert not [e for e in svc.events if e.level == "fault"]
    assert [r.number for r in svc.layers] == list(range(1, 15))
    assert all(r.t_end is not None for r in svc.layers)


def test_final_true_bed_positions_equal_the_job_totals_in_microsteps(full):
    sim, svc, machine, path, _ = full
    last = svc.targets[-1]
    for st, want in ((sim.build, last.build_steps), (sim.feed, last.feed_steps)):
        assert st.count - st.home_count == want  # the board's own count
        assert st.phys - st.home_phys == want  # where the bed really is
        assert st.lost_steps == 0
        assert -2 <= st.home_phys <= 0  # homing stopped within two microsteps past the switch
    for st in sim.recoater:
        assert st.count == st.home_count and st.phys == st.home_phys and st.lost_steps == 0


def test_every_scanned_layer_scanned_exactly_once_in_order_matching_the_plan(full):
    sim, svc, machine, path, _ = full
    assert [ld.layer for ld in sim.scan.loads] == [1, 2, 3, 4, 5, 6]
    assert all(ld.accepted for ld in sim.scan.loads)
    last_tick = -1
    for n in range(1, 7):
        full_plan, rows = lit_by_plan(sim, svc, path, machine, n)
        on, missing = check_layer(full_plan, rows)
        assert missing.size == 0 and len(rows) == len(on)  # every laser-on tick of the plan, exactly once
        assert rows[0, 5] > last_tick  # layers in order
        last_tick = rows[-1, 5]
    scans = [r for r in svc.layers if r.scan]
    assert [r.scan for r in scans] == [1, 2, 3, 4, 5, 6] and all(r.attempts == 1 for r in scans)


def test_light_only_inside_scan_windows_and_never_with_a_precondition_false(full):
    sim, svc, machine, path, _ = full
    assert sim.violations == []
    lit = np.array(sim.scan.lit)
    times = np.array([sim.scan.clock.time(int(t)) for t in lit[:, 0]])
    windows = [(r.t_scan_start, r.t_scan_end) for r in svc.layers if r.scan]
    inside = np.zeros(len(times), bool)
    for a, b in windows:
        inside |= (times >= a) & (times <= b)
    assert inside.all()
    # the bed was at temperature through every scan (true plant temperatures, sampled every 0.3 s)
    targets = {"piston": 60.0, "walls": 55.0}
    for a, b in windows:
        for t, temps, _ in sim.thermal_log:
            if a - 0.3 <= t <= b + 0.3:
                for name, temp in temps.items():
                    want = targets.get(sim.heater_group[name], 0.0)
                    if want:
                        assert abs(temp - want) < 2.5, (name, temp)


def test_powder_is_never_short(full):
    sim, *_ = full
    assert len(sim.powder.spreads) == 14
    assert sim.powder.shorts == []
    assert sim.powder.overflow > 0  # the 20 % extra feed went over the build bin


def test_cooldown_never_faster_than_cool_rate(full):
    sim, svc, *_ = full
    t0 = next(e.t for e in svc.events if e.state == "COOLDOWN")
    t1 = next(e.t for e in svc.events if e.state == "DONE")
    rate = 2.0 / 60.0  # C per second
    log = [(t, temps) for t, temps, _ in sim.thermal_log if t0 <= t <= t1]
    assert t1 - t0 >= 280
    ts = np.array([t for t, _ in log])
    for name in log[0][1]:
        if sim.heater_group[name] == "lamps":
            continue
        temp = np.array([v[name] for _, v in log])
        # T(t1) - T(t2) <= rate * (t2 - t1) + 1 C for every t1 < t2 (1 C: PID tracking and the plant's lag)
        u = temp + rate * ts
        later_min = np.minimum.accumulate(u[::-1])[::-1]
        assert np.max(u[:-1] - later_min[1:]) <= 1.0, name
        assert temp[-1] < 51.0  # it did cool to open_temp


def test_links_really_were_lossy_and_every_block_was_recovered(full):
    sim, svc, *_ = full
    stats = sim.link_stats()
    assert all(v["dropped"] > 20 and v["corrupted"] > 10 for v in stats.values())
    assert sim.motion.protocol_errors == 0 and sim.scan.protocol_errors == 0
    assert svc.refusals == []


def test_progress_counts_layers_and_the_eta_falls(full):
    sim, svc, machine, path, progress = full
    layers = [p for p in progress if p.layer >= 1]
    assert [p.layer for p in layers] == list(range(1, 15))
    etas = [p.eta_s for p in layers]
    assert all(e > 0 for e in etas)
    assert etas[0] - etas[-1] > 13 * 10.0  # thirteen layers of at least 10 s each came off the estimate
    assert etas[-1] >= 300.0  # the cooldown (60 to 50 C at 2 C a minute) is still ahead
    end = svc.progress()
    assert end.percent == 100.0 and end.scanned == 6 and end.eta_s == 0.0
    assert end.text().startswith("Tenth Slicer print: layer 14 of 14")


# ---------------------------------------------------------------------------------------------------------------------
# faults mid-print


@pytest.fixture(scope="module")
def jobs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("jobs")
    slow = dict(runs=8, speed_mm_s=(300.0, 500.0))  # longer scans, so a fault can land mid-mark
    return {
        "slow": write(tmp, "slow.tenthjob", seed=3, **slow),
        "plain": write(tmp, "plain.tenthjob", seed=4),
        "hot": write(tmp, "hot.tenthjob", seed=7, piston_c=60.0, walls_c=55.0, cool_rate=2.0),
    }


def mid_mark(sim, svc, path, machine, layer, fraction=0.5):
    """Run until the board has the start of ``layer`` scheduled; return the board tick of a laser-on tick
    (with the tick before it also on) about ``fraction`` of the way through the layer."""
    run_until(sim, svc, lambda: svc.state == "SCAN" and svc.current_scan == layer and sim.scan.ctrl.start_pending)
    assert sim.scan.ctrl.start_pending
    start = sim.scan.tick + ((sim.scan.ctrl.start_clock - sim.scan.ctrl.clock) & 0xFFFFFFFF)
    _, _, p = expand_segments(planned(path, machine, layer))
    on = np.flatnonzero(p > 0)
    k = int(len(on) * fraction)
    while on[k - 1] != on[k] - 1:
        k += 1
    return start + int(on[k])


def test_door_opened_mid_scan_light_off_same_tick_pause_reset_resume_no_double_marking(jobs):
    path, machine = jobs["slow"]
    sim, svc = start(path, machine, seed=3)
    tick = mid_mark(sim, svc, path, machine, layer=4)
    t_door = sim.scan.clock.time(tick) - 0.5 / SCAN_TICK_HZ  # the door opens during the tick before ``tick``
    sim.fault(FaultKind.DOOR_OPEN, t_door, 1.0)
    finish(sim, svc)
    assert svc.state == "DONE", svc.outcome_reason
    assert [r.fault for r in svc.fault_log] == [Fault.LASER_DOOR_OPEN]
    full_plan, rows = lit_by_plan(sim, svc, path, machine, 4)
    before, after = rows[rows[:, 5] < tick], rows[rows[:, 5] >= tick]
    assert before[-1, 5] == tick - 1  # lit right up to the door...
    resumed = next(e.t for e in svc.events if e.message == "Resumed." and e.t > t_door)
    assert after[0, 5] > sim.scan.clock.ticks(resumed)  # ...dark from the door's own tick until the resume
    assert sim.violations == []
    check_layer(full_plan, rows, interruptions=1)  # no tick marked twice; one run cut short
    assert any("reset" in line for _, line in sim.log_lines) and sim.operator.resumes >= 1
    scans = [r for r in svc.layers if r.scan == 4]
    assert scans[0].attempts == 2 and len([ld for ld in sim.scan.loads if ld.layer == 4]) == 1


def test_emergency_stop_mid_scan_aborts_with_everything_off(jobs):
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
    assert not svc.axes.build.homed  # positions are lost: the motors had no power
    assert sim.violations == []


def test_lost_scan_heartbeat_trips_the_board_watchdog_and_the_rest_of_the_layer_resumes(jobs):
    path, machine = jobs["slow"]
    sim, svc = start(path, machine, seed=6)
    tick = mid_mark(sim, svc, path, machine, layer=3, fraction=0.4)
    t_cut = sim.scan.clock.time(tick)
    sim.fault("scan_tx_lost", t_cut, 0.6)  # the Pi's heartbeats stop reaching the board
    finish(sim, svc)
    assert svc.state == "DONE", svc.outcome_reason
    assert Fault.SCAN_LINK_LOST in {r.fault for r in svc.fault_log}
    assert any("watchdog tripped" in e.message for e in svc.events)
    full_plan, rows = lit_by_plan(sim, svc, path, machine, 3)
    watchdog_ticks = ServiceConfig().scan.watchdog_ticks
    cut = rows[(rows[:, 5] >= tick) & (rows[:, 5] < tick + 3 * watchdog_ticks)]
    assert len(cut) == 0 or cut[-1, 5] <= tick + watchdog_ticks + 1  # dark within the watchdog time
    loads = [ld for ld in svc.loads if ld[0] == 3]
    assert len(loads) == 2 and loads[1][1] > 0 and loads[1][2] > 0  # the rest, behind a park move
    check_layer(full_plan, rows, interruptions=1)
    assert sim.violations == []


def test_lost_motion_link_aborts_and_the_board_shuts_itself_down(jobs):
    path, machine = jobs["plain"]
    sim, svc = start(path, machine, seed=7)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    t_cut = sim.t + 1.0
    sim.fault(FaultKind.MOTION_LINK_LOST, t_cut, 5.0)
    finish(sim, svc)
    assert svc.state == "FAULT" and Fault.MOTION_LINK_LOST in {r.fault for r in svc.fault_log}
    assert svc.now - t_cut < 1.0  # the host noticed within its heartbeat timeout (0.5 s) and a poll
    sim.run(svc, until=sim.t + 3.0)
    assert sim.motion.shutdown_reason is MotionShutdown.HEARTBEAT_LOST
    assert not sim.motion.permit_pin() and not sim.chain.signals.latched and not sim.bed_ready_wire()
    lit = np.array(sim.scan.lit)
    assert (lit[:, 0] < sim.scan.clock.ticks(t_cut)).all()
    assert sim.violations == []


def test_heater_runaway_opens_the_heaters_and_the_bed_cools(jobs):
    path, machine = jobs["hot"]
    sim, svc = start(path, machine, seed=8)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    t_fault = sim.t + 1.0
    sim.fault("heater_runaway", t_fault, target="build_piston")  # its thermistor falls off: reads room temperature
    finish(sim, svc, limit=8000)
    assert svc.state == "FAULT" and Fault.HEATER_FAULT in {r.fault for r in svc.fault_log}
    assert svc.group.fault.heater == "build_piston"
    assert svc.group.fault.kind in (th.OUT_OF_RANGE, th.NOT_HEATING, th.UNDER_TEMP)
    t_abort = next(e.t for e in svc.events if e.message.startswith("Stopping:"))
    assert t_abort - t_fault < 60
    after = [(t, temps, duties) for t, temps, duties in sim.thermal_log if t > t_abort + 0.5]
    assert all(all(d == 0 for d in duties.values()) for _, _, duties in after)  # every heater open
    peak = max(max(v.values()) for _, v, _ in sim.thermal_log)
    assert peak < machine.heaters[0].max_temp - 5
    # the service waited for every heater it can still read to reach open_temp
    end = after[-1][1]
    assert all(temp <= 51.0 for name, temp in end.items() if name != "build_piston")
    # the runaway piston, whose sensor is off it, is still cooling from its peak with its heater open
    piston = [temps["build_piston"] for _, temps, _ in after]
    assert piston[-1] < max(piston) - 10 and np.all(np.diff(piston[len(piston) // 4 :]) < 1e-6)
    assert any("cool by itself" in e.message for e in svc.events)
    assert any("can't be trusted" in e.message for e in svc.events)


def test_recoater_that_misses_park_pauses_rehomes_and_finishes(jobs):
    path, machine = jobs["plain"]
    sim, svc = start(path, machine, seed=9)
    run_until(sim, svc, lambda: svc.state == "RECOAT" and svc.layer == 7)
    sim.fault("recoater_stall", sim.t + 9.0, target="left")  # on the way back: the left side stops 6 mm short
    finish(sim, svc)
    assert svc.state == "DONE", svc.outcome_reason
    paused = [e for e in svc.events if e.state == "PAUSED" and "not confirmed in its park" in e.message]
    assert len(paused) == 1 and paused[0].layer == 7
    assert any(e.message == "Homing the recoater again." for e in svc.events)
    left = sim.recoater[0]
    assert left.lost_steps == round(6.0 * sim.spm_rec)
    assert left.phys == left.home_phys and -2 <= left.home_phys <= 0
    last = svc.targets[-1]
    assert sim.build.count - sim.build.home_count == last.build_steps
    assert sim.violations == [] and sim.powder.shorts == []
    assert len(sim.scan.loads) == 6
