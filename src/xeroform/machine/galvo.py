"""Galvo scanner planning: plate millimetres to timed scan segments for the Tenth's scan board.

Simulated only. Nothing here has driven real mirrors or a real laser. The numbers that matter on the machine (the
calibration grid, the four delays, the dwell limit) come from card burn tests and an oscilloscope, not from this file.

What this module does, in order:

1. ``GalvoCalibration`` turns a point in plate mm (0, 0 = plate centre) into 16-bit DAC codes for the two mirrors.
   It corrects the field distortion with a measured grid (bilinear), then applies mounting rotation, the wiring
   swap/flips, the scale and the centre code. A 16-bit code spans 120 mm by default, so one code (one LSB) is about
   1.83 um on the powder; the usable field is the 95 mm square inside that.
2. ``TwoMirrorGeometry`` is the textbook two-mirror model (X mirror first, Y mirror ``e`` mm later, flat field ``d``
   mm below, no f-theta lens). It makes the pincushion a linear-in-angle controller would really draw, which the tests
   use as a stand-in for a card test. Formula as used by Ilya Sinenko's Teensy SLS scanner write-up
   (https://hackernoon.com/galvo-scanner-pillow-and-barrel-distortions-correction):
   ``x_angle = atan(x / (sqrt(d**2 + y**2) + e))``, ``y_angle = atan(y / d)``. See also US patent 5,048,904,
   "Two-mirror scanner with pincushion error correction" (https://patents.google.com/patent/US5048904).
3. ``plan_layer`` turns one layer's runs into ``Segment`` s the scan board executes one 10 us tick at a time
   (100 kHz, the XY2-100 sample rate: 20-bit frames at 2 MHz, https://techoverflow.net/2021/11/01/
   what-is-the-typical-maximum-clock-frequency-for-xy2-100). The slicer's run order is kept exactly.

How the board moves between segments (the firmware contract, also in ``scanmcu`` and ``firmware/scan/scan_core.c``):
a segment ``(kind, x, y, ticks, power)`` moves the mirrors in a straight line, in DAC codes, from where they are to
``(x, y)`` over ``ticks`` ticks. Tick ``k`` (1..ticks) outputs ``start + round_half_away((x - start) * k / ticks)``, so
the last tick lands exactly on ``(x, y)``. JUMP = move with the laser off. MARK = move (or hold, when ``(x, y)`` is
where the mirrors already are) with the laser at ``power`` permille. DWELL = hold with the laser off.

Delay convention (one rule for every run, modeled on SCANLAB RTC laser and scanner delays,
https://www.manualslib.com/manual/1581336/Scanlab-Rtc-4.html?page=16 and ?page=17, and LightBurn's galvo settings,
https://docs.lightburnsoftware.com/2.1/Reference/CutSettingsEditor/GalvoSpecificCutSettings/). The real mirrors lag
the commanded position, so the laser has to be switched against the command, not against the mirror:

    JUMP to the run's first point at the run's jump speed             laser off
    DWELL jump_delay                                                    laser off, mirrors settle
    commanded mark motion along the run at mark speed (T ticks long, corner holds included)
        ticks [0, laser_on_delay)      emitted as JUMP pieces           laser off while the mirrors speed up
        ticks [laser_on_delay, T)      emitted as MARK pieces           laser on
    hold at the last point for laser_off_delay ticks                    laser on (MARK hold): the mirror catches up
    DWELL mark_delay                                                    laser off, optional extra settle

So the laser is on for ticks ``[laser_on_delay, T + laser_off_delay)`` of the run, counted from the start of the
commanded mark motion. If a run is shorter than ``laser_on_delay`` the laser only comes on during the end hold, and
if ``laser_on_delay >= T + laser_off_delay`` it never comes on (the run is too short for the delays: tune them on
card). Corners: at every bend the command holds at the vertex for ``corner_delay * turn_angle / 180 deg`` ticks
(RTC's variable polygon delay idea), with the laser in whatever state the window above says, normally on. That is a
laser-on hold, not a DWELL, because a laser-off corner leaves a gap before the corner and a start-from-rest burn after
it. Note: the shared spec text says "corner_delay DWELL"; this laser-on hold is a deliberate choice, flagged for the
lead. Every laser-on hold counts against the board's dwell guard, so ``plan_layer`` can check them against
``dwell_limit_ticks``. Delays are whole ticks (10 us), rounded to the nearest tick. Negative delays are refused.

The dwell guard (the board's rule, run exactly by ``dwell_peak``; the model is in ``scanmcu``): while the laser is on,
the board keeps an anchor point and counts lit ticks. A lit tick at least ``dwell_move`` codes (straight-line distance)
from the anchor becomes the new anchor and the count starts again at 1, unless it is also within ``dwell_move`` of the
anchor before (a step back and forth is not progress: the count goes on). Any other lit tick adds 1. A count above
``dwell_limit_ticks`` is a fault. So the laser may not stay within ``dwell_move`` codes of one point for more than
``dwell_limit_ticks`` ticks, whatever the codes do in between, nor step back and forth between two places for more
than that plus the ticks before its first step (a first step looks like progress until the spot comes back). The
approach to a hold counts too (the spot was already there), so a hold after a slow mark gets less than the full limit.
``ScanConfig.slowest_mark_mm_s`` gives the slowest straight mark that is sure to pass. What it can't see: a pattern
that keeps reaching places at least ``dwell_move`` from the last two anchors inside a small area, such as a ring of
three points or a sweep back and forth over twice ``dwell_move`` or more; that needs a heat map, not a position guard.
Nothing here has been checked against real mirrors or powder.

After the last run the plan jumps back to the park point (plate centre) and waits one jump delay, so the next layer's
first jump starts where the planner assumed. After an abort the mirrors stop where they were; ``plan_park`` makes a
slow, laser-off layer that brings them home from anywhere.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from .commands import SCAN_TICK_HZ, SegKind

__all__ = [
    "CENTER_CODE",
    "DAC_MAX",
    "DEFAULT_UNITS_PER_MM",
    "DWELL",
    "DWELL_LIMIT_MAX_TICKS",
    "DWELL_LIMIT_MIN_TICKS",
    "DWELL_MOVE_DEFAULT",
    "DWELL_MOVE_MAX",
    "DWELL_MOVE_MIN",
    "JUMP",
    "MARK",
    "MAX_STEP_PER_TICK",
    "SCAN_MAX_SEGMENTS",
    "SCAN_TICK_HZ",
    "WATCHDOG_MAX_TICKS",
    "WATCHDOG_MIN_TICKS",
    "CorrectionGrid",
    "Delays",
    "GalvoCalibration",
    "ScanConfig",
    "ScanError",
    "Segment",
    "TwoMirrorGeometry",
    "dwell_peak",
    "expand_segments",
    "layer_crc",
    "layer_messages",
    "layer_seconds",
    "layer_ticks",
    "longest_still_on",
    "pack_segment",
    "plan_layer",
    "plan_park",
]

JUMP, MARK, DWELL = int(SegKind.JUMP), int(SegKind.MARK), int(SegKind.DWELL)
DAC_MAX = 65535
CENTER_CODE = 32768
DEFAULT_UNITS_PER_MM = 65535 / 120.0  # 16-bit code spans 120 mm; the 95 mm field sits inside it
# Largest change of either mirror code in one tick the board accepts. 64 codes per 10 us is about 11.7 m/s on the
# powder, far above what a 40 kpps (DT-40 class) galvo follows; it only catches a host bug such as a full-field move
# in one tick. Must match SCAN_MAX_STEP in firmware/scan/scan_core.h.
MAX_STEP_PER_TICK = 64
# Segments one layer may hold on the board. Must match SCAN_MAX_SEGMENTS in firmware/scan/scan_core.h (12 bytes each
# there: 32768 x 12 = 384 KiB, which fits the Teensy 4.1's 512 KiB RAM2). Bigger layers need the PSRAM build.
SCAN_MAX_SEGMENTS = 32768
# The board's own limits on scan_config (firmware/scan/scan_core.h has the same numbers; the tests compare them).
# ScanConfig refuses to send anything outside them and the board refuses it too (fault REFUSE_CONFIG), so no host bug
# can switch the watchdog or the dwell guard off by asking for a huge value.
WATCHDOG_MIN_TICKS = 100  # 1 ms: no USB host can feed a shorter one, so a refusal is clearer than a trip mid-layer
WATCHDOG_MAX_TICKS = SCAN_TICK_HZ  # 1 s: the longest the laser may go on scanning after the host goes quiet
DWELL_LIMIT_MIN_TICKS = 1
DWELL_LIMIT_MAX_TICKS = 1000  # 10 ms: at 10 W that is 0.1 J into one spot, a scorch mark rather than a fire
DWELL_MOVE_MIN = 8  # codes (about 15 um): the floor, so the guard can never shrink back to "the code didn't change"
DWELL_MOVE_MAX = 4096  # codes (about 7.5 mm); also keeps the board's squared distances inside 32 bits
DWELL_MOVE_DEFAULT = 16  # codes (about 29 um, a fraction of the spot)
_GUARD_MARGIN = 2.0  # codes: rounding to whole codes moves two ticks' distance by up to sqrt(2)
SEGMENT_FORMAT = "<BHHIH"  # what layer_crc packs per segment: kind u8, x u16, y u16, ticks u32, power u16 (11 bytes)


class ScanError(ValueError):
    """A layer can't be planned or a point can't be reached. The message says why in plain words."""


@dataclass(frozen=True, slots=True)
class Segment:
    """One timed primitive for the scan board. ``x``/``y`` are DAC codes the move ends on, ``power`` is permille of
    the laser's full power (0..1000, 0 for JUMP and DWELL), ``ticks`` >= 1 at ``SCAN_TICK_HZ``."""

    kind: int
    x: int
    y: int
    ticks: int
    power: int = 0


