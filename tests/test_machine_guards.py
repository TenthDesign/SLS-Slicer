"""The scan board's guards and the link restart: dwell guard, scan_config limits, Link.restart (SYNC handshake).

Simulated only, like the rest of tests/test_machine_*. The Python model (scanmcu) and the C core (firmware/scan) are
compared tick for tick on every guard scenario here; the planner (galvo.dwell_peak / plan_layer) is compared with
the model both ways on random plans. None of it says anything about real mirrors, a real laser or a real USB line.
"""

from __future__ import annotations

import math
import random
import re
import types

import numpy as np
import pytest
from test_machine_protocol import Pipe, random_message
from test_machine_scanfw import FW, Script, _compile, assert_same, run_c, run_model

from xeroform.machine import scanmcu as sm
from xeroform.machine.commands import MOTION, SCAN
from xeroform.machine.galvo import (
    CENTER_CODE,
    DEFAULT_UNITS_PER_MM,
    DWELL_LIMIT_MAX_TICKS,
    DWELL_LIMIT_MIN_TICKS,
    DWELL_MOVE_DEFAULT,
    DWELL_MOVE_MAX,
    DWELL_MOVE_MIN,
    JUMP,
    MARK,
    WATCHDOG_MAX_TICKS,
    WATCHDOG_MIN_TICKS,
    Delays,
    GalvoCalibration,
    ScanConfig,
    ScanError,
    Segment,
    TwoMirrorGeometry,
    dwell_peak,
    layer_messages,
    layer_ticks,
    longest_still_on,
    plan_layer,
)
from xeroform.machine.protocol import (
    CONTROL,
    CONTROL_SYNC,
    CONTROL_SYNC_ACK,
    Command,
    Deframer,
    Dictionary,
    Link,
    ProtocolError,
    frame,
)

HZ = 100_000
C = CENTER_CODE


def cfg_msg(max_power=1000, watchdog=400, dwell=50, move=DWELL_MOVE_DEFAULT):
    return ("scan_config", {"max_power": max_power, "watchdog_ticks": watchdog, "dwell_limit_ticks": dwell,
                            "dwell_move": move})  # fmt: skip


def run(points, power=5.0, speed=1000.0, jump=2000.0):
    return types.SimpleNamespace(points=np.asarray(points, dtype=float), power=power, speed=speed, jump=jump)


def layer(*runs):
    return types.SimpleNamespace(number=1, z=0.1, runs=list(runs))


def guard_script(segs, *, dwell=50, move=DWELL_MOVE_DEFAULT, start=10, extra=60) -> Script:
    """Load ``segs``, arm, start at ``start``, heartbeats throughout."""
    total = layer_ticks(segs) + start + extra
    s = Script(total).inputs(0, True, True).send(0, cfg_msg(dwell=dwell, move=move), *layer_messages(1, segs))
    s.send(1, ("arm", {"layer": 1}), ("layer_start", {"layer": 1, "clock": start}))
    return s.heartbeats(0, total, 150)


def model_run(segs, *, dwell=50, move=DWELL_MOVE_DEFAULT, start=(C, C)):
    """Run segments armed on the model (heartbeats fed); returns (controller, laser array, highest dwell count)."""
    c = sm.ScanController()
    c.x, c.y = start
    c.set_inputs(True, True)
    c.handle(*ScanConfig(1000, WATCHDOG_MAX_TICKS, dwell, move).message())
    for name, p in layer_messages(1, segs):
        c.handle(name, p)
    c.handle("arm", {"layer": 1})
    c.handle("layer_start", {"layer": 1, "clock": 0})
    laser, peak, total = [], 0, layer_ticks(segs) + 2
    while len(laser) < total and (c.state == sm.RUNNING or c.start_pending):
        c.handle("heartbeat", {"clock": c.clock})  # the watchdog is at most 1 s: feed it like the host does
        for _ in range(min(total - len(laser), 50_000)):
            laser.append(c.tick()[2])
            peak = max(peak, c.still)
            if c.state != sm.RUNNING and not c.start_pending:
                break
    return c, np.array(laser), peak


def tripped(c) -> bool:
    return any(n == "fault" and p["code"] == sm.FAULT_DWELL for _, n, p in c.outbox)


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    out = tmp_path_factory.mktemp("guards") / "host_harness"
    proc = _compile(out)
    assert proc.returncode == 0, proc.stderr
    return out


