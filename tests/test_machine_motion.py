"""Stepper motion: trapezoids, step times, Klipper-style step compression, steppers, the recoater and layers.

All of this is arithmetic checked against itself and against hand calculations. It says the host sends the board
exactly the steps it means to, on time to within 25 us, and that positions never drift. It can't say a motor
takes every step: missed steps, resonance and driver timing need a motor on a bench.
"""

import math
from collections import namedtuple
from types import SimpleNamespace

import numpy as np
import pytest

from xeroform.job.build import Recoat
from xeroform.job.profile import Bed, MachineProfile, Recoater, builtin_profile
from xeroform.machine.motion import (
    CLOCK_DIFF_MAX,
    MAX_ADD,
    MAX_COUNT,
    MAX_INTERVAL,
    MOTION_HZ,
    LayerTargets,
    MotionError,
    RecoaterDrive,
    Stepper,
    Trapezoid,
    axes_from_profile,
    check_command,
    compress,
    expand,
    homing_messages,
    ideal_step_clocks,
    job_layer_targets,
    layer_targets,
    max_error_ticks,
    plan_layer_beds,
    prepare_beds,
    step_windows,
)

HZ = MOTION_HZ
ERR = max_error_ticks(HZ)  # 25 us


def assert_valid(cmds, clocks, start, max_error):
    """Every queue_step in range, the exact step count, and each step in [ideal - min(err, gap/2), ideal]."""
    for c in cmds:
        check_command(*c)
        assert 1 <= c[1] <= MAX_COUNT and -MAX_ADD <= c[2] <= MAX_ADD and 1 <= c[0] <= MAX_INTERVAL
    got = expand(start, cmds)
    clocks = np.asarray(clocks, dtype=np.int64)
    assert got.size == clocks.size
    assert sum(c[1] for c in cmds) == clocks.size
    if clocks.size:
        gaps = np.diff(clocks, prepend=np.int64(start))
        assert (got <= clocks).all(), "a step came late"
        assert (got >= clocks - np.minimum(max_error, gaps // 2)).all(), "a step came too early"
        assert (np.diff(got, prepend=np.int64(start)) >= 1).all(), "steps out of order"
    return got


def homed_axes(machine=None):
    machine = machine or builtin_profile()
    axes = axes_from_profile(machine)
    for s in axes.steppers:
        s.home_plan(0, HZ)
        s.set_position_mm(0.0, clock=0)
    return machine, axes


# ---------------------------------------------------------------- trapezoid


def test_long_move_reaches_cruise_hand_calc():
    t = Trapezoid(360.0, 50.0, 300.0)
    assert t.v_cruise == 50.0
    assert t.t_accel == pytest.approx(50 / 300) and t.t_decel == pytest.approx(50 / 300)
    assert t.d_accel == pytest.approx(50**2 / 600) and t.d_decel == pytest.approx(50**2 / 600)
    assert t.d_cruise == pytest.approx(360 - 2 * 50**2 / 600)
    assert t.duration == pytest.approx(360 / 50 + 50 / 300)  # 7.3667 s: d/v + v/a for a symmetric trapezoid
    assert t.time_at(180.0) == pytest.approx(t.duration / 2)
    assert t.time_at(360.0) == pytest.approx(t.duration)


def test_short_move_is_a_triangle_that_never_reaches_cruise():
    t = Trapezoid(0.1, 3.0, 50.0)  # one 0.1 mm layer on the build bed
    assert t.v_cruise == pytest.approx(math.sqrt(50 * 0.1)) and t.v_cruise < 3.0
    assert t.d_cruise == 0.0 and t.t_cruise == 0.0
    assert t.duration == pytest.approx(2 * math.sqrt(0.1 / 50))  # 89.44 ms
    assert t.time_at(0.05) == pytest.approx(t.duration / 2)
    assert t.velocity_at(t.duration / 2) == pytest.approx(t.v_cruise)


def test_start_and_end_speeds_and_round_trips():
    for args in [(10.0, 20.0, 100.0, 5.0, 10.0), (3.0, 40.0, 1000.0, 40.0, 40.0), (2.0, 40.0, 100.0, 0.0, 20.0)]:
        t = Trapezoid(*args)
        d = np.linspace(0, t.distance, 1001)
        ts = t.time_at(d)
        assert ts[0] == 0.0 and ts[-1] == pytest.approx(t.duration)
        assert (np.diff(ts) > 0).all()
        assert np.allclose(t.position_at(ts), d, atol=1e-9)
        assert t.velocity_at(0.0) == pytest.approx(t.v_start)
        assert t.velocity_at(t.duration) == pytest.approx(t.v_end, abs=1e-9)
    pure_accel = Trapezoid(2.0, 40.0, 100.0, 0.0, 20.0)  # exactly enough room to reach 20 mm/s
    assert pure_accel.d_decel == pytest.approx(0.0, abs=1e-12) and pure_accel.duration == pytest.approx(0.2)


def test_time_at_is_vectorised_and_bounded():
    t = Trapezoid(5.0, 10.0, 100.0)
    assert isinstance(t.time_at(1.0), float)
    assert t.time_at([0.0, 5.0]).shape == (2,)
    with pytest.raises(MotionError):
        t.time_at(5.1)
    with pytest.raises(MotionError):
        t.time_at(-0.1)
    with pytest.raises(MotionError):
        t.time_at(float("nan"))


def test_zero_length_trapezoid():
    t = Trapezoid(0.0, 10.0, 100.0)
    assert t.duration == 0.0 and t.time_at(0.0) == 0.0 and t.position_at(1.0) == 0.0


@pytest.mark.parametrize(
    "args",
    [
        (-1.0, 10.0, 100.0),
        (1.0, 0.0, 100.0),
        (1.0, 10.0, 0.0),
        (1.0, 10.0, 100.0, 11.0),
        (1.0, 10.0, 100.0, 0.0, -1.0),
        (1.0, 30.0, 100.0, 0.0, 20.0),  # needs 2 mm to reach 20 mm/s
        (float("inf"), 10.0, 100.0),
        (True, 10.0, 100.0),
        ("1", 10.0, 100.0),
    ],
)
def test_bad_trapezoids_are_refused(args):
    with pytest.raises(MotionError):
        Trapezoid(*args)


# ---------------------------------------------------------------- ideal step clocks


def test_steps_fall_on_half_step_crossings():
    # pure cruise at 50 mm/s on 80 steps/mm: 4000 steps/s, exactly 45000 ticks apart, the first half a step in
    t = Trapezoid(1.0, 50.0, 300.0, 50.0, 50.0)
    c = ideal_step_clocks(1.0, 80.0, t, 1000, HZ)
    assert c.dtype == np.int64 and c.size == 80
    assert c[0] == 1000 + 22500 and (np.diff(c) == 45000).all()
    # any profile: step k is due when (k - 0.5) microsteps are covered
    t = Trapezoid(0.1, 3.0, 50.0)
    c = ideal_step_clocks(-0.1, 1600.0, t, 0, HZ)  # direction doesn't matter here
    k = np.arange(1, 161)
    assert np.array_equal(c, np.rint(t.time_at((k - 0.5) / 1600) * HZ).astype(np.int64))


def test_ideal_step_clock_errors():
    t = Trapezoid(0.1, 3.0, 50.0)
    with pytest.raises(MotionError):
        ideal_step_clocks(0.2, 1600.0, t, 0, HZ)  # profile is for another distance
    with pytest.raises(MotionError):
        ideal_step_clocks(0.1, 1605.5, t, 0, HZ)  # 160.55 microsteps
    with pytest.raises(MotionError):
        ideal_step_clocks(0.1, 0.0, t, 0, HZ)
    assert ideal_step_clocks(0.0, 1600.0, Trapezoid(0.0, 3.0, 50.0), 7, HZ).size == 0


# ---------------------------------------------------------------- compression


def test_compression_keeps_every_step_in_its_window_randomized():
    rng = np.random.default_rng(20261231)
    for _ in range(250):
        spm = float(rng.choice([80.0, 1600.0, 400.0, 3200.0, 53.3333]))
        n = int(rng.integers(1, 12000))
        v = float(rng.uniform(0.2, 120.0))
        a = float(rng.uniform(5.0, 8000.0))
        err = int(rng.choice([0, 1, 90, 900, ERR, 2 * ERR]))
        start = int(rng.integers(0, 10**12))
        trap = Trapezoid(n / spm, v, a)
        clocks = ideal_step_clocks(n / spm, spm, trap, start, HZ)
        cmds = compress(clocks, start, err)
        assert_valid(cmds, clocks, start, err)


def test_compression_with_start_and_end_speeds_and_jitter():
    rng = np.random.default_rng(7)
    for _ in range(60):
        n, a = int(rng.integers(80, 1600)), float(rng.uniform(50, 3000))
        d, vs = n / 80, float(rng.uniform(0, 40))
        lo_ve, hi_ve = math.sqrt(max(0.0, vs * vs - 2 * a * d)), min(40.0, math.sqrt(vs * vs + 2 * a * d))
        trap = Trapezoid(d, 40.0, a, vs, float(rng.uniform(lo_ve, hi_ve)))
        clocks = ideal_step_clocks(d, 80.0, trap, 0, HZ)
        assert_valid(compress(clocks, 0, ERR), clocks, 0, ERR)
    # arbitrary increasing clocks, not from any profile
    for _ in range(40):
        clocks = np.cumsum(rng.integers(1, 200_000, size=int(rng.integers(1, 3000))))
        for err in (0, 50, ERR):
            assert_valid(compress(clocks, 0, err), clocks, 0, err)


def test_zero_error_reproduces_ideal_steps_exactly():
    trap = Trapezoid(360.0, 50.0, 300.0)
    clocks = ideal_step_clocks(360.0, 80.0, trap, 5, HZ)
    got = assert_valid(compress(clocks, 5, 0), clocks, 5, 0)
    assert np.array_equal(got, clocks)


def test_cruise_packs_into_one_command():
    trap = Trapezoid(1.0, 50.0, 300.0, 50.0, 50.0)
    clocks = ideal_step_clocks(1.0, 80.0, trap, 0, HZ)
    cmds = compress(clocks, 0, 0)
    assert len(cmds) == 2 and cmds[-1] == (45000, cmds[-1][1], 0)  # the first step is half a step in
    assert np.array_equal(expand(0, cmds), clocks)
    sweep = compress(ideal_step_clocks(360.0, 80.0, Trapezoid(360.0, 50.0, 300.0), 0, HZ), 0, ERR)
    assert max(sweep, key=lambda c: c[1]) == (45000, 28130, 0)  # the whole cruise
    assert len(sweep) < 60  # 28800 steps


def test_count_limit_splits_long_moves():
    trap = Trapezoid(100.0, 3.0, 50.0)  # 160000 microsteps on a bed
    clocks = ideal_step_clocks(100.0, 1600.0, trap, 0, HZ)
    cmds = compress(clocks, 0, ERR)
    assert_valid(cmds, clocks, 0, ERR)
    assert max(c[1] for c in cmds) == MAX_COUNT and sum(c[1] for c in cmds) == 160000


def test_add_limit_is_never_exceeded():
    k = np.arange(1, 400, dtype=np.int64)
    clocks = 1_000_000 * k + 100_000 * (k * (k - 1) // 2)  # wants add = 100000 per step
    cmds = compress(clocks, 0, 0)
    got = assert_valid(cmds, clocks, 0, 0)
    assert np.array_equal(got, clocks)
    assert max(abs(c[2]) for c in cmds) <= MAX_ADD
    k = np.arange(1, 200, dtype=np.int64)
    clocks = 400_000_000 * k - 50_000 * (k * (k - 1) // 2)  # strongly decelerating
    assert_valid(compress(clocks, 0, 10), clocks, 0, 10)


def test_compress_input_errors():
    assert compress([], 0, ERR) == []
    with pytest.raises(MotionError):
        compress([10, 10, 20], 0, ERR)  # two steps on one tick
    with pytest.raises(MotionError):
        compress([30, 20], 0, ERR)
    with pytest.raises(MotionError):
        compress([0, 20], 0, ERR)  # first step on the start clock
    with pytest.raises(MotionError):
        compress([MAX_INTERVAL + 1], 0, ERR)  # too long for one interval
    with pytest.raises(MotionError):
        compress([10], 0, -1)
    with pytest.raises(MotionError):
        compress([10], 0, 2.5)
    lo, hi = step_windows([100, 104, 10_000], 0, ERR)
    assert list(lo) == [50, 102, 10_000 - ERR] and list(hi) == [100, 104, 10_000]


@pytest.mark.parametrize(
    "cmd",
    [
        (0, 1, 0),
        (MAX_INTERVAL + 1, 1, 0),
        (10, 0, 0),
        (10, MAX_COUNT + 1, 0),
        (10, 5, MAX_ADD + 1),
        (10, 5, -MAX_ADD - 1),
        (10, 5, -3),  # interval would hit 10 - 12 < 1
        (MAX_INTERVAL - 5, 3, 10),  # interval would pass 2^31
        (10.0, 1, 0),
        (True, 1, 0),
    ],
)
def test_bad_queue_step_commands_are_refused(cmd):
    with pytest.raises(MotionError):
        expand(0, [cmd])


def test_expand_matches_the_board_loop():
    # first step `interval` after the last one, then interval += add after every step (MCU_Commands.html)
    assert list(expand(100, [(10, 4, 2), (5, 2, 0)])) == [110, 122, 136, 152, 157, 162]
    assert expand(0, []).size == 0


# ---------------------------------------------------------------- stepper


def test_unhomed_and_out_of_range_moves_are_refused_without_moving():
    s = Stepper("x", 0, 80.0, 0.0, 360.0, 80.0, 300.0)
    with pytest.raises(MotionError, match="homed"):
        s.plan(10.0, 0, HZ)
    s.set_position_mm(0.0)
    for bad in (360.1, -0.1):
        with pytest.raises(MotionError, match="travel"):
            s.plan(bad, 0, HZ)
        assert s.position_steps == 0 and s.busy_until == 0
    p = s.plan(360.0, 0, HZ)
    assert p.end_steps == 28800 == s.position_steps


def test_direction_lock_and_override():
    m, axes = homed_axes()
    b, f = axes.build, axes.feed
    assert (b.direction_lock, f.direction_lock) == (-1, 1)
    up = b.plan(50.0, 0, HZ, override=True)  # setup move against the lock, asked for
    with pytest.raises(MotionError, match="only moves down"):
        b.plan(60.0, up.end_clock, HZ)
    assert b.position_mm == 50.0
    down = b.plan(40.0, up.end_clock, HZ)
    assert down.dir == -1 and b.position_mm == 40.0
    f.plan(10.0, 0, HZ)
    with pytest.raises(MotionError, match="only moves up"):
        f.plan(5.0, f.busy_until, HZ)
    assert f.position_mm == 10.0
    unload = f.plan(0.0, f.busy_until, HZ, override=True)  # UNLOAD FEED: explicit exception
    assert unload.dir == -1 and f.position_steps == 0


def test_homing_is_allowed_against_the_lock_and_leaves_position_unknown():
    m, axes = homed_axes()
    f = axes.feed
    f.plan(20.0, 0, HZ)
    h = f.home_plan(f.busy_until, HZ)
    assert h.homing and h.dir == -1 and h.steps == round(1.5 * 114.0 * 1600)
    assert h.reset_clock == h.start_clock and h.base_clock == h.start_clock
    assert not f.homed and h.end_steps is None
    with pytest.raises(MotionError, match="homed"):
        f.plan(1.0, h.end_clock, HZ)
    trigger = h.start_clock + 12_345_678
    f.set_position_mm(0.0, clock=trigger)  # the switch fired here; the board dropped the rest
    p = f.plan(1.0, trigger, HZ)
    assert p.reset_clock == trigger  # the board's queue was cleared, so the step clock starts again
    with pytest.raises(MotionError):
        f.home_plan(p.end_clock, HZ, distance_mm=0.0)
    msgs = homing_messages(h, endstop_oid=9, hz=HZ)
    assert msgs[0] == (
        "endstop_home",
        {"oid": 9, "stepper_oid": f.oid, "clock": h.start_clock, "sample_ticks": 2700, "sample_count": 4,
         "pin_value": 1},
    )  # fmt: skip
    assert msgs[1:] == h.messages()
    with pytest.raises(MotionError):
        homing_messages(p, 9, HZ)


def test_zero_length_move():
    s = Stepper("x", 3, 80.0, 0.0, 360.0, 80.0, 300.0)
    s.set_position_mm(12.5)
    p = s.plan(12.5, 1000, HZ)
    assert p.steps == 0 and p.dir == 0 and p.cmds == () and p.messages() == [] and p.end_clock == 1000
    assert p.step_clocks().size == 0 and s.position_steps == 1000 and s.busy_until == 0


def test_direction_changes_and_messages():
    s = Stepper("x", 5, 80.0, 0.0, 360.0, 80.0, 300.0, invert=True)
    assert s.config_message() == ("config_stepper", {"oid": 5, "invert_dir": 1})
    s.set_position_mm(100.0)
    clock = 0
    for target, want_dir in [(150.0, 1), (120.0, 0), (121.0, 1), (0.0, 0)]:
        before = s.position_steps
        p = s.plan(target, clock, HZ)
        msgs = p.messages()
        names = [n for n, _ in msgs]
        assert names[0] in ("reset_step_clock", "set_next_step_dir")
        dirs = [v["dir"] for n, v in msgs if n == "set_next_step_dir"]
        assert dirs == [want_dir]
        qs = [v for n, v in msgs if n == "queue_step"]
        assert sum(q["count"] for q in qs) == abs(s.position_steps - before) == p.steps
        assert all(set(q) == {"oid", "interval", "count", "add"} and q["oid"] == 5 for q in qs)
        assert p.step_clocks()[-1] <= p.end_clock
        clock = p.end_clock
    assert s.position_steps == 0 and s.last_dir == -1


def test_back_to_back_plans_chain_and_long_pauses_reset():
    s = Stepper("x", 1, 80.0, 0.0, 360.0, 80.0, 300.0)
    s.set_position_mm(0.0)
    a = s.plan(360.0, 0, HZ)
    assert a.reset_clock == 0 and a.send_after is None
    b = s.plan(0.0, a.end_clock, HZ)  # straight back: no clock reset while the board is still stepping
    assert b.reset_clock is None and b.base_clock == a.last_step_clock
    assert b.messages()[0][0] == "set_next_step_dir"
    ideal = ideal_step_clocks(360.0, 80.0, Trapezoid(360.0, 80.0, 300.0), b.start_clock, HZ)
    assert_valid(list(b.cmds), ideal, b.base_clock, ERR)
    later = b.end_clock + CLOCK_DIFF_MAX + 1
    c = s.plan(10.0, later, HZ)
    assert c.reset_clock == later and c.send_after == b.last_step_clock
    big = 2**40 + 17  # 64-bit host clock; the board gets the low 32 bits
    d = s.plan(20.0, big, HZ)
    assert d.messages()[0] == ("reset_step_clock", {"oid": 1, "clock": big & 0xFFFFFFFF})


def test_identical_moves_give_identical_commands():
    s = Stepper("x", 1, 1600.0, 0.0, 114.0, 3.0, 50.0, -1)
    s.set_position_mm(100.0)
    plans = []
    clock = 0
    for i in range(1, 6):
        clock += HZ * 20  # one layer every 20 s
        plans.append(s.plan_steps(160000 - 160 * i, clock, HZ))
    assert len({p.cmds for p in plans}) == 1 and all(p.reset_clock == p.start_clock for p in plans)


def test_stepper_refuses_bad_timing_and_speeds():
    s = Stepper("x", 1, 80.0, 0.0, 360.0, 80.0, 300.0)
    s.set_position_mm(0.0)
    p = s.plan(100.0, 1000, HZ)
    with pytest.raises(MotionError, match="runs until"):
        s.plan(0.0, p.end_clock - 1, HZ)  # overlaps the move still running
    with pytest.raises(MotionError, match="Hz"):
        s.plan(0.0, p.end_clock, 84_000_000)
    for v, a in [(81.0, None), (0.0, None), (None, 301.0), (None, -1.0), (float("nan"), None)]:
        with pytest.raises(MotionError):
            s.plan(0.0, p.end_clock, HZ, v=v, a=a)
    for bad_clock in (-1, 1.5, True):
        with pytest.raises(MotionError):
            s.plan(0.0, bad_clock, HZ)
    with pytest.raises(MotionError):
        s.plan_steps(10.5, p.end_clock, HZ)
    assert s.position_mm == 100.0
    slow = s.plan(99.0, p.end_clock, HZ, v=1.0, a=10.0)
    assert slow.duration == pytest.approx(Trapezoid(1.0, 1.0, 10.0).duration)
    s.lose_position()
    assert not s.homed


@pytest.mark.parametrize(
    "kw",
    [
        {"oid": 256},
        {"oid": -1},
        {"steps_per_mm": 0},
        {"max_mm": 0.0},
        {"max_v": 0},
        {"max_a": float("inf")},
        {"direction_lock": 2},
        {"direction_lock": True},
    ],
)
def test_bad_steppers_are_refused(kw):
    args = {"name": "x", "oid": 0, "steps_per_mm": 80.0, "min_mm": 0.0, "max_mm": 10.0, "max_v": 5.0, "max_a": 50.0}
    args.update(kw)
    with pytest.raises(MotionError):
        Stepper(**args)


def test_plan_rounds_to_the_nearest_microstep():
    s = Stepper("x", 0, 1600.0, 0.0, 114.0, 3.0, 50.0)
    s.set_position_mm(0.0)
    s.plan(10.00031, 0, HZ)
    assert s.position_steps == 16000  # 0.00031 mm is under half a microstep (0.000625 mm)


def test_moves_are_timed_like_the_hand_calculation():
    m, axes = homed_axes()
    b = axes.build
    b.plan(113.0, 0, HZ, override=True)
    start = b.busy_until + HZ  # a second later: a fresh step clock
    p = b.plan(112.9, start, HZ)  # one 0.1 mm layer: a triangle, 160 microsteps
    T = 2 * math.sqrt(0.1 / 50)
    assert p.duration == pytest.approx(T) and p.end_clock == start + round(T * HZ)
    steps = p.step_clocks()
    first = math.sqrt(2 * (0.5 / 1600) / 50)  # half a microstep in, from rest
    last = T - first  # half a microstep before the end, by symmetry
    for got, hand in ((steps[0], first), (steps[-1], last)):
        assert start + round(hand * HZ) - ERR <= got <= start + round(hand * HZ)
    assert steps.size == 160 and steps[-1] <= p.end_clock


# ---------------------------------------------------------------- recoater


def test_recoater_sides_stay_identical():
    m, axes = homed_axes()
    r = axes.recoater
    assert len(r.sides) == 2 and r.squared
    rng = np.random.default_rng(3)
    clock = 0
    for _ in range(40):
        plans = r.plan(float(rng.uniform(0, 360)), clock, HZ, v=float(rng.uniform(5, 80)))
        left, right = plans
        assert left.cmds == right.cmds and left.base_clock == right.base_clock and left.dir == right.dir
        assert left.oid != right.oid
        assert np.array_equal(left.step_clocks(), right.step_clocks())
        assert r.sides[0].position_steps == r.sides[1].position_steps
        clock = left.end_clock
    assert r.squared


def test_recoater_sweep_timing_hand_calc():
    m, axes = homed_axes()
    rc = m.recoater
    sweep = axes.recoater.sweep(1000, HZ, rc.travel, rc.sweep_speed, rc.return_speed)
    out_t = 360 / 50 + 50 / 300  # 7.3667 s
    back_t = 360 / 80 + 80 / 300  # 4.7667 s
    assert sweep.out[0].duration == pytest.approx(out_t) and sweep.back[0].duration == pytest.approx(back_t)
    assert sweep.end_clock == 1000 + round(out_t * HZ) + round(back_t * HZ)
    assert sweep.out[0].steps == sweep.back[0].steps == 28800
    assert sweep.back[0].reset_clock is None  # straight back, chained on the sweep's last step
    assert axes.recoater.position_mm == 0.0
    with pytest.raises(MotionError, match="park"):
        axes.recoater.sweep(sweep.end_clock, HZ, 360.0, 50.0, 80.0, park_mm=-1.0)
    assert axes.recoater.position_mm == 0.0
    out = ideal_step_clocks(360.0, 80.0, Trapezoid(360.0, 50.0, 300.0), 1000, HZ)
    assert_valid(list(sweep.out[0].cmds), out, 1000, ERR)


def test_recoater_homes_each_side_on_its_own_switch():
    m, axes = homed_axes()
    r = axes.recoater
    r.plan(200.0, 0, HZ)
    homes = r.home_plans(r.sides[0].busy_until, HZ)
    assert [p.oid for p in homes] == [s.oid for s in r.sides] and all(p.homing for p in homes)
    assert not r.squared
    with pytest.raises(MotionError, match="aren't homed"):
        r.plan(10.0, homes[0].end_clock, HZ)
    t0 = homes[0].start_clock
    r.set_home(0, clock=t0 + 100_000_000)  # left reaches its switch first
    with pytest.raises(MotionError, match="aren't homed"):
        r.plan(10.0, t0 + 200_000_000, HZ)  # right still running
    r.set_home(1, clock=t0 + 130_000_000)  # right a bit later: the roller is square again
    assert r.squared
    with pytest.raises(MotionError, match="runs until"):
        r.plan(10.0, t0 + 110_000_000, HZ)  # right hasn't stopped yet at that clock
    assert r.sides[0].position_steps == 0  # the refused move moved neither side
    left, right = r.plan(10.0, t0 + 130_000_000, HZ)
    assert left.cmds == right.cmds and left.reset_clock == right.reset_clock == t0 + 130_000_000


def test_recoater_out_of_square_is_refused():
    m, axes = homed_axes()
    r = axes.recoater
    r.set_home(1, mm=0.5)  # a side reports somewhere else
    with pytest.raises(MotionError):
        r.plan(10.0, 0, HZ)
    assert r.sides[0].position_steps == 0 and r.sides[1].position_steps == 40


def test_single_motor_recoater_and_bad_drives():
    m = MachineProfile(recoater=Recoater(motors=1, invert=[True]))
    axes = axes_from_profile(m)
    assert len(axes.recoater.sides) == 1 and axes.recoater.sides[0].invert
    assert [c[1]["oid"] for c in axes.config_messages()] == [0, 1, 2]
    a = Stepper("a", 2, 80.0, 0.0, 360.0, 80.0, 300.0)
    with pytest.raises(MotionError):
        RecoaterDrive([a, Stepper("b", 3, 81.0, 0.0, 360.0, 80.0, 300.0)])
    with pytest.raises(MotionError):
        RecoaterDrive([a, Stepper("b", 2, 80.0, 0.0, 360.0, 80.0, 300.0)])
    with pytest.raises(MotionError):
        RecoaterDrive([Stepper("b", 3, 80.0, 0.0, 360.0, 80.0, 300.0, 1)])
    with pytest.raises(MotionError):
        RecoaterDrive([])


def test_axes_from_profile():
    m = builtin_profile()
    axes = axes_from_profile(m)
    assert axes.build.steps_per_mm == 1600.0 and axes.feed.steps_per_mm == 1600.0
    assert axes.recoater.sides[0].steps_per_mm == 80.0
    assert (axes.build.max_v, axes.build.max_a, axes.build.max_mm) == (3.0, 50.0, 114.0)
    assert axes.recoater.sides[0].max_v == 80.0 and axes.slack_mm == 0.5
    assert [s.oid for s in axes.steppers] == [0, 1, 2, 3]


# ---------------------------------------------------------------- layers


def test_layer_targets_are_whole_full_steps():
    m = builtin_profile()
    t = layer_targets(m, 0.1, 0.12, 1)
    assert t == LayerTargets(1, 113 * 1600 - 160, 1 * 1600 + 192, 10, 12)
    assert layer_targets(m, 0.1 * 3, 0.12 * 3, 3).build_full_steps == 30  # 0.30000000000000004 is still 30 steps
    for down, up in [(0.105, 0.12), (0.1, 0.125), (0.1, 0.0001)]:
        with pytest.raises(MotionError, match="full motor steps"):
            layer_targets(m, down, up)
    for down, up in [(-0.1, 0.12), (0.1, float("nan"))]:
        with pytest.raises(MotionError):
            layer_targets(m, down, up)
    assert layer_targets(m, 0.0, 0.0).build_steps == 113 * 1600


def test_layer_targets_stay_inside_travel():
    m = builtin_profile()
    up = 0.12
    layer_targets(m, 941 * 0.1, 941 * up, 941)  # feed bed at 113.92 mm of 114
    with pytest.raises(MotionError, match="feed bed would go past"):
        layer_targets(m, 942 * 0.1, 942 * up, 942)
    with pytest.raises(MotionError, match="below its sensor"):
        layer_targets(m, 113.01, 0.0)


def test_job_layer_targets_checks_the_whole_job():
    m = builtin_profile()
    recoats = [Recoat(n, n * 0.1, n * 0.12, None) for n in range(1, 51)]
    out = job_layer_targets(m, recoats, layer_mm=0.1)
    assert len(out) == 50 and out[-1].build_full_steps == 500 and out[-1].feed_full_steps == 600
    Step = namedtuple("RecoatStep", "number build_down_mm feed_up_mm scan")  # the bundle's shape
    assert job_layer_targets(m, [Step(n, n * 0.1, n * 0.12, None) for n in range(1, 4)]) == out[:3]
    with pytest.raises(MotionError, match="goes back"):
        job_layer_targets(m, [Recoat(1, 0.2, 0.12, None), Recoat(2, 0.1, 0.24, None)])
    with pytest.raises(MotionError, match="numbered"):
        job_layer_targets(m, [Recoat(2, 0.1, 0.12, None)])
    with pytest.raises(MotionError, match="moves"):
        job_layer_targets(m, [Recoat(1, 0.1, 0.12, None), Recoat(2, 0.3, 0.24, None)], layer_mm=0.1)
    with pytest.raises(MotionError, match="whole number"):
        job_layer_targets(m, recoats, layer_mm=0.105)
    with pytest.raises(MotionError):
        job_layer_targets(m, [object()])


def test_layers_need_the_slack_taken_up_first():
    m = builtin_profile()
    cold = axes_from_profile(m)
    cold.build.set_position_mm(0.0)
    with pytest.raises(MotionError, match="feed_bed isn't homed"):
        prepare_beds(cold, m, 0, HZ)
    assert cold.build.position_steps == 0 and cold.build.busy_until == 0
    m, axes = homed_axes()
    with pytest.raises(MotionError, match="slack"):
        plan_layer_beds(axes, layer_targets(m, 0.1, 0.12, 1), 0, HZ)
    axes.build.plan(m.process.build_level, 0, HZ, override=True)  # straight up: nut loaded the wrong way
    axes.feed.plan(m.process.feed_start, 0, HZ)
    with pytest.raises(MotionError, match="build_bed: take up"):
        plan_layer_beds(axes, layer_targets(m, 0.1, 0.12, 1), axes.build.busy_until, HZ)
    m, axes = homed_axes()
    prep = prepare_beds(axes, m, 0, HZ)
    assert [p.dir for p in prep.plans] == [1, 1, -1, 1]
    assert axes.build.position_mm == m.process.build_level and axes.feed.position_mm == m.process.feed_start
    moves = plan_layer_beds(axes, layer_targets(m, 0.1, 0.12, 1), prep.end_clock, HZ)
    assert [p.dir for p in moves.plans] == [-1, 1] and [p.steps for p in moves.plans] == [160, 192]
    seq = plan_layer_beds(axes, layer_targets(m, 0.2, 0.24, 2), moves.end_clock, HZ, sequential=True)
    assert seq.plans[1].start_clock == seq.plans[0].end_clock


def test_a_refused_layer_moves_neither_bed():
    m, axes = homed_axes()
    prep = prepare_beds(axes, m, 0, HZ)
    b, f = axes.build.position_steps, axes.feed.position_steps
    bad = LayerTargets(1, b - 160, f - 16, 10, -1)  # feed would go down
    with pytest.raises(MotionError, match="only moves up"):
        plan_layer_beds(axes, bad, prep.end_clock, HZ)
    assert (axes.build.position_steps, axes.feed.position_steps) == (b, f)
    assert axes.build.busy_until <= prep.end_clock


def test_a_thousand_layers_without_drift():
    # one feed bin of 130 mm, so a 1000-layer job fits (the stock 114 mm bin holds 941 layers of 0.1 mm)
    m = MachineProfile(feed=Bed(travel=130.0))
    m, axes = homed_axes(m)
    down, up = m.build.full_step * 10, m.feed.full_step * 12  # as make_job computes them
    recoats = [Recoat(n, n * down, n * up, None) for n in range(1, 1001)]  # float totals, like the job's
    targets = job_layer_targets(m, recoats, layer_mm=0.1)
    clock = prepare_beds(axes, m, 0, HZ).end_clock
    build0, feed0 = axes.build.position_steps, axes.feed.position_steps
    moved = {"build": 0, "feed": 0}
    rc = m.recoater
    for t in targets:
        beds = plan_layer_beds(axes, t, clock, HZ)
        bp, fp = beds.plans
        assert bp.dir == -1 and fp.dir == 1
        moved["build"] += sum(c[1] for c in bp.cmds)
        moved["feed"] += sum(c[1] for c in fp.cmds)
        sweep = axes.recoater.sweep(beds.end_clock, HZ, rc.travel, rc.sweep_speed, rc.return_speed)
        assert sweep.out[0].cmds == sweep.out[1].cmds and sweep.back[0].cmds == sweep.back[1].cmds
        assert axes.build.position_steps == build0 - 16 * t.build_full_steps
        assert axes.feed.position_steps == feed0 + 16 * t.feed_full_steps
        assert all(s.position_steps == 0 for s in axes.recoater.sides)
        clock = sweep.end_clock + 3 * HZ  # spread wait, then the scan
    assert axes.build.position_steps == build0 - 1000 * 160 == round((113.0 - 100.0) * 1600)
    assert axes.feed.position_steps == feed0 + 1000 * 192 == round((1.0 + 120.0) * 1600)
    assert moved == {"build": 160_000, "feed": 192_000}


def test_a_real_job_runs_through_the_layer_helper():
    from xeroform.job import make_job
    from xeroform.layers import Contour, Layer, ScanParams

    try:
        from xeroform.config import SliceConfig

        config = SliceConfig()
    except ImportError:  # the slicer config needs scipy; make_job only reads these two things from it
        laser = SimpleNamespace(contour=ScanParams(4, 400), hatch=ScanParams(5, 500), jump_speed=2000.0)
        config = SimpleNamespace(layer_thickness=0.1, laser_settings=lambda: laser)
    s = 5.0
    square = np.array([[-s, -s], [s, -s], [s, s], [-s, s], [-s, -s]])
    layers = [Layer(i * 0.1, [Contour(square, ScanParams(4, 400))]) for i in range(1, 11)]
    m = builtin_profile()
    job = make_job(layers, config, m, "part")
    targets = job_layer_targets(m, job.recoats, job.layer)
    m, axes = homed_axes(m)
    clock = prepare_beds(axes, m, 0, HZ).end_clock
    for t in targets:
        clock = plan_layer_beds(axes, t, clock, HZ).end_clock
    last = job.recoats[-1]
    assert axes.build.position_steps == round((m.process.build_level - last.build_down) * 1600)
    assert axes.feed.position_steps == round((m.process.feed_start + last.feed_up) * 1600)


def test_messages_encode_on_the_motion_protocol():
    commands = pytest.importorskip("xeroform.machine.commands")
    assert commands.MOTION_HZ == MOTION_HZ
    m, axes = homed_axes()
    prep = prepare_beds(axes, m, 0, HZ)
    beds = plan_layer_beds(axes, layer_targets(m, 0.1, 0.12, 1), prep.end_clock, HZ)
    sweep = axes.recoater.sweep(beds.end_clock, HZ, 360.0, 50.0, 80.0)
    home = axes.feed.home_plan(sweep.end_clock, HZ)
    msgs = axes.config_messages() + homing_messages(home, 7, HZ)
    for p in (*prep.plans, *beds.plans, *sweep.out, *sweep.back):
        msgs += p.messages()
    for name, values in msgs:
        assert commands.MOTION.decode(commands.MOTION.encode(name, **values)) == [(name, values)]