class _Run(Protocol):  # duck type of bundle.VecRun
    points: np.ndarray
    power: float
    speed: float
    jump: float


class _Layer(Protocol):  # duck type of bundle.ScanLayer
    number: int
    runs: Sequence[_Run]


# ---------------------------------------------------------------------------------------------------------------------
# Calibration


@dataclass(frozen=True)
class CorrectionGrid:
    """Where the spot really landed, minus where it was aimed, on a square grid of aim points (plate mm).

    Nodes run from ``-span_mm / 2`` to ``+span_mm / 2`` on both axes, ``n x n`` of them; ``offsets[iy, ix]`` is the
    ``(dx, dy)`` error in mm at node ``(x[ix], y[iy])``. This is what a card burn test measures when the scanner is
    driven through the calibration without a grid. Between nodes the error is bilinear; outside, the edge cells are
    extended linearly.

    Bilinear error falls with the square of the node spacing. For the Tenth geometry (``TwoMirrorGeometry()``) over
    100 mm the worst error between nodes is about 65 um with 9 x 9 nodes, 4 um with 33 x 33, 1 um (0.6 LSB) with
    65 x 65 (tests/test_machine_galvo.py). A hand-measured card gives maybe 9 x 9 points with ~20 um of measuring
    noise, so the practical route is to fit ``TwoMirrorGeometry`` (plus scale and rotation) to the card points and
    make a 65 x 65 grid from the fit. That fit is not written yet.
    """

    span_mm: float
    offsets: np.ndarray

    def __post_init__(self):
        off = np.asarray(self.offsets, dtype=float)
        if off.ndim != 3 or off.shape[0] != off.shape[1] or off.shape[2] != 2 or off.shape[0] < 2:
            raise ScanError("The correction grid must be n x n x 2 with n >= 2.")
        if not np.isfinite(off).all() or not (self.span_mm > 0 and math.isfinite(self.span_mm)):
            raise ScanError("The correction grid has a number that isn't finite.")
        object.__setattr__(self, "offsets", off)

    @property
    def n(self) -> int:
        return self.offsets.shape[0]

    def offset_at(self, xy_mm) -> np.ndarray:
        """Bilinear error (mm) at aim points ``(..., 2)``."""
        p = np.asarray(xy_mm, dtype=float)
        h = self.span_mm / (self.n - 1)
        u = (p + self.span_mm / 2) / h
        i = np.clip(np.floor(u), 0, self.n - 2).astype(int)
        f = u - i  # may leave 0..1 at the edge cells: that is the linear extension
        ix, iy, fx, fy = i[..., 0], i[..., 1], f[..., 0:1], f[..., 1:2]
        g = self.offsets
        a, b = g[iy, ix], g[iy, ix + 1]
        c, d = g[iy + 1, ix], g[iy + 1, ix + 1]
        return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


