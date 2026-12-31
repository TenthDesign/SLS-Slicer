"""Galvo calibration and layer planning (simulated: no mirrors, laser or card were used)."""

from __future__ import annotations

import math
import struct
import zlib
from types import SimpleNamespace

import numpy as np
import pytest

from xeroform.machine.commands import SCAN
from xeroform.machine.galvo import (
    CENTER_CODE,
    DEFAULT_UNITS_PER_MM,
    DWELL,
    DWELL_LIMIT_MAX_TICKS,
    DWELL_MOVE_MIN,
    JUMP,
    MARK,
    MAX_STEP_PER_TICK,
    WATCHDOG_MAX_TICKS,
    CorrectionGrid,
    Delays,
    GalvoCalibration,
    ScanConfig,
    ScanError,
    Segment,
    TwoMirrorGeometry,
    dwell_peak,
    expand_segments,
    layer_crc,
    layer_messages,
    layer_seconds,
    layer_ticks,
    longest_still_on,
    plan_layer,
    plan_park,
)
from xeroform.machine.scanmcu import DONE, ScanController

LSB_MM = 1 / DEFAULT_UNITS_PER_MM  # about 1.83 um
HZ = 100_000


def run(points, power=5.0, speed=1000.0, jump=2000.0):
    return SimpleNamespace(points=np.asarray(points, dtype=float), power=power, speed=speed, jump=jump)


def layer(*runs, number=1):
    return SimpleNamespace(number=number, z=0.1 * number, runs=list(runs))


def random_layer(rng, n_runs=8, field=90.0, max_pts=4):
    runs = []
    for _ in range(n_runs):
        k = int(rng.integers(2, max_pts + 1))
        pts = rng.uniform(-field / 2, field / 2, size=(k, 2))
        runs.append(run(pts, rng.uniform(0, 10), rng.uniform(200, 2500), rng.uniform(1000, 3000)))
    return layer(*runs)