@pytest.fixture(scope="module")
def harness_san(tmp_path_factory):
    out = tmp_path_factory.mktemp("guardsan") / "host_harness"
    proc = _compile(out, ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
    if proc.returncode != 0:
        pytest.skip(f"this gcc can't build with sanitizers: {proc.stderr[:200]}")
    return out


# ---------------------------------------------------------------------------------------------------------------------
# dwell guard: what it catches (model and C, tick for tick)


def dither(offsets, n=400, ticks=1, power=1000):
    """JUMP to the centre, then 1-tick (or ``ticks``-tick) MARKs cycling through ``offsets`` (dx, dy) codes."""
    segs = [Segment(JUMP, C, C, 10, 0)]
    for i in range(n):
        dx, dy = offsets[i % len(offsets)]
        segs.append(Segment(MARK, C + dx, C + dy, ticks, power))
    return segs


# name -> (segments, lit ticks before the trip). Confined patterns get exactly the limit. A step back and forth gets the
# limit plus the ticks before its first step: until it comes back, a first step looks like progress.
CAUGHT = {
    "one_code": (dither([(1, 0), (0, 0)]), 50),
    "under_move": (dither([(DWELL_MOVE_DEFAULT - 1, 0), (0, 0)], ticks=2), 50),
    "diagonal_under_move": (dither([(11, 11), (0, 0)]), 50),  # 15.6 codes apart: under 16 in a straight line
    "square_small": (dither([(5, 0), (5, 5), (0, 5), (0, 0)]), 50),
    "crawl": ([Segment(JUMP, C, C, 10, 0), Segment(MARK, C + 15, C, 400, 900)], 50),  # 15 codes in 4 ms: too slow
    "two_points_move_apart": (dither([(DWELL_MOVE_DEFAULT, 0), (0, 0)]), 51),
    "two_points_far_apart": (dither([(60, 0), (0, 0)]), 51),
    "two_points_held": (dither([(40, 0)] * 4 + [(0, 0)] * 4), 54),  # a square wave: 4 ticks at each end
}


@pytest.mark.parametrize("name", sorted(CAUGHT))
def test_the_guard_catches_a_spot_that_does_not_really_move(name, harness, tmp_path):
    segs, lit_ticks = CAUGHT[name]
    s = guard_script(segs)
    r = run_model(s)
    lit = np.flatnonzero(r.laser)
    assert len(lit) == lit_ticks and r.faults() == [sm.FAULT_DWELL]
    assert r.names("fault")[0][0] == lit[-1] + 1  # dark from the trip tick on
    assert not r.laser[lit[-1] + 1 :].any() and r.summary["state"] == sm.ABORTED
    assert dwell_peak(segs, cap=50) == 51  # the planner sees the same trip
    assert_same(r, run_c(harness, s, tmp_path))


@pytest.mark.parametrize(
    "segs,peak",
    [
        (dither([(20, 0), (10, 17), (0, 0)]), 1),  # a ring of three points 20 codes apart
        (dither([(40, 0), (0, 0)], n=60, ticks=7), 8),  # a sweep back and forth over 40 codes, 7 ticks each way
    ],
)
def test_the_known_gap(segs, peak, harness, tmp_path):
    """Documented limit: a spot that keeps reaching places dwell_move from the last two anchors looks like progress
    to a position guard. Pinned so that a stronger guard updates the docs too."""
    s = guard_script(segs)
    r = run_model(s)
    assert r.faults() == [] and r.summary["state"] == sm.DONE and dwell_peak(segs) == peak
    assert_same(r, run_c(harness, s, tmp_path))


def test_a_plain_hold_keeps_its_old_boundary():
    """A still laser-on hold after the laser was off: a hold of the limit passes, one tick more trips (as before)."""
    for hold, trip in ((50, False), (51, True)):
        segs = [Segment(JUMP, 33000, 33000, 20, 0), Segment(MARK, 33000, 33000, hold, 500)]
        c, laser, peak = model_run(segs)
        assert tripped(c) is trip and int((laser > 0).sum()) == 50
        assert dwell_peak(segs, cap=50) == hold and longest_still_on(segs) == hold


def test_the_approach_to_a_hold_counts():
    """A slow mark into a hold: the ticks spent arriving near the end point count with the hold."""
    segs = [Segment(JUMP, C, C, 10, 0), Segment(MARK, C + 40, C, 40, 500), Segment(MARK, C + 40, C, 30, 500)]
    c, _, peak = model_run(segs)  # 1 code a tick: anchors at +1, +17, +33; +33..+40 is 8 ticks, then 30 still
    assert not tripped(c) and peak == dwell_peak(segs) == 8 + 30
    c, _, _ = model_run(segs, dwell=37)
    assert tripped(c) and dwell_peak(segs, cap=37) == 38


def test_turning_back_counts_as_one_place():
    """A hairpin: out 30 codes and straight back. Anchors at +2 and +18; coming back to +2 is near the anchor
    before, so the count goes on instead of starting again: 22 ticks counted, not 15."""
    out = [Segment(JUMP, C, C, 10, 0), Segment(MARK, C + 30, C, 15, 500), Segment(MARK, C, C, 15, 500)]
    c, _, peak = model_run(out)
    assert not tripped(c) and peak == dwell_peak(out) == 22
    c, _, _ = model_run(out, dwell=21)
    assert tripped(c)


# ---------------------------------------------------------------------------------------------------------------------
# the planner and the board agree, both ways


def random_guard_layer(rng):
    """Small layers with slow and fast marks, long holds, sharp bends and grids: the guard's hard cases."""
    geom = TwoMirrorGeometry(rng.uniform(200, 240), rng.uniform(5, 15))
    grid = geom.card_grid(17, 100) if rng.random() < 0.5 else None
    cal = GalvoCalibration(grid=grid, rotation_deg=rng.uniform(-3, 3))
    runs = []
    for _ in range(int(rng.integers(1, 5))):
        k = int(rng.integers(2, 6))
        c = rng.uniform(-30, 30, 2)
        kind = int(rng.integers(3))  # slow marks stay small, so the per-tick model stays quick
        speed = float([rng.uniform(5, 60), rng.uniform(60, 400), rng.uniform(400, 3000)][kind])
        size = float(rng.choice([[0.05, 0.2], [0.05, 0.3, 2.0], [0.3, 2.0, 8.0]][kind]))
        pts = c + rng.uniform(-size, size, (k, 2))
        if rng.random() < 0.3:  # a hairpin
            pts = np.vstack([pts[:1], pts[1:2], pts[:1] + rng.uniform(-0.01, 0.01, 2)])
        runs.append(run(pts, rng.uniform(0.5, 10), speed, rng.uniform(1500, 3000)))
    delays = Delays(*rng.uniform(0, 400, 4), rng.uniform(0, 60))
    return layer(*runs), cal, delays


@pytest.mark.parametrize("seed", range(60))
def test_dwell_peak_is_exactly_the_boards_count(seed):
    rng = np.random.default_rng(seed + 500)
    lay, cal, delays = random_guard_layer(rng)
    move = int(rng.choice([DWELL_MOVE_MIN, DWELL_MOVE_DEFAULT, 40]))
    segs = plan_layer(lay, cal, delays, HZ, 10.0, laser_on=True)
    c, _, peak = model_run(segs, dwell=DWELL_LIMIT_MAX_TICKS, move=move)
    if tripped(c):
        assert dwell_peak(segs, dwell_move=move) == DWELL_LIMIT_MAX_TICKS + 1
    else:
        assert dwell_peak(segs, dwell_move=move) == peak
    limit = int(rng.integers(5, 120))
    c, _, _ = model_run(segs, dwell=limit, move=move)
    trips = dwell_peak(segs, dwell_move=move, cap=limit) > limit
    assert tripped(c) == trips
    try:
        plan_layer(lay, cal, delays, HZ, 10.0, laser_on=True, dwell_limit_ticks=limit, dwell_move=move)
        assert not trips
    except ScanError as e:
        assert trips and "dwell" in str(e)


def test_the_random_planner_cases_cover_both_outcomes():
    seen = {"trips": 0, "passes": 0}
    for seed in range(60):
        rng = np.random.default_rng(seed + 500)
        lay, cal, delays = random_guard_layer(rng)
        segs = plan_layer(lay, cal, delays, HZ, 10.0, laser_on=True)
        seen["trips" if dwell_peak(segs, cap=50) > 50 else "passes"] += 1
    assert min(seen.values()) >= 10, seen


@pytest.mark.parametrize("seed", range(12))
def test_c_counts_the_same_on_random_guard_layers(harness, tmp_path, seed):
    rng = np.random.default_rng(seed + 900)
    lay, cal, delays = random_guard_layer(rng)
    segs = plan_layer(lay, cal, delays, HZ, 10.0, laser_on=True)
    if layer_ticks(segs) > 60_000:
        segs = segs[: max(2, len(segs) // 4)]
    move = int(rng.choice([DWELL_MOVE_MIN, DWELL_MOVE_DEFAULT, 40]))
    s = guard_script(segs, dwell=int(rng.integers(5, 120)), move=move)
    assert_same(run_model(s), run_c(harness, s, tmp_path))


# ---------------------------------------------------------------------------------------------------------------------
# legitimate plans still pass: the slowest allowed speed, holds, corners, the slicer's defaults


@pytest.mark.parametrize("angle", [0, 17, 45, 90, 133, 180, 270])
@pytest.mark.parametrize("end_hold", [0, 20, 40])
def test_the_slowest_allowed_straight_mark_passes(angle, end_hold):
    cfg = ScanConfig()
    v = cfg.slowest_mark_mm_s(end_hold_ticks=end_hold) * 1.01
    a = math.radians(angle)
    pts = [[-10 * math.cos(a), -10 * math.sin(a)], [10 * math.cos(a), 10 * math.sin(a)]]
    lay = layer(run(pts, 8.0, v))
    d = Delays(laser_on_us=120, laser_off_us=end_hold * 10, jump_us=200)
    segs = plan_layer(lay, GalvoCalibration(), d, HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
    c, laser, peak = model_run(segs)
    assert not tripped(c) and c.state == sm.DONE and peak <= 50 and laser.any()
    slow = (DWELL_MOVE_DEFAULT - 2) / 51 * HZ / DEFAULT_UNITS_PER_MM  # under 16 codes in any 51 ticks: always trips
    with pytest.raises(ScanError, match="dwell"):
        plan_layer(layer(run(pts, 8.0, slow)), GalvoCalibration(), d, HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
    c, _, _ = model_run(plan_layer(layer(run(pts, 8.0, slow)), GalvoCalibration(), d, HZ, 10.0, laser_on=True))
    assert tripped(c)


@pytest.mark.parametrize("corner_us", [0, 100, 200])
def test_square_with_corner_holds_at_the_slowest_allowed_speed(corner_us):
    cfg = ScanConfig()
    h = round(corner_us / 10)
    v = cfg.slowest_mark_mm_s(end_hold_ticks=15, corner_hold_ticks=h // 2) * 1.01  # 90 degree bends: half the delay
    sq = [[-5, -5], [5, -5], [5, 5], [-5, 5], [-5, -5]]
    d = Delays(laser_on_us=50, laser_off_us=150, jump_us=100, corner_us=corner_us)
    segs = plan_layer(layer(run(sq, 6.0, v)), GalvoCalibration(), d, HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
    c, _, peak = model_run(segs)
    assert not tripped(c) and c.state == sm.DONE and peak <= 50


def test_slowest_speed_numbers_and_refusals():
    cfg = ScanConfig()
    v = cfg.slowest_mark_mm_s()
    assert v == pytest.approx((16 + 2) / 50 * HZ / DEFAULT_UNITS_PER_MM)  # about 66 mm/s
    assert 60 < v < 70
    assert cfg.slowest_mark_mm_s(end_hold_ticks=25) == pytest.approx(2 * v)
    assert ScanConfig(dwell_limit_ticks=DWELL_LIMIT_MAX_TICKS).slowest_mark_mm_s() < 4
    with pytest.raises(ScanError):
        cfg.slowest_mark_mm_s(end_hold_ticks=50)
    with pytest.raises(ScanError):
        cfg.slowest_mark_mm_s(corner_hold_ticks=49)


def test_the_slicers_default_speeds_pass_with_card_test_sized_delays():
    """Contour 400 mm/s and hatch 500 mm/s (xeroform.config defaults) with delays of a few hundred us and bends of
    every angle, on a distorted field: the default guard never refuses them."""
    rng = np.random.default_rng(3)
    cal = GalvoCalibration(grid=TwoMirrorGeometry().card_grid(33, 100))
    for _ in range(10):
        ang = np.sort(rng.uniform(0, 2 * np.pi, int(rng.integers(3, 9))))
        r = rng.uniform(0.5, 20)
        poly = np.c_[np.cos(ang), np.sin(ang)] * r + rng.uniform(-20, 20, 2)
        contour = run(np.vstack([poly, poly[:1]]), 4.0, 400.0)
        hatch = [run([[-r, y], [r, y]], 5.0, 500.0) for y in np.arange(-r, r, 0.1)[:20]]
        lay = layer(contour, *hatch)
        d = Delays(laser_on_us=150, laser_off_us=200, jump_us=300, corner_us=150)
        segs = plan_layer(lay, cal, d, HZ, 10.0, laser_on=True, dwell_limit_ticks=50)
        c, _, peak = model_run(segs)
        assert not tripped(c) and c.state == sm.DONE and peak <= 50


# ---------------------------------------------------------------------------------------------------------------------
# scan_config limits


LIMITS = [
    ("watchdog_ticks", WATCHDOG_MIN_TICKS, WATCHDOG_MAX_TICKS),
    ("dwell_limit_ticks", DWELL_LIMIT_MIN_TICKS, DWELL_LIMIT_MAX_TICKS),
    ("dwell_move", DWELL_MOVE_MIN, DWELL_MOVE_MAX),
]
TOP = {"watchdog_ticks": 2**32 - 1, "dwell_limit_ticks": 2**32 - 1, "dwell_move": 2**16 - 1}


def _cfg_params(**over):
    p = cfg_msg()[1]
    p.update(over)
    return p


@pytest.mark.parametrize("name,lo,hi", LIMITS)
def test_scan_config_limits_are_enforced_by_the_board(name, lo, hi, harness, tmp_path):
    good = [lo, hi]
    bad = [v for v in (0, lo - 1, hi + 1, TOP[name]) if v >= 0 and v != lo]
    for v in good + bad:
        b = sm.ScanController()
        b.handle("scan_config", _cfg_params(**{name: v}))
        faults = [p["code"] for _, n, p in b.outbox if n == "fault"]
        assert (faults == []) == (v in good), (name, v)
        assert b.configured == (v in good)
    # C: the same, each followed by an arm that only a configured board takes
    s = Script(20).inputs(0, True, True)
    for i, v in enumerate(good + bad):
        s.send(i, ("scan_config", _cfg_params(**{name: v})), ("layer_begin", {"layer": 1, "segments": 1, "crc": 0}))
    assert_same(run_model(s), run_c(harness, s, tmp_path))


def test_a_refused_config_keeps_the_values_the_board_had():
    b = sm.ScanController()
    b.handle(*cfg_msg(max_power=700, watchdog=500, dwell=40, move=20))
    b.handle("scan_config", _cfg_params(watchdog_ticks=2**32 - 1, dwell_limit_ticks=40))
    assert (b.max_power, b.watchdog_ticks, b.dwell_limit, b.dwell_move) == (700, 500, 40, 20) and b.configured
    assert [p["code"] for _, n, p in b.outbox if n == "fault"] == [sm.REFUSE_CONFIG]


def test_a_latched_fault_is_not_cleared_by_a_refused_config():
    b = sm.ScanController()
    b.handle(*cfg_msg())
    b._fault(sm.FAULT_WATCHDOG)
    b.handle("scan_config", _cfg_params(watchdog_ticks=10**9))
    assert b.latched == sm.FAULT_WATCHDOG
    b.handle(*cfg_msg())
    assert b.latched == 0


def test_the_host_refuses_to_send_what_the_board_would_refuse():
    for name, lo, hi in LIMITS:
        ScanConfig(**{name: lo}).message()
        ScanConfig(**{name: hi}).message()
        for v in (lo - 1, hi + 1):
            with pytest.raises(ScanError):
                ScanConfig(**{name: v}).message()
    assert ScanConfig().message()[1]["dwell_move"] == DWELL_MOVE_DEFAULT


def test_the_c_limits_match_python():
    text = (FW / "scan_core.h").read_text()
    d = {m[1]: int(m[2]) for m in re.finditer(r"#define\s+(\w+)\s+(\d+)u?\b", text)}
    assert d["SCAN_WATCHDOG_MIN_TICKS"] == WATCHDOG_MIN_TICKS and d["SCAN_WATCHDOG_MAX_TICKS"] == WATCHDOG_MAX_TICKS
    assert d["SCAN_DWELL_LIMIT_MIN_TICKS"] == DWELL_LIMIT_MIN_TICKS
    assert d["SCAN_DWELL_LIMIT_MAX_TICKS"] == DWELL_LIMIT_MAX_TICKS
    assert d["SCAN_DWELL_MOVE_MIN"] == DWELL_MOVE_MIN and d["SCAN_DWELL_MOVE_MAX"] == DWELL_MOVE_MAX
    link = (FW / "scan_link.h").read_text()
    d = {m[1]: int(m[2], 0) for m in re.finditer(r"#define\s+(SCAN_LINK_\w+)\s+(0x[0-9a-f]+|\d+)u?\b", link)}
    assert (d["SCAN_LINK_CONTROL"], d["SCAN_LINK_SYNC"], d["SCAN_LINK_SYNC_ACK"]) == (
        CONTROL,
        CONTROL_SYNC,
        CONTROL_SYNC_ACK,
    )


# ---------------------------------------------------------------------------------------------------------------------
# Link.restart: Python host and Python board


def _session_pair(seed, drop=0.15, corrupt=0.05, dup=0.05, byte_drop=0.0):
    ab = Pipe(random.Random(seed + 1), drop, corrupt, byte_drop, dup)
    ba = Pipe(random.Random(seed + 2), drop, corrupt, byte_drop, dup)
    host, board = Link(MOTION, ab.write), Link(MOTION, ba.write)
    return ab, ba, host, board


def _chunks(pipe, now):
    """What has arrived, one write at a time (so each delivery can be tagged with the session it came in)."""
    while pipe.q and pipe.q[0][0] <= now:
        yield pipe.q.popleft()[1]


def _pump(ab, ba, host, board, t, dt, got_host, got_board, until):
    while t < until:
        t += dt
        ab.now = ba.now = t
        for chunk in _chunks(ab, t):
            got_board.extend((board.stats.syncs_obeyed, m) for m in board.receive(chunk, t))
        for chunk in _chunks(ba, t):
            got_host.extend((host.stats.syncs_completed, m) for m in host.receive(chunk, t))
        host.poll(t)
        board.poll(t)
    return t


@pytest.mark.parametrize("seed", range(8))
def test_restart_starts_a_clean_session_on_a_board_that_kept_its_link(seed):
    """Session 1 runs with a plain link (the board's sequence moves on), then the host restarts twice, each time in
    the middle of traffic both ways. Each session's messages arrive exactly once and in order; nothing from an old
    session is delivered in a new one."""
    rng = random.Random(seed)
    ab, ba, host, board = _session_pair(seed)
    sent_h, sent_b, got_h, got_b = [], [], [], []
    t = 0.0
    for session in range(3):
        if session:
            host.restart(t)
        for _ in range(rng.randrange(40, 160)):
            m = random_message(rng, MOTION, "host")
            host.send(m[0], **m[1])
            sent_h.append((session, m))
            m = random_message(rng, MOTION, "mcu")
            board.send(m[0], **m[1])
            sent_b.append((board.stats.syncs_obeyed, m))
            if rng.random() < 0.3:
                t = _pump(ab, ba, host, board, t, 0.0005, got_h, got_b, t + rng.uniform(0, 0.01))
        if session < 2:
            t = _pump(ab, ba, host, board, t, 0.0005, got_h, got_b, t + rng.uniform(0, 0.03))  # then cut it short
    t = _pump(ab, ba, host, board, t, 0.0005, got_h, got_b, t + 30.0)
    assert host.idle and board.idle and not host.syncing
    assert host.stats.syncs_completed == 2 and board.stats.syncs_obeyed == 2
    for s in range(3):
        # host -> board: tagged on the board by SYNCs obeyed so far; board -> host: by restarts completed
        want = [m for n, m in sent_h if n == s]
        got = [m for n, m in got_b if n == s]
        assert got == want[: len(got)] if s < 2 else got == want
        want = [m for n, m in sent_b if n == s]
        got = [m for n, m in got_h if n == s]
        assert got == want[: len(got)] if s < 2 else got == want
    assert ab.dropped and ba.dropped  # loss really happened


def test_restart_repeats_and_late_answers_are_harmless():
    """Every SYNC sent twice (a duplicating pipe), two restarts back to back before the first answer arrives, and a
    late SYNC_ACK from an earlier restart: the board resets once per new session and the host takes only its own
    answer."""
    ab = Pipe(random.Random(1), dup=1.0)
    ba = Pipe(random.Random(2), dup=1.0)
    host, board = Link(MOTION, ab.write), Link(MOTION, ba.write)
    got_h, got_b = [], []
    host.send("identify")
    t = _pump(ab, ba, host, board, 0.0, 0.001, got_h, got_b, 0.05)
    host.restart(t)
    host.restart(t)  # again, before anything came back
    host.send("get_clock")
    board.send("clock", clock=4)  # sent before the board saw the SYNC: the old session's, dropped by the reset
    t = _pump(ab, ba, host, board, t, 0.001, got_h, got_b, t + 0.5)
    board.send("clock", clock=5)
    t = _pump(ab, ba, host, board, t, 0.001, got_h, got_b, t + 0.5)
    assert host.stats.syncs_completed == 1 and board.stats.syncs_obeyed == 1  # the second SYNC was a repeat
    # SYNC 1 and SYNC 2 each arrived twice: one reset, three repeats, four answers, each answer arriving twice: the
    # host takes one (SYNC 2's) and ignores seven
    assert board.stats.syncs_repeated == 3 and host.stats.bad_control == 7
    assert [m for _, m in got_b] == [("identify", {}), ("get_clock", {})]
    assert [m for _, m in got_h] == [("clock", {"clock": 5})]
    # a SYNC_ACK nobody asked for, and junk control blocks, change nothing
    before = (host._next_seq, host._rx_expected)
    host.receive(frame(0, bytes((CONTROL, CONTROL_SYNC_ACK, 0, 0, 0, 9))), t)
    host.receive(frame(0, bytes((CONTROL, 7, 1, 2, 3, 4))), t)
    host.receive(frame(0, bytes((CONTROL,))), t)
    assert (host._next_seq, host._rx_expected) == before and not host.syncing


def test_a_plain_reset_still_cannot_talk_to_a_board_that_moved_on():
    """Why restart exists: with ``reset()`` alone the host's blocks are out of sequence for good."""
    ab, ba, host, board = _session_pair(3, drop=0.0, corrupt=0.0, dup=0.0)
    got_h, got_b = [], []
    for _ in range(5):
        host.send("get_clock")
    t = _pump(ab, ba, host, board, 0.0, 0.001, got_h, got_b, 0.2)
    assert len(got_b) == 5
    host.reset()
    host.send("identify")
    _pump(ab, ba, host, board, t, 0.001, got_h, got_b, t + 2.0)
    assert len(got_b) == 5  # never delivered


def test_data_waits_for_the_sync_ack_and_the_sync_is_retried():
    out = []
    host = Link(SCAN, out.append)
    host.restart(1.0)
    host.send("identify")
    host.flush(1.0)
    assert host.syncing and host.in_flight == 1 and host.queued == 1 and not host.idle
    assert len(out) == 1 and Deframer().feed(out[0])[0][1] == bytes((CONTROL, CONTROL_SYNC, 0, 0, 0, 1))
    host.poll(1.02)
    assert len(out) == 1
    host.poll(1.03)  # 25 ms: sent again, led by a sync byte, and the wait doubles
    assert len(out) == 2 and out[1][0] == 0x7E
    host.poll(1.06)
    assert len(out) == 2
    host.poll(1.081)
    assert len(out) == 3
    host.receive(frame(0, bytes((CONTROL, CONTROL_SYNC_ACK, 0, 0, 0, 1))), 1.09)
    assert not host.syncing and host.queued == 0 and host.in_flight == 1 and len(out) == 4  # identify, seq 0
    assert Deframer().feed(out[3]) == [(0, SCAN.encode("identify"))]


def test_no_dictionary_may_use_the_control_id():
    with pytest.raises(ProtocolError, match="reserved"):
        Link(Dictionary([Command(0, "x"), Command(1, "y")]), lambda b: None)


# ---------------------------------------------------------------------------------------------------------------------
# Link.restart against the C board (core + messages + link), through ctypes


BOARD_SOURCES = ["scan_core.c", "scan_proto.c", "scan_link.c", "scan_board.c", "host_sim.c"]


@pytest.fixture(scope="module")
def board_lib(tmp_path_factory):
    import ctypes
    import shutil
    import subprocess

    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc is not installed")
    out = tmp_path_factory.mktemp("guardboard") / "libscanboard.so"
    flags = ["-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", "-shared", "-fPIC"]
    proc = subprocess.run([gcc, *flags, "-o", str(out), *(str(FW / f) for f in BOARD_SOURCES)],  # noqa: S603
                          capture_output=True, text=True, timeout=120)  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    lib = ctypes.CDLL(str(out))
    lib.sim_rx.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32]
    lib.sim_poll.argtypes = [ctypes.c_uint32]
    lib.sim_ticks.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint16)]
    lib.sim_take.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.sim_take.restype = ctypes.c_size_t
    lib.sim_stat.argtypes = [ctypes.c_int]
    lib.sim_stat.restype = ctypes.c_uint32
    return lib


class _Lossy:
    def __init__(self, rng, drop, damage, dup=0.0):
        self.rng, self.drop, self.damage, self.dup = rng, drop, damage, dup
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
        if self.rng.random() < self.dup:
            self.chunks.append(data)

    def take(self) -> bytes:
        out, self.chunks = b"".join(self.chunks), []
        return out


def _board_session(lib, host, to_board, to_host, ms0, layer_no, segs, *, restart, limit_ms=6000):
    """One job's worth of traffic: (re)connect, config, load, arm, run. Returns (states seen, faults, end ms)."""
    import ctypes

    if restart:
        host.restart(ms0 / 1000)
    else:
        host.reset()
    host.send("identify")
    name, p = cfg_msg(watchdog=50_000)
    host.send(name, **p)
    for name, p in layer_messages(layer_no, segs):
        host.send(name, **p)
    buf = (ctypes.c_uint16 * 300)()
    take = ctypes.create_string_buffer(1 << 16)
    seen = []
    started = False
    for ms in range(ms0, ms0 + limit_ms):
        now = ms / 1000
        if ms % 20 == 0:
            host.send("heartbeat", clock=ms * 100)
        host.poll(now)
        data = to_board.take()
        if data:
            lib.sim_rx(data, len(data), ms)
        lib.sim_poll(ms)
        lib.sim_ticks(100, 1, 1, buf)
        lib.sim_poll(ms)
        n = lib.sim_take(take, len(take))
        to_host.write(take.raw[:n])
        for name, p in host.receive(to_host.take(), now):
            seen.append((name, p))
            if name == "layer_state" and p["state"] == sm.LOADED and not started:
                host.send("arm", layer=layer_no)
                host.send("layer_start", layer=layer_no, clock=0)
                started = True
        if any(n == "layer_state" and p["state"] == sm.DONE for n, p in seen):
            return seen, ms
    return seen, ms0 + limit_ms


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_c_board_takes_a_new_session_after_a_finished_job(board_lib, seed):
    rng = np.random.default_rng(seed)
    to_board, to_host = _Lossy(rng, 0.1, 0.05, 0.03), _Lossy(rng, 0.1, 0.05, 0.03)
    host = Link(SCAN, to_board.write)
    board_lib.sim_init()
    runs = [run(rng.uniform(-30, 30, (3, 2)), rng.uniform(1, 10), 2500.0, 3000.0) for _ in range(8)]
    segs = plan_layer(layer(*runs), GalvoCalibration(), Delays(100, 150, 200, 100, 30), HZ, 10.0, laser_on=True)
    ms = 0
    for job in range(3):
        seen, ms = _board_session(board_lib, host, to_board, to_host, ms, job + 1, segs, restart=True)
        states = [p["state"] for n, p in seen if n == "layer_state"]
        assert states == [sm.LOADING, sm.LOADED, sm.RUNNING, sm.DONE], (job, seen)
        assert [p for n, p in seen if n == "fault"] == []
        assert board_lib.sim_stat(11) == job + 1  # SYNCs obeyed: one per job
        ms += 50
    assert board_lib.sim_stat(7) == 0 and board_lib.sim_stat(8) == 0  # no lost events, nothing dropped by the queue
    # and the old way: a host that only resets its own end gets nowhere with the same board (unless the board's
    # sequence happens to sit on a multiple of 16, which these seeds don't)
    assert board_lib.sim_stat(15) % 16 != 0
    seen, _ = _board_session(board_lib, host, to_board, to_host, ms, 9, segs, restart=False, limit_ms=800)
    assert not any(n == "layer_state" for n, _ in seen)


def test_the_c_board_answers_a_repeated_sync_without_resetting(board_lib):
    board_lib.sim_init()
    sync = frame(3, bytes((CONTROL, CONTROL_SYNC, 1, 2, 3, 4)))
    board_lib.sim_rx(sync + sync, 2 * len(sync), 0)
    import ctypes

    take = ctypes.create_string_buffer(4096)
    n = board_lib.sim_take(take, len(take))
    acks = Deframer().feed(take.raw[:n])
    assert acks == [(0, bytes((CONTROL, CONTROL_SYNC_ACK, 1, 2, 3, 4)))] * 2
    assert board_lib.sim_stat(11) == 1 and board_lib.sim_stat(12) == 1
    board_lib.sim_rx(frame(0, bytes((CONTROL, 9, 0, 0, 0, 0))), 11, 1)  # junk control: ignored
    assert board_lib.sim_stat(13) == 1 and board_lib.sim_stat(15) == 0


# ---------------------------------------------------------------------------------------------------------------------
# bounded fuzz: random and broken payloads, model vs C (sanitized build when available)


def _garbage_script(rng, total=3000) -> Script:
    s = Script(total).inputs(0, True, True)
    segs = [Segment(JUMP, C, C, 5, 0)] + [Segment(MARK, C + int(rng.integers(0, 3)), C, 1, 900) for _ in range(80)]
    for t in sorted(int(v) for v in rng.integers(0, total, 60)):
        r = rng.random()
        if r < 0.3:
            n = int(rng.integers(1, 70))
            s.raw(t, bytes(int(b) for b in rng.integers(0, 256, n)))
        elif r < 0.5:
            name, p = random_message(random.Random(int(rng.integers(1 << 30))), SCAN, "host")
            s.send(t, (name, p))
        elif r < 0.6:
            vals = {k: int(rng.choice([0, 1, 7, 99, 100, 1000, 1001, 4096, 4097, 65535, 100_000, 100_001, 2**32 - 1]))
                    for k in ("watchdog_ticks", "dwell_limit_ticks")}  # fmt: skip
            vals["dwell_move"] = int(rng.choice([0, 7, 8, 16, 4096, 4097, 65535]))
            s.send(t, ("scan_config", _cfg_params(**vals)))
        elif r < 0.75:
            s.send(t, cfg_msg(), *layer_messages(int(rng.integers(1, 4)), segs))
        elif r < 0.85:
            s.send(t, ("arm", {"layer": int(rng.integers(1, 4))}), ("layer_start", {"layer": int(rng.integers(1, 4)),
                   "clock": t + int(rng.integers(0, 20))}))  # fmt: skip
        else:
            s.inputs(t, bool(rng.integers(2)), bool(rng.random() < 0.8))
    return s.heartbeats(0, total, 100)


@pytest.mark.parametrize("seed", range(10))
def test_fuzz_model_and_c_agree_on_garbage(harness_san, tmp_path, seed):
    s = _garbage_script(np.random.default_rng(seed + 4000))
    assert_same(run_model(s), run_c(harness_san, s, tmp_path))


def test_the_fuzz_reaches_the_guards():
    seen = {"dwell": 0, "config_refused": 0, "protocol": 0, "lit": 0}
    for seed in range(10):
        r = run_model(_garbage_script(np.random.default_rng(seed + 4000)))
        f = r.faults()
        seen["dwell"] += sm.FAULT_DWELL in f
        seen["config_refused"] += sm.REFUSE_CONFIG in f
        seen["protocol"] += sm.REFUSE_PROTOCOL in f
        seen["lit"] += bool(r.laser.any())
    assert all(v >= 2 for v in seen.values()), seen


def test_dwell_peak_handles_edges():
    assert dwell_peak([]) == 0
    assert dwell_peak([Segment(JUMP, 1, 1, 5, 0)]) == 0
    segs = [Segment(JUMP, C, C, 3, 0), Segment(MARK, C, C, 5000, 10)]
    assert dwell_peak(segs) == DWELL_LIMIT_MAX_TICKS + 1 and dwell_peak(segs, cap=6000) == 5000
    with pytest.raises(ScanError):
        dwell_peak(segs, dwell_move=0)
    segs = [Segment(JUMP, C, C, 3, 0), Segment(MARK, C, C, 10, 0), Segment(MARK, C, C, 10, 10)]
    assert dwell_peak(segs) == 10  # power 0 is dark: the count starts with the lit segment