@dataclass(frozen=True)
class TwoMirrorGeometry:
    """Ideal two-mirror scanner over a flat field, no f-theta lens (Tenth rev 2.1: Y mirror 220 mm above powder).

    The beam hits the X mirror, travels ``e_mm`` to the Y mirror, then ``d_mm`` (on axis) to the powder. A controller
    that treats the field as linear aims with optical angles ``phi_x = x / (d + e)``, ``phi_y = y / d``. The spot then
    really lands at ``y' = d tan(phi_y)``, ``x' = (sqrt(d**2 + y'**2) + e) tan(phi_x)``: pincushion, worst at the
    corners (about 1.7 mm at a 95 mm field corner with d = 220, e = 10). ``aim`` is the exact inverse.
    """

    d_mm: float = 220.0
    e_mm: float = 10.0

    def landing(self, aimed_mm) -> np.ndarray:
        p = np.asarray(aimed_mm, dtype=float)
        d, e = self.d_mm, self.e_mm
        y = d * np.tan(p[..., 1] / d)
        x = (np.sqrt(d * d + y * y) + e) * np.tan(p[..., 0] / (d + e))
        return np.stack([x, y], axis=-1)

    def aim(self, target_mm) -> np.ndarray:
        p = np.asarray(target_mm, dtype=float)
        d, e = self.d_mm, self.e_mm
        ax = np.arctan(p[..., 0] / (np.sqrt(d * d + p[..., 1] ** 2) + e)) * (d + e)
        ay = np.arctan(p[..., 1] / d) * d
        return np.stack([ax, ay], axis=-1)

    def card_grid(self, n: int = 33, span_mm: float = 100.0) -> CorrectionGrid:
        """The grid a perfect card test would measure: landed minus aimed at each node."""
        s = np.linspace(-span_mm / 2, span_mm / 2, n)
        aimed = np.stack(np.meshgrid(s, s, indexing="xy"), axis=-1)
        return CorrectionGrid(span_mm, self.landing(aimed) - aimed)