def armed_run(segs, max_power=1000, dwell=DWELL_LIMIT_MAX_TICKS):
    """Run segments on the reference model, armed and uninterrupted; returns its per-tick output."""
    c = ScanController()
    cfg = ScanConfig(max_power, WATCHDOG_MAX_TICKS, dwell, DWELL_MOVE_MIN)  # the loosest guards the board takes
    c.handle(*cfg.message())
    for name, p in layer_messages(1, segs):
        c.handle(name, p)
    c.set_inputs(True, True)
    c.handle("arm", {"layer": 1})
    c.handle("layer_start", {"layer": 1, "clock": 0})
    parts, left = [], layer_ticks(segs)
    while left:  # the board's watchdog is at most 1 s now: keep feeding it, as the host does
        c.handle("heartbeat", {"clock": c.clock})
        parts.append(c.run(min(left, WATCHDOG_MAX_TICKS // 2)))
        left -= len(parts[-1][0])
    assert c.state == DONE
    return tuple(np.concatenate([p[i] for p in parts]) for i in range(3))


# ---------------------------------------------------------------------------------------------------------------------
# calibration


def test_default_calibration_maps_centre_and_scale():
    cal = GalvoCalibration()
    assert cal.to_units((0, 0)).tolist() == [CENTER_CODE, CENTER_CODE]
    assert cal.to_units((10, -10)).tolist() == [round(32768 + 10 * 65535 / 120), round(32768 - 10 * 65535 / 120)]
    corners = cal.to_units([[-47.5, -47.5], [47.5, 47.5]])
    assert corners.min() > 0 and corners.max() < 65535  # the 95 mm field sits inside the 120 mm code span


@pytest.mark.parametrize("bad", [(47.6, 0), (0, -47.6), (float("nan"), 0), (float("inf"), 1)])
def test_out_of_field_is_refused(bad):
    with pytest.raises(ScanError):
        GalvoCalibration().to_units(bad)


def test_codes_outside_dac_range_are_refused():
    cal = GalvoCalibration(center=(60000, 32768))
    with pytest.raises(ScanError, match="0..65535"):
        cal.to_units((47, 0))


def test_bad_calibration_values_are_refused():
    with pytest.raises(ScanError):
        GalvoCalibration(units_per_mm=(0, 500))
    with pytest.raises(ScanError):
        GalvoCalibration(field_mm=-1)
    with pytest.raises(ScanError):
        GalvoCalibration(grid=TwoMirrorGeometry().card_grid(9, 80))  # grid smaller than the 95 mm field
    with pytest.raises(ScanError):
        CorrectionGrid(100, np.zeros((3, 4, 2)))
    with pytest.raises(ScanError):
        CorrectionGrid(100, np.full((3, 3, 2), np.nan))


def test_rotation_swap_and_flips():
    upm = 65535 / 120
    rot = GalvoCalibration(rotation_deg=90)
    assert rot.to_units((10, 0)).tolist() == [32768, round(32768 + 10 * upm)]
    sw = GalvoCalibration(swap_xy=True, flip_x=True)
    # swap first (x code from plate y), then flip the x code
    assert sw.to_units((10, 3)).tolist() == [round(32768 - 3 * upm), round(32768 + 10 * upm)]


@pytest.mark.parametrize("seed", range(6))
def test_round_trip_within_one_lsb(seed):
    rng = np.random.default_rng(seed)
    geom = TwoMirrorGeometry(rng.uniform(180, 260), rng.uniform(5, 15))
    cal = GalvoCalibration(
        units_per_mm=(rng.uniform(500, 560), rng.uniform(500, 560)),
        center=(rng.uniform(32000, 33500), rng.uniform(32000, 33500)),
        rotation_deg=rng.uniform(-3, 3),
        flip_x=bool(seed & 1),
        flip_y=bool(seed & 2),
        swap_xy=bool(seed & 4),
        grid=geom.card_grid(17, 100) if seed % 2 else None,
    )
    pts = rng.uniform(-47.5, 47.5, size=(500, 2))
    back = cal.from_units(cal.to_units(pts))
    assert np.abs(back - pts).max() < 1.0 / min(cal.units_per_mm)  # rounding to a code is the only loss


def test_grid_inverse_is_exact_at_nodes():
    geom = TwoMirrorGeometry()
    grid = geom.card_grid(9, 100)
    cal = GalvoCalibration(grid=grid)
    s = np.linspace(-50, 50, 9)
    nodes = np.stack(np.meshgrid(s, s, indexing="xy"), axis=-1)[2:-2, 2:-2].reshape(-1, 2)  # inside the field
    landed = geom.landing(nodes)
    assert np.abs(cal.corrected_mm(landed) - nodes).max() < 1e-7


def _landing_error(geom, cal, targets, rounded=True):
    codes = cal.to_units(targets) if rounded else cal.to_units_float(targets)
    aimed = (codes - np.array(cal.center)) / np.array(cal.units_per_mm)
    return np.hypot(*(geom.landing(aimed) - targets).T)


def _field_targets(seed=7):
    s = np.linspace(-47.5, 47.5, 41)
    grid = np.stack(np.meshgrid(s, s), axis=-1).reshape(-1, 2)
    return np.r_[grid, np.random.default_rng(seed).uniform(-47.5, 47.5, (3000, 2))]


def test_pincushion_correction_below_one_lsb():
    """Bilinear correction from a dense grid lands every point within about 1 LSB (1.83 um) of its target."""
    geom = TwoMirrorGeometry(220.0, 10.0)
    targets = _field_targets()
    cal65 = GalvoCalibration(grid=geom.card_grid(65, 100))
    assert _landing_error(geom, cal65, targets, rounded=False).max() < LSB_MM  # interpolation alone
    rounded = _landing_error(geom, cal65, targets)
    assert rounded.max() < 1.5 * LSB_MM and np.sqrt((rounded**2).mean()) < 0.6 * LSB_MM  # plus code rounding
    cal129 = GalvoCalibration(grid=geom.card_grid(129, 100))
    assert _landing_error(geom, cal129, targets).max() < LSB_MM
    # without the grid the same scanner is off by more than a millimetre in the corners: the test means something
    raw = np.hypot(*(geom.landing(targets) - targets).T)
    assert raw.max() > 1.0


def test_coarse_card_grid_error_is_reported_not_hidden():
    """Bilinear error falls with the square of the node spacing. With this geometry a 9 x 9 card grid leaves about
    65 um between nodes and 33 x 33 about 4 um: far under a 0.3 mm spot, but not 1 LSB. Documented in galvo.py."""
    geom = TwoMirrorGeometry()
    targets = _field_targets(3)
    e9 = _landing_error(geom, GalvoCalibration(grid=geom.card_grid(9, 100)), targets).max()
    e33 = _landing_error(geom, GalvoCalibration(grid=geom.card_grid(33, 100)), targets).max()
    assert 0.03 < e9 < 0.1 and 2 * LSB_MM < e33 < 0.006
    assert e9 / e33 > 10  # about (32 / 8) ** 2 = 16


def test_grid_too_strong_to_invert_is_refused():
    s = np.linspace(-50, 50, 5)
    nodes = np.stack(np.meshgrid(s, s), axis=-1)
    cal = GalvoCalibration(grid=CorrectionGrid(100, 1.5 * nodes))  # error grows faster than the point: no inverse
    with pytest.raises(ScanError, match="invert"):
        cal.to_units((20, 20))


def test_two_mirror_model_matches_published_inverse():
    """aim() is the hackernoon formula x_angle = atan(x / (sqrt(d^2 + y^2) + e)); landing() undoes it."""
    g = TwoMirrorGeometry(220, 10)
    t = np.array([[30.0, -40.0], [-47.5, 47.5], [0.0, 0.0]])
    ang_x = np.arctan(t[:, 0] / (np.sqrt(220**2 + t[:, 1] ** 2) + 10))
    assert np.allclose(g.aim(t)[:, 0], ang_x * 230)
    assert np.allclose(g.landing(g.aim(t)), t, atol=1e-9)


# ---------------------------------------------------------------------------------------------------------------------
# planning


DELAYS = Delays(laser_on_us=100, laser_off_us=150, jump_us=300, corner_us=0, mark_us=50)


def test_single_line_matches_hand_calculation():
    """(-5,0) -> (5,0) at 1000 mm/s, jumps at 2000 mm/s, delays on 100 / off 150 / jump 300 / mark 50 us."""
    cal = GalvoCalibration()
    segs = plan_layer(layer(run([[-5, 0], [5, 0]], power=5.0)), cal, DELAYS, HZ, 10.0, laser_on=True)
    a, b = cal.to_units((-5, 0)), cal.to_units((5, 0))
    kinds = [(s.kind, s.ticks, s.power) for s in segs]
    assert kinds == [
        (JUMP, 250, 0),  # 5 mm at 2000 mm/s = 2.5 ms
        (DWELL, 30, 0),  # jump delay 300 us
        (JUMP, 10, 0),  # first 100 us of the mark motion: laser on delay, laser off
        (MARK, 990, 500),  # the rest of the 10 ms line at 5 W of 10 W = 500 permille
        (MARK, 15, 500),  # laser off delay: hold at the end with the laser still on
        (DWELL, 5, 0),  # mark delay
        (JUMP, 250, 0),  # back to the park point
        (DWELL, 30, 0),
    ]
    assert (segs[0].x, segs[0].y) == tuple(a) and (segs[3].x, segs[3].y) == tuple(b)
    assert (segs[4].x, segs[4].y) == tuple(b)  # a hold: same codes
    assert (segs[-1].x, segs[-1].y) == (CENTER_CODE, CENTER_CODE)
    assert layer_ticks(segs) == 1580 and layer_seconds(segs) == pytest.approx(0.0158)
    x, y, laser = expand_segments(segs)
    on = np.flatnonzero(laser)
    assert on.size == 1005  # [100 us, 10 ms + 150 us) of the run
    assert on[0] == 250 + 30 + 10 and on[-1] == 250 + 30 + 1000 + 15 - 1


def test_laser_off_job_has_zero_power_and_same_timing():
    lay = random_layer(np.random.default_rng(1))
    cal = GalvoCalibration()
    on = plan_layer(lay, cal, DELAYS, HZ, 10.0, laser_on=True)
    off = plan_layer(lay, cal, DELAYS, HZ, 10.0)  # default: laser off
    assert all(s.power == 0 for s in off)
    assert [(s.kind, s.x, s.y, s.ticks) for s in on] == [(s.kind, s.x, s.y, s.ticks) for s in off]
    assert any(s.power for s in on)


@pytest.mark.parametrize("seed", range(10))
def test_laser_never_planned_on_jump_or_dwell(seed):
    rng = np.random.default_rng(seed)
    d = Delays(*rng.uniform(0, 400, 5))
    segs = plan_layer(random_layer(rng), GalvoCalibration(), d, HZ, 10.0, laser_on=True)
    assert all(s.ticks >= 1 for s in segs)
    assert all(s.power == 0 for s in segs if s.kind != MARK)
    assert all(0 <= s.power <= 1000 for s in segs)
    assert segs[0].kind == JUMP
    for prev, s in zip(segs, segs[1:]):  # the board's load checks would accept it
        if s.kind == DWELL:
            assert (s.x, s.y) == (prev.x, prev.y)
        assert max(abs(s.x - prev.x), abs(s.y - prev.y)) <= MAX_STEP_PER_TICK * s.ticks


def test_corner_holds_scale_with_turn_angle():
    cal = GalvoCalibration()
    d = Delays(corner_us=200)  # 20 ticks for a full reversal
    square = plan_layer(layer(run([[0, 0], [5, 0], [5, 5]])), cal, d, HZ, 10.0, laser_on=True, park=False)
    holds = [s for s in square if s.kind == MARK and s.ticks == 10]
    assert len(holds) == 1 and (holds[0].x, holds[0].y) == tuple(cal.to_units((5, 0)))  # 90 deg -> 10 ticks
    straight = plan_layer(layer(run([[0, 0], [5, 0], [9, 0]])), cal, d, HZ, 10.0, laser_on=True, park=False)
    assert [s.kind for s in straight] == [JUMP, MARK, MARK]  # no hold on a straight-through vertex
    assert straight[0].ticks == 1 and (straight[0].x, straight[0].y) == (CENTER_CODE, CENTER_CODE)  # zero-length
    back = plan_layer(layer(run([[0, 0], [5, 0], [1, 0]])), cal, d, HZ, 10.0, laser_on=True, park=False)
    assert [s.ticks for s in back if s.kind == MARK and s.x == back[1].x][-1] == 20  # reversal


def test_run_shorter_than_laser_on_delay():
    cal = GalvoCalibration()
    # 0.05 mm at 1000 mm/s = 5 ticks of motion; laser on after 10, off delay 15: on only during the end hold
    segs = plan_layer(
        layer(run([[0, 0], [0.05, 0]])), cal, Delays(100, 150, 0, 0, 0), HZ, 10.0, laser_on=True, park=False
    )
    assert [(s.kind, s.ticks) for s in segs] == [(JUMP, 1), (JUMP, 5), (DWELL, 5), (MARK, 10)]
    # laser on delay past the end of the off delay: the laser never comes on
    segs = plan_layer(
        layer(run([[0, 0], [0.05, 0]])), cal, Delays(300, 150, 0, 0, 0), HZ, 10.0, laser_on=True, park=False
    )
    assert all(s.power == 0 for s in segs)


@pytest.mark.parametrize("seed", range(5))
def test_mark_time_follows_speed(seed):
    rng = np.random.default_rng(seed)
    lay = random_layer(rng)
    segs = plan_layer(lay, GalvoCalibration(), Delays(), HZ, 10.0, laser_on=True)
    marked = sum(s.ticks for s in segs if s.kind == MARK)
    expect = sum(np.hypot(*np.diff(r.points, axis=0).T).sum() / r.speed * HZ for r in lay.runs)
    assert abs(marked - expect) <= len(lay.runs) * 4 + 1  # cumulative rounding: within a tick per vertex


def test_run_order_and_points_are_kept():
    rng = np.random.default_rng(4)
    lay = random_layer(rng, n_runs=12)
    cal = GalvoCalibration()
    segs = plan_layer(lay, cal, Delays(), HZ, 10.0, laser_on=True)
    ends = [(s.x, s.y) for s in segs if s.kind == MARK]
    want = [tuple(cal.to_units(p)) for r in lay.runs for p in r.points[1:]]
    assert ends == want


def test_corrected_lines_stay_straight_on_the_powder():
    """With pincushion correction, long marks are split so every tick lands within ~1 LSB of the straight line."""
    geom = TwoMirrorGeometry()
    cal = GalvoCalibration(grid=geom.card_grid(33, 100))
    a, b = np.array([45.0, -45.0]), np.array([45.0, 45.0])  # right edge: x' depends on y, so it bows most
    segs = plan_layer(layer(run([a, b])), cal, Delays(), HZ, 10.0, laser_on=True, park=False, start_mm=tuple(a))
    x, y, laser = expand_segments(segs, tuple(cal.to_units(a)))
    pts = np.stack([x[laser > 0], y[laser > 0]], axis=-1)
    landed = geom.landing((pts - np.array(cal.center)) / np.array(cal.units_per_mm))
    off_line = np.abs(landed[:, 0] - 45.0)
    assert off_line.max() < 2.5 * LSB_MM
    assert sum(s.kind == MARK for s in segs) > 4  # it really had to split the line
    unsplit = plan_layer(
        layer(run([a, b])), cal, Delays(), HZ, 10.0, laser_on=True, park=False, start_mm=tuple(a), tol_units=1e9
    )
    x, y, laser = expand_segments(unsplit, tuple(cal.to_units(a)))
    pts = np.stack([x[laser > 0], y[laser > 0]], axis=-1)
    landed = geom.landing((pts - np.array(cal.center)) / np.array(cal.units_per_mm))
    assert np.abs(landed[:, 0] - 45.0).max() > 0.1  # the chord bows by over 0.1 mm without splitting


def test_planner_refusals():
    cal = GalvoCalibration()
    ok = run([[0, 0], [1, 0]])
    with pytest.raises(ScanError, match="more than"):
        plan_layer(layer(run([[0, 0], [1, 0]], power=11)), cal, DELAYS, HZ, 10.0, laser_on=True)
    with pytest.raises(ScanError, match="outside"):
        plan_layer(layer(run([[0, 0], [48, 0]])), cal, DELAYS, HZ, 10.0)
    with pytest.raises(ScanError, match="speeds"):
        plan_layer(layer(run([[0, 0], [1, 0]], speed=0)), cal, DELAYS, HZ, 10.0)
    with pytest.raises(ScanError, match="delays"):
        plan_layer(layer(ok), cal, Delays(laser_on_us=-10), HZ, 10.0)
    with pytest.raises(ScanError, match="nothing"):
        plan_layer(layer(), cal, DELAYS, HZ, 10.0)
    with pytest.raises(ScanError, match="nothing"):
        plan_layer(layer(run([[1, 1], [1, 1]])), cal, DELAYS, HZ, 10.0)
    with pytest.raises(ScanError, match="step limit"):
        plan_layer(layer(run([[0, 0], [20, 0]], speed=20_000)), cal, DELAYS, HZ, 10.0)


def test_fast_jumps_are_slowed_to_the_step_limit():
    cal = GalvoCalibration()
    segs = plan_layer(layer(run([[-40, 0], [-39, 0]], jump=1e7)), cal, Delays(), HZ, 10.0, park=False)
    dx = abs(segs[0].x - CENTER_CODE)
    assert segs[0].kind == JUMP and segs[0].ticks == math.ceil(dx / MAX_STEP_PER_TICK)


def test_dwell_limit_check():
    """The end hold counts together with the approach to it: the board's guard counts time near a point."""
    cal = GalvoCalibration()
    lay = layer(run([[0, 0], [5, 0]]))  # 1000 mm/s: 5.46 codes a tick, so 3 ticks get clear of 16 codes
    segs = plan_layer(lay, cal, Delays(laser_off_us=510), HZ, 10.0, laser_on=True)
    assert longest_still_on(segs) == 51  # the hold alone, as the old guard counted it
    approach = dwell_peak(segs) - 51
    assert 1 <= approach <= 3
    ok_us = (50 - approach) * 10
    plan_layer(lay, cal, Delays(laser_off_us=ok_us), HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
    with pytest.raises(ScanError, match="dwell"):
        plan_layer(lay, cal, Delays(laser_off_us=ok_us + 10), HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
    segs = plan_layer(lay, cal, Delays(laser_off_us=ok_us), HZ, 10.0, laser_on=True)
    assert dwell_peak(segs) == 50
    assert dwell_peak(plan_layer(lay, cal, Delays(laser_off_us=ok_us + 10), HZ, 10.0, laser_on=True)) == 51


@pytest.mark.parametrize("seed", range(6))
def test_expand_matches_reference_board(seed):
    rng = np.random.default_rng(seed + 100)
    cal = GalvoCalibration(grid=TwoMirrorGeometry().card_grid(17, 100), rotation_deg=rng.uniform(-2, 2))
    segs = plan_layer(random_layer(rng, 6), cal, Delays(*rng.uniform(0, 300, 5)), HZ, 10.0, laser_on=True)
    ex = expand_segments(segs)
    got = armed_run(segs)
    for a, b in zip(ex, got):
        assert np.array_equal(a, b)


def test_layer_crc_and_messages():
    segs = [Segment(JUMP, 100, 200, 30, 0), Segment(MARK, 130, 200, 10, 999), Segment(DWELL, 130, 200, 1, 0)]
    raw = b"".join(struct.pack("<BHHIH", s.kind, s.x, s.y, s.ticks, s.power) for s in segs)
    assert layer_crc(segs) == zlib.crc32(raw)
    assert layer_crc(segs) != layer_crc([*segs[:2], Segment(DWELL, 130, 200, 2, 0)])
    msgs = layer_messages(7, segs)
    assert msgs[0] == ("layer_begin", {"layer": 7, "segments": 3, "crc": layer_crc(segs)})
    assert msgs[-1] == ("layer_commit", {"layer": 7})
    for name, p in msgs:  # every value fits its protocol type
        assert SCAN.decode(SCAN.encode(name, **p)) == [(name, p)]
    assert ScanConfig().message()[1]["watchdog_ticks"] == 25_000
    with pytest.raises(ScanError):
        ScanConfig(max_power=1001).message()


def test_plan_park_is_slow_enough_from_anywhere():
    segs = plan_park(GalvoCalibration(), DELAYS)
    assert segs[0].kind == JUMP and (segs[0].x, segs[0].y) == (CENTER_CODE, CENTER_CODE)
    assert segs[0].ticks * MAX_STEP_PER_TICK >= 65535
    assert segs[1] == Segment(DWELL, CENTER_CODE, CENTER_CODE, 30, 0)


def test_delays_from_machine_profile_laser():
    laser = SimpleNamespace(laser_on_delay=120, laser_off_delay=80, jump_delay=400, corner_delay=60)
    d = Delays.from_laser(laser)
    assert d.ticks(HZ) == (12, 8, 40, 6, 0)
    assert Delays(laser_on_us=14.9).ticks(HZ)[0] == 1 and Delays(laser_on_us=15).ticks(HZ)[0] == 2  # nearest tick