@dataclass(frozen=True)
class GalvoCalibration:
    """Plate mm -> mirror DAC codes. Order: grid correction, rotation, swap, flips, scale, centre.

    ``rotation_deg`` turns the command counter-clockwise about the plate centre (to undo a scanner mounted turned the
    other way). ``swap_xy``/``flip_x``/``flip_y`` describe the galvo wiring (which DAC channel drives which mirror, and
    its polarity); leave them off if the machine profile already flipped the job, or the flip happens twice.
    ``field_mm`` is the square the laser may reach; anything outside it is refused, as is any code outside 0..65535.
    """

    units_per_mm: tuple[float, float] = (DEFAULT_UNITS_PER_MM, DEFAULT_UNITS_PER_MM)
    center: tuple[float, float] = (CENTER_CODE, CENTER_CODE)
    rotation_deg: float = 0.0
    flip_x: bool = False
    flip_y: bool = False
    swap_xy: bool = False
    grid: CorrectionGrid | None = None
    field_mm: float = 95.0
    _rot: np.ndarray = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        upm = tuple(float(u) for u in self.units_per_mm)
        if len(upm) != 2 or not all(math.isfinite(u) and u > 0 for u in upm):
            raise ScanError("units_per_mm must be two positive numbers.")
        object.__setattr__(self, "units_per_mm", upm)
        object.__setattr__(self, "center", tuple(float(c) for c in self.center))
        if not (math.isfinite(self.field_mm) and self.field_mm > 0):
            raise ScanError("field_mm must be a positive number.")
        if self.grid is not None and self.grid.span_mm + 1e-9 < self.field_mm:
            raise ScanError(f"The correction grid covers {self.grid.span_mm:g} mm but the field is {self.field_mm:g}.")
        a = math.radians(self.rotation_deg)
        object.__setattr__(self, "_rot", np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]))

    # mm (already grid-corrected) <-> float codes, both directions of the linear part
    def _linear(self, c: np.ndarray) -> np.ndarray:
        q = c @ self._rot.T
        if self.swap_xy:
            q = q[..., ::-1]
        q = q * [-1.0 if self.flip_x else 1.0, -1.0 if self.flip_y else 1.0]
        return q * self.units_per_mm + self.center

    def _unlinear(self, u: np.ndarray) -> np.ndarray:
        q = (u - self.center) / self.units_per_mm
        q = q * [-1.0 if self.flip_x else 1.0, -1.0 if self.flip_y else 1.0]
        if self.swap_xy:
            q = q[..., ::-1]
        return q @ self._rot

    def corrected_mm(self, target_mm) -> np.ndarray:
        """Where to aim so the spot lands on ``target_mm`` (inverts the measured grid by fixed-point iteration)."""
        t = np.asarray(target_mm, dtype=float)
        if self.grid is None:
            return t.copy()
        c = t.copy()
        for _ in range(60):
            nxt = t - self.grid.offset_at(c)
            if np.max(np.abs(nxt - c), initial=0.0) < 1e-9:
                return nxt
            c = nxt
        raise ScanError("The correction grid is too strong to invert. Check the card test numbers.")

    def check_field(self, xy_mm) -> np.ndarray:
        p = np.asarray(xy_mm, dtype=float)
        if p.shape[-1:] != (2,):
            raise ScanError("Points must be (x, y) pairs in mm.")
        if not np.isfinite(p).all():
            raise ScanError("A point isn't a finite number.")
        if p.size and np.abs(p).max() > self.field_mm / 2 + 1e-9:
            raise ScanError(f"A point is outside the {self.field_mm:g} mm square the laser may reach.")
        return p

    def to_units_float(self, xy_mm) -> np.ndarray:
        """Unrounded DAC codes. Raises ScanError outside the field."""
        return self._linear(self.corrected_mm(self.check_field(xy_mm)))

    def to_units(self, xy_mm) -> np.ndarray:
        """DAC codes (int64, same shape as the input). Raises ScanError outside the field or 0..65535."""
        u = np.rint(self.to_units_float(xy_mm)).astype(np.int64)
        if u.size and (u.min() < 0 or u.max() > DAC_MAX):
            raise ScanError("A point needs a mirror code outside 0..65535. Check units_per_mm and center.")
        return u

    def from_units(self, units) -> np.ndarray:
        """Where codes land on the plate (mm), using the measured grid as the scanner's distortion."""
        aimed = self._unlinear(np.asarray(units, dtype=float))
        return aimed if self.grid is None else aimed + self.grid.offset_at(aimed)


# ---------------------------------------------------------------------------------------------------------------------
# Delays and board configuration


@dataclass(frozen=True)
class Delays:
    """Scanner and laser delays in microseconds (see the module docstring for exactly when each applies)."""

    laser_on_us: float = 0.0
    laser_off_us: float = 0.0
    jump_us: float = 0.0
    corner_us: float = 0.0
    mark_us: float = 0.0  # extra laser-off settle after the end hold; not in MachineProfile yet

    @classmethod
    def from_laser(cls, laser) -> Delays:
        """From ``xeroform.job.profile.Laser`` (laser_on_delay, laser_off_delay, jump_delay, corner_delay)."""
        return cls(laser.laser_on_delay, laser.laser_off_delay, laser.jump_delay, laser.corner_delay)

    def ticks(self, tick_hz: int) -> tuple[int, int, int, int, int]:
        vals = (self.laser_on_us, self.laser_off_us, self.jump_us, self.corner_us, self.mark_us)
        if not all(math.isfinite(v) and v >= 0 for v in vals):
            raise ScanError("Laser and scanner delays must be zero or more microseconds.")
        return tuple(int(math.floor(v * tick_hz / 1e6 + 0.5)) for v in vals)


@dataclass(frozen=True)
class ScanConfig:
    """Values for the board's ``scan_config`` message.

    ``max_power`` is the board's own ceiling in permille (it refuses segments above it and never outputs more).
    ``watchdog_ticks``: no heartbeat for this long while armed or scanning -> laser off, layer aborted, fault.
    0.25 s default: the host must send a heartbeat well inside that (every 50 ms is a sane rate). The board takes
    ``WATCHDOG_MIN_TICKS`` .. ``WATCHDOG_MAX_TICKS`` (1 ms .. 1 s) only.
    ``dwell_limit_ticks`` and ``dwell_move``: the laser may stay within ``dwell_move`` codes of one point (or step
    back and forth between two such points) for at most ``dwell_limit_ticks`` lit ticks (default 50 ticks = 500 us
    within 16 codes, about 29 um). The board takes ``DWELL_LIMIT_MIN_TICKS`` .. ``DWELL_LIMIT_MAX_TICKS`` and
    ``DWELL_MOVE_MIN`` .. ``DWELL_MOVE_MAX`` only. Every planned laser-on hold (laser_off_delay, corner holds) plus the
    approach to it must fit, and marks must be fast enough: see ``slowest_mark_mm_s``.
    """

    max_power: int = 1000
    watchdog_ticks: int = SCAN_TICK_HZ // 4
    dwell_limit_ticks: int = 50
    dwell_move: int = DWELL_MOVE_DEFAULT

    def check(self) -> None:
        """Raise ScanError if the board would refuse these values."""
        if not 0 <= self.max_power <= 1000:
            raise ScanError("scan_config needs max_power 0..1000 permille.")
        if not WATCHDOG_MIN_TICKS <= self.watchdog_ticks <= WATCHDOG_MAX_TICKS:
            raise ScanError(
                f"The laser board's watchdog must be {WATCHDOG_MIN_TICKS}..{WATCHDOG_MAX_TICKS} ticks "
                f"({WATCHDOG_MIN_TICKS / SCAN_TICK_HZ * 1000:g} ms to {WATCHDOG_MAX_TICKS / SCAN_TICK_HZ:g} s)."
            )
        if not DWELL_LIMIT_MIN_TICKS <= self.dwell_limit_ticks <= DWELL_LIMIT_MAX_TICKS:
            raise ScanError(f"The dwell limit must be {DWELL_LIMIT_MIN_TICKS}..{DWELL_LIMIT_MAX_TICKS} ticks.")
        if not DWELL_MOVE_MIN <= self.dwell_move <= DWELL_MOVE_MAX:
            raise ScanError(f"dwell_move must be {DWELL_MOVE_MIN}..{DWELL_MOVE_MAX} mirror codes.")

    def message(self) -> tuple[str, dict]:
        self.check()
        return "scan_config", {
            "max_power": int(self.max_power),
            "watchdog_ticks": int(self.watchdog_ticks),
            "dwell_limit_ticks": int(self.dwell_limit_ticks),
            "dwell_move": int(self.dwell_move),
        }

    def slowest_mark_mm_s(
        self,
        cal: GalvoCalibration | None = None,
        *,
        end_hold_ticks: int = 0,
        corner_hold_ticks: int | None = None,
        tick_hz: int = SCAN_TICK_HZ,
    ) -> float:
        """The slowest mark speed (mm/s) the dwell guard is sure to let through.

        For a run that is straight in mirror codes (no correction grid), at one speed, with the laser on for
        ``end_hold_ticks`` at its end (laser_off_delay) and, if ``corner_hold_ticks`` is given, bends of up to 90
        degrees with that hold, at least ``dwell_move`` codes apart. From the anchor the spot needs
        ``J = ceil((dwell_move + 2) / v)`` ticks to get clear (2 codes of rounding), so an end hold needs
        ``J + hold <= limit`` and a bend ``2 J + hold <= limit``. Sharper bends, grids and short pieces are checked
        exactly by ``plan_layer`` instead. Raises ScanError if no speed is fast enough (a hold longer than the limit).
        """
        self.check()
        budgets = [(self.dwell_limit_ticks - int(end_hold_ticks), 1)]
        if corner_hold_ticks is not None:
            budgets.append((self.dwell_limit_ticks - int(corner_hold_ticks), 2))
        need = 0.0  # codes per tick
        for budget, intervals in budgets:
            per = budget // intervals  # J may be at most this many ticks
            if per < 1:
                raise ScanError("A laser-on hold is as long as the dwell limit: no mark speed can pass.")
            need = max(need, (self.dwell_move + _GUARD_MARGIN) / per)
        upm = min((cal or GalvoCalibration()).units_per_mm)
        return need * tick_hz / upm


# ---------------------------------------------------------------------------------------------------------------------
# Planning


def _permille(power_w: float, max_power_w: float) -> int:
    if not (math.isfinite(power_w) and power_w >= 0):
        raise ScanError(f"Laser power {power_w!r} W isn't a number of watts.")
    if power_w > max_power_w + 1e-9:
        raise ScanError(f"{power_w:g} W is more than this laser's {max_power_w:g} W.")
    return min(1000, int(math.floor(1000 * power_w / max_power_w + 0.5)))


def _subdivide(cal: GalvoCalibration, pts: np.ndarray, tol_units: float) -> tuple[np.ndarray, np.ndarray]:
    """Split edges so straight code-space pieces stay within ``tol_units`` of the corrected (curved) path.

    Returns the points and a mask of which ones are original vertices.
    """
    out, vertex = [pts[:1]], [np.array([True])]
    a, b = pts[:-1], pts[1:]
    mid_err = np.abs(cal.to_units_float((a + b) / 2) - (cal.to_units_float(a) + cal.to_units_float(b)) / 2).max(axis=1)
    for i in range(len(a)):
        n = 1
        if mid_err[i] > tol_units:
            n = max(2, math.ceil(math.sqrt(mid_err[i] / tol_units)))  # chord error falls as 1 / n**2
            while n < 4096:
                s = np.linspace(0.0, 1.0, n + 1)[:, None]
                p = a[i] + (b[i] - a[i]) * s
                m = (p[:-1] + p[1:]) / 2
                e = np.abs(cal.to_units_float(m) - (cal.to_units_float(p[:-1]) + cal.to_units_float(p[1:])) / 2)
                if e.max() <= tol_units:
                    break
                n *= 2
        s = np.linspace(0.0, 1.0, n + 1)[1:, None]
        out.append(a[i] + (b[i] - a[i]) * s)
        vertex.append(np.r_[np.zeros(n - 1, bool), True])
    return np.concatenate(out), np.concatenate(vertex)


def _interp(a: int, b: int, k: int, t: int) -> int:
    """The board's position rule: a + round_half_away((b - a) * k / t), exact integers."""
    d = b - a
    q = (abs(d) * k * 2 + t) // (2 * t)
    return a + q if d >= 0 else a - q


class _Emitter:
    def __init__(self, start: tuple[int, int], max_step: int):
        self.segs: list[Segment] = []
        self.pos = start
        self.max_step = max_step

    def move(self, kind: int, target: tuple[int, int], ticks: int, power: int, *, slow_ok: bool):
        if ticks <= 0:
            return
        dx, dy = abs(target[0] - self.pos[0]), abs(target[1] - self.pos[1])
        need = math.ceil(max(dx, dy) / self.max_step)
        if ticks < need:
            if not slow_ok:
                raise ScanError("A mark moves faster than the scanner's step limit. Lower the laser speed.")
            ticks = need
        self.segs.append(Segment(kind, int(target[0]), int(target[1]), int(ticks), power if kind == MARK else 0))
        self.pos = (int(target[0]), int(target[1]))

    def hold(self, on: bool, ticks: int, power: int):
        if ticks > 0:
            self.segs.append(Segment(MARK if on else DWELL, self.pos[0], self.pos[1], int(ticks), power if on else 0))


def plan_layer(
    layer: _Layer,
    cal: GalvoCalibration,
    delays: Delays,
    tick_hz: int = SCAN_TICK_HZ,
    max_power_W: float = 10.0,
    *,
    laser_on: bool = False,
    park: bool = True,
    start_mm: tuple[float, float] = (0.0, 0.0),
    dwell_limit_ticks: int | None = None,
    dwell_move: int = DWELL_MOVE_DEFAULT,
    max_step: int = MAX_STEP_PER_TICK,
    tol_units: float = 0.5,
) -> list[Segment]:
    """Plan one layer's runs (plate mm, W, mm/s) into scan segments, in the slicer's order.

    ``laser_on`` defaults to False: every power is then 0 and only the mirrors move. Pass the job manifest's
    ``laser_on`` to fire. ``start_mm`` is where the mirrors are assumed to start (the park point after a normal layer).
    Long marks are split so the code-space path follows the corrected one within ``tol_units`` codes. With
    ``dwell_limit_ticks`` the plan is refused if the board's dwell guard (with ``dwell_move``, the same values the
    host sends in ``scan_config``) would trip anywhere in it: ``dwell_peak`` runs the board's exact rule, so a plan
    that passes here never trips the board, armed or not, however it is paused and resumed.
    Raises ScanError for points outside the field, powers over ``max_power_W``, bad speeds, or an empty layer.
    """
    if tick_hz <= 0:
        raise ScanError("tick_hz must be positive.")
    if not (math.isfinite(max_power_W) and max_power_W > 0):
        raise ScanError("max_power_W must be a positive number of watts.")
    on_t, off_t, jump_t, corner_t, mark_t = delays.ticks(tick_hz)
    runs = list(layer.runs)
    if not runs:
        raise ScanError(f"Layer {getattr(layer, 'number', '?')} has nothing to scan.")
    start_units = tuple(int(v) for v in cal.to_units(np.asarray(start_mm, dtype=float)))
    em = _Emitter(start_units, max_step)
    at_mm = np.asarray(start_mm, dtype=float)
    jump_speed = None
    for run in runs:
        pts = cal.check_field(np.asarray(run.points, dtype=float).reshape(-1, 2))
        speed, jump_speed = float(run.speed), float(run.jump)
        if not (math.isfinite(speed) and speed > 0 and math.isfinite(jump_speed) and jump_speed > 0):
            raise ScanError("Mark and jump speeds must be positive numbers of mm/s.")
        power = _permille(float(run.power), max_power_W) if laser_on else 0
        keep = np.r_[True, np.hypot(*np.diff(pts, axis=0).T) > 1e-9] if len(pts) else np.zeros(0, bool)
        pts = pts[keep]
        if len(pts) < 2:
            continue  # nothing to mark: a dot or an empty run
        # 1. jump + settle
        jump_mm = float(np.hypot(*(pts[0] - at_mm)))
        first = tuple(int(v) for v in cal.to_units(pts[0]))
        if first != em.pos or not em.segs:  # the board wants a JUMP first, even a zero-length one
            em.move(JUMP, first, max(1, math.ceil(jump_mm / jump_speed * tick_hz - 1e-9)), 0, slow_ok=True)
            em.hold(False, jump_t, 0)
        # 2. commanded mark timeline: moves (with cumulative rounding of time) and corner holds
        fine, is_vertex = _subdivide(cal, pts, tol_units)
        codes = cal.to_units(fine)
        dist = np.r_[0.0, np.cumsum(np.hypot(*np.diff(fine, axis=0).T))]
        at_tick = np.floor(dist / speed * tick_hz + 0.5).astype(np.int64)
        pieces: list[tuple[str, tuple[int, int] | None, int]] = []
        prev = 0
        for j in range(1, len(fine)):
            t = max(int(at_tick[j]), prev + 1)
            pieces.append(("move", (int(codes[j, 0]), int(codes[j, 1])), t - prev))
            prev = t
            if is_vertex[j] and j < len(fine) - 1 and corner_t > 0:
                v0 = fine[j] - fine[j - 1]
                k = j + 1
                v1 = fine[k] - fine[j]
                cosang = float(np.dot(v0, v1) / (np.hypot(*v0) * np.hypot(*v1)))
                turn = math.acos(max(-1.0, min(1.0, cosang)))
                hold = int(math.floor(corner_t * turn / math.pi + 0.5))
                if hold > 0:
                    pieces.append(("hold", None, hold))
        # 3. cut the timeline at laser_on_delay and emit
        t0 = 0
        for what, target, n in pieces:
            cut = min(max(on_t - t0, 0), n)  # ticks of this piece before the laser comes on
            if what == "move":
                if cut:
                    a = em.pos
                    mid = (_interp(a[0], target[0], cut, n), _interp(a[1], target[1], cut, n))
                    em.move(JUMP, mid, cut, 0, slow_ok=False)
                if n - cut:
                    em.move(MARK, target, n - cut, power, slow_ok=False)
            else:
                em.hold(False, cut, 0)
                em.hold(True, n - cut, power)
            t0 += n
        # 4. end hold (laser on for laser_off_delay, from laser_on_delay at the earliest) and mark delay
        cut = min(max(on_t - t0, 0), off_t)
        em.hold(False, cut, 0)
        em.hold(True, off_t - cut, power)
        em.hold(False, mark_t, 0)
        at_mm = pts[-1]
    if not em.segs:
        raise ScanError(f"Layer {getattr(layer, 'number', '?')} has nothing to scan (every run is a dot).")
    if park:
        home = tuple(int(v) for v in cal.to_units(np.zeros(2)))
        if home != em.pos:
            jump_mm = float(np.hypot(*at_mm))
            em.move(JUMP, home, max(1, math.ceil(jump_mm / jump_speed * tick_hz - 1e-9)), 0, slow_ok=True)
            em.hold(False, jump_t, 0)
    segs = em.segs
    if dwell_limit_ticks is not None:
        worst = dwell_peak(segs, start_units, dwell_move, cap=dwell_limit_ticks)
        if worst > dwell_limit_ticks:
            um = dwell_move * 1000 / min(cal.units_per_mm)
            raise ScanError(
                f"The laser would stay within {dwell_move} mirror codes ({um:.0f} um) of one spot for more than the "
                f"board's dwell limit of {dwell_limit_ticks} ticks. Mark faster, shorten laser_off_delay or "
                "corner_delay, or raise the limit."
            )
    return segs


def plan_park(cal: GalvoCalibration, delays: Delays, tick_hz: int = SCAN_TICK_HZ, jump_mm_s: float = 500.0):
    """A laser-off layer that brings the mirrors to the plate centre from anywhere in the code range.

    The board's first JUMP starts from wherever the mirrors are, so this times the move for the worst case (a full
    diagonal of the 16-bit range) at ``jump_mm_s``, then waits one jump delay.
    """
    home = tuple(int(v) for v in cal.to_units(np.zeros(2)))
    span = math.hypot(DAC_MAX / cal.units_per_mm[0], DAC_MAX / cal.units_per_mm[1])
    ticks = max(1, math.ceil(span / jump_mm_s * tick_hz), math.ceil(DAC_MAX / MAX_STEP_PER_TICK))
    segs = [Segment(JUMP, home[0], home[1], ticks, 0)]
    jump_t = delays.ticks(tick_hz)[2]
    if jump_t:
        segs.append(Segment(DWELL, home[0], home[1], jump_t, 0))
    return segs


# ---------------------------------------------------------------------------------------------------------------------
# Checks, timing and protocol messages


def pack_segment(s: Segment) -> bytes:
    return struct.pack(SEGMENT_FORMAT, s.kind, s.x, s.y, s.ticks, s.power)


def layer_crc(segments: Iterable[Segment]) -> int:
    """CRC-32 (zlib, IEEE) of every segment packed as ``<BHHIH``; the board computes the same while loading."""
    crc = 0
    for s in segments:
        crc = zlib.crc32(pack_segment(s), crc)
    return crc & 0xFFFFFFFF


def layer_messages(layer: int, segments: Sequence[Segment]) -> list[tuple[str, dict]]:
    """``layer_begin``, one ``seg`` per segment, ``layer_commit``: what the host sends to load a layer."""
    out = [("layer_begin", {"layer": int(layer), "segments": len(segments), "crc": layer_crc(segments)})]
    out += [("seg", {"kind": s.kind, "x": s.x, "y": s.y, "ticks": s.ticks, "power": s.power}) for s in segments]
    out.append(("layer_commit", {"layer": int(layer)}))
    return out


def layer_ticks(segments: Iterable[Segment]) -> int:
    return sum(s.ticks for s in segments)


def layer_seconds(segments: Iterable[Segment], tick_hz: int = SCAN_TICK_HZ) -> float:
    return layer_ticks(segments) / tick_hz


def expand_segments(segments: Sequence[Segment], start: tuple[int, int] = (CENTER_CODE, CENTER_CODE)):
    """Per-tick ``(x, y, power)`` arrays exactly as the board would output them for an armed, uninterrupted run."""
    if not segments:
        z = np.zeros(0, np.int64)
        return z, z.copy(), z.copy()
    kinds = np.array([s.kind for s in segments], np.int64)
    tx = np.array([s.x for s in segments], np.int64)
    ty = np.array([s.y for s in segments], np.int64)
    t = np.array([s.ticks for s in segments], np.int64)
    pw = np.array([s.power for s in segments], np.int64)
    sx = np.r_[start[0], tx[:-1]]
    sy = np.r_[start[1], ty[:-1]]
    rep = np.repeat(np.arange(len(segments)), t)
    k = np.arange(rep.size, dtype=np.int64) - np.repeat(np.cumsum(t) - t, t) + 1
    tt = t[rep]

    def axis(s0, s1):
        d = (s1 - s0)[rep]
        q = (np.abs(d) * k * 2 + tt) // (2 * tt)
        return s0[rep] + np.sign(d) * q

    laser = np.where(kinds[rep] == MARK, pw[rep], 0)
    return axis(sx, tx), axis(sy, ty), laser


def longest_still_on(segments: Sequence[Segment], start: tuple[int, int] = (CENTER_CODE, CENTER_CODE)) -> int:
    """Longest run of ticks with the laser on and neither mirror code changing.

    This was the board's old dwell rule; the board now counts time near a point (``dwell_peak``), which is never
    less than this. Kept as a plain measure of holds."""
    x, y, laser = expand_segments(segments, start)
    if not x.size:
        return 0
    still = np.r_[x[0] == start[0] and y[0] == start[1], (np.diff(x) == 0) & (np.diff(y) == 0)] & (laser > 0)
    if not still.any():
        return 0
    # lengths of True runs
    edges = np.flatnonzero(np.diff(np.r_[0, still.astype(np.int8), 0]))
    return int((edges[1::2] - edges[0::2]).max())


def _lit_stretches(segments: Sequence[Segment], start: tuple[int, int]):
    """``(first, stop, start_xy)`` for each run of consecutive lit segments (MARK with power), in order."""
    pos = (int(start[0]), int(start[1]))
    i, n = 0, len(segments)
    while i < n:
        if segments[i].kind == MARK and segments[i].power > 0:
            j = i
            while j < n and segments[j].kind == MARK and segments[j].power > 0:
                j += 1
            yield i, j, pos
            i = j
        else:
            i += 1
        pos = (segments[i - 1].x, segments[i - 1].y)


def _exits(x: np.ndarray, y: np.ndarray, end: np.ndarray, m2: int, look: int) -> np.ndarray:
    """For every lit tick ``a``: the first tick after it, in its own stretch (``end[a]`` = one past the stretch), at
    least ``sqrt(m2)`` codes away; ``end[a]`` if the stretch ends first; ``a + look + 1`` if it is still close after
    ``look`` ticks. Vectorised over all ticks, with the set still looking shrinking as ticks find their exit."""
    n = len(x)
    out = np.empty(n, np.int64)
    act = np.arange(n, dtype=np.int64)
    for j in range(1, look + 1):
        e = act + j
        over = e >= end[act]
        if over.any():
            out[act[over]] = end[act[over]]
            keep = ~over
            act, e = act[keep], e[keep]
        if not act.size:
            return out
        dx, dy = x[e] - x[act], y[e] - y[act]
        hit = dx * dx + dy * dy >= m2
        out[act[hit]] = e[hit]
        act = act[~hit]
        if not act.size:
            return out
    out[act] = act + look + 1
    return out


def dwell_peak(
    segments: Sequence[Segment],
    start: tuple[int, int] = (CENTER_CODE, CENTER_CODE),
    dwell_move: int = DWELL_MOVE_DEFAULT,
    *,
    cap: int = DWELL_LIMIT_MAX_TICKS,
) -> int:
    """The highest value the board's dwell counter reaches running ``segments`` armed from ``start``, exactly as
    ``scanmcu.ScanController`` (and scan_core.c) count it; ``cap + 1`` as soon as it passes ``cap``.

    A plan trips a board configured with ``dwell_limit_ticks = L`` and the same ``dwell_move`` exactly when this is
    above ``L`` (the tests check that both ways on random plans). Work: one vectorised pass over the lit ticks plus a
    Python step per anchor (about one per ``dwell_move`` codes of marking).
    """
    m = int(dwell_move)
    if m < 1:
        raise ScanError("dwell_move must be at least 1 code.")
    m2, look, peak = m * m, int(cap) + 1, 0
    stretches = list(_lit_stretches(segments, start))
    if not stretches:
        return 0
    xs, ys, ends, firsts = [], [], [], []
    base = 0
    for i, j, pos in stretches:
        x, y, _ = expand_segments(segments[i:j], pos)
        xs.append(x)
        ys.append(y)
        firsts.append(base)
        base += len(x)
        ends.append(np.full(len(x), base, np.int64))
    x, y, end = np.concatenate(xs), np.concatenate(ys), np.concatenate(ends)
    g = _exits(x, y, end, m2, look).tolist()
    xl, yl, endl = x.tolist(), y.tolist(), end.tolist()
    for a in firsts:
        stop = endl[a]
        c, prev = 1, -1  # count on the anchor tick, previous anchor
        while True:
            e = g[a]
            top = c + min(e, stop) - 1 - a  # the count on the last tick before the exit
            if top > peak:
                peak = top
                if peak >= look:
                    return look
            if e >= stop:
                break
            if prev >= 0 and (xl[e] - xl[prev]) ** 2 + (yl[e] - yl[prev]) ** 2 < m2:
                c += e - a  # back near the anchor before: not progress, the count goes on
            else:
                c = 1
            prev, a = a, e
    return peak
