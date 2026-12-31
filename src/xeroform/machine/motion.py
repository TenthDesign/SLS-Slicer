"""Stepper motion for Tenth: the build bed, the feed bed and the two recoater motors.

The host plans every move and the motion board (STM32F446 on the BTT Octopus) only replays timed steps.
This follows the design Klipper documents, re-implemented here from its documentation (Klipper is GPLv3,
this file is MIT and copies none of its code):

- A move is a trapezoid: accelerate at a constant rate, cruise, decelerate. A short move that can't reach its
  cruise speed is a triangle. https://www.klipper3d.org/Kinematics.html
- Each microstep is due when the ideal position crosses the half-way point between two steps, so the motor is
  always on the step nearest the ideal position. This is how Klipper's iterative solver places steps
  (klippy/chelper/itersolve.c, read at https://the-tk.com/cgit/kutter/plain/klippy/chelper/itersolve.c).
- Step times are packed into `queue_step(interval, count, add)` commands. The board makes `count` steps; the
  first comes `interval` ticks after the stepper's previous step, and `add` is added to the interval after every
  step. https://www.klipper3d.org/MCU_Commands.html and https://www.klipper3d.org/Code_Overview.html
- Each packed step may come early by up to `max_error` (25 us by default, or half the gap to the previous ideal
  step if that is less) and is never late. That window is the one Klipper's stepcompress keeps, as described at
  https://klipper.discourse.group/t/improved-stepcompress-implementation/3203 and in the source description at
  https://the-tk.com/cgit/kutter/plain/klippy/chelper/stepcompress.c. The search used here is our own: for a
  given `add` the best interval and the longest run follow from running min/max bounds, and `add` is bisected.

Positions are whole microsteps. A bed homes down onto its sensor, which is 0 mm; up is positive.

What this proves and what it doesn't: the tests show that every packed step lands inside its window, that the
step count is exact, and that positions never drift over a long job. None of this has run on a motor. Missed
steps, resonance, a driver's minimum step pulse and the board's own timer jitter can only be checked on a bench.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

MOTION_HZ = 180_000_000  # STM32F446 tick rate on the Octopus, per the machine spec
MAX_ERROR_S = 25e-6  # Klipper's default max_stepper_error
MAX_COUNT = 65535  # queue_step count is a u16
MAX_ADD = 32767  # queue_step add is an i16; the spec keeps it symmetric
MAX_INTERVAL = 2**31 - 1  # an interval stays below 2^31, as Klipper's stepcompress requires
CLOCK_DIFF_MAX = 3 << 28  # longest gap a plan chains across; beyond it the plan resets the step clock (Klipper's)
CLOCK_MASK = 0xFFFF_FFFF  # board clocks are u32 on the wire; the host keeps 64-bit clocks, as Klipper does

_K = np.arange(1, MAX_COUNT + 1, dtype=np.int64)  # step number in a command, 1..count
_TRI = _K * (_K - 1) // 2  # how many `add`s step k has picked up


class MotionError(ValueError):
    """A move can't be planned or isn't allowed. The message says why."""


# ---------------------------------------------------------------- trapezoid


def _finite(name: str, v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float, np.integer, np.floating)) or not math.isfinite(v):
        raise MotionError(f"{name} must be a normal number, not {v!r}.")
    return float(v)


@dataclass(frozen=True)
class Trapezoid:
    """Constant-acceleration move of `distance` mm: speed up from v_start, cruise, slow down to v_end.

    If the move is too short to reach v_max, the cruise speed is the highest it can reach and the move is a
    triangle. Units are mm, mm/s and mm/s^2. Pure maths: nothing here has driven a motor.
    """

    distance: float
    v_max: float
    accel: float
    v_start: float = 0.0
    v_end: float = 0.0
    v_cruise: float = field(init=False)
    t_accel: float = field(init=False)
    t_cruise: float = field(init=False)
    t_decel: float = field(init=False)
    d_accel: float = field(init=False)
    d_cruise: float = field(init=False)
    d_decel: float = field(init=False)

    def __post_init__(self):
        d = _finite("distance", self.distance)
        vm = _finite("v_max", self.v_max)
        a = _finite("accel", self.accel)
        vs = _finite("v_start", self.v_start)
        ve = _finite("v_end", self.v_end)
        if d < 0:
            raise MotionError("A move's distance can't be below 0; the direction is the stepper's business.")
        if vm <= 0 or a <= 0:
            raise MotionError("Speed and acceleration must be above 0.")
        if not (0 <= vs <= vm and 0 <= ve <= vm):
            raise MotionError(f"Start and end speeds must be from 0 to {vm:g} mm/s.")
        if abs(ve * ve - vs * vs) > 2 * a * d * (1 + 1e-9) + 1e-12:
            raise MotionError(f"A {d:g} mm move can't change speed from {vs:g} to {ve:g} mm/s at {a:g} mm/s^2.")
        vc = max(vs, ve, min(vm, math.sqrt((2 * a * d + vs * vs + ve * ve) / 2)))
        da = (vc * vc - vs * vs) / (2 * a)
        dd = (vc * vc - ve * ve) / (2 * a)
        dc = max(0.0, d - da - dd)
        if da + dd > d:  # rounding on a triangle: give the tiny excess back to the decel side
            dd = max(0.0, d - da)
        put = object.__setattr__
        for k, v in (("distance", d), ("v_max", vm), ("accel", a), ("v_start", vs), ("v_end", ve)):
            put(self, k, v)
        put(self, "v_cruise", vc)
        put(self, "d_accel", da)
        put(self, "d_cruise", dc)
        put(self, "d_decel", dd)
        put(self, "t_accel", (vc - vs) / a)
        put(self, "t_cruise", dc / vc if vc > 0 else 0.0)
        put(self, "t_decel", (vc - ve) / a)

    @property
    def duration(self) -> float:
        return self.t_accel + self.t_cruise + self.t_decel

    def time_at(self, d):
        """Seconds from the start until the move has covered `d` mm. Takes a number or an array."""
        x = np.asarray(d, dtype=float)
        tol = 1e-9 * max(1.0, self.distance)
        if not np.isfinite(x).all() or (x < -tol).any() or (x > self.distance + tol).any():
            raise MotionError(f"Distances along this move must be from 0 to {self.distance:g} mm.")
        x = np.clip(x, 0.0, self.distance)
        vs, vc, a = self.v_start, self.v_cruise, self.accel
        xa = np.minimum(x, self.d_accel)
        den = vs + np.sqrt(vs * vs + 2 * a * xa)  # 2x / (v + sqrt(v^2 + 2ax)) avoids cancellation
        t = np.divide(2 * xa, den, out=np.zeros_like(xa), where=den > 0)
        if self.d_cruise > 0:
            t = t + np.clip(x - self.d_accel, 0.0, self.d_cruise) / vc
        xd = np.clip(x - self.d_accel - self.d_cruise, 0.0, self.d_decel)
        den = vc + np.sqrt(np.maximum(vc * vc - 2 * a * xd, 0.0))
        t = t + np.divide(2 * xd, den, out=np.zeros_like(xd), where=den > 0)
        return float(t) if t.ndim == 0 else t

    def position_at(self, t):
        """Distance covered (mm) after `t` seconds; clamped to the move. Takes a number or an array."""
        t = np.clip(np.asarray(t, dtype=float), 0.0, self.duration)
        vs, vc, a = self.v_start, self.v_cruise, self.accel
        ta = np.minimum(t, self.t_accel)
        x = vs * ta + 0.5 * a * ta * ta
        tc = np.clip(t - self.t_accel, 0.0, self.t_cruise)
        x = x + vc * tc
        td = np.clip(t - self.t_accel - self.t_cruise, 0.0, self.t_decel)
        x = np.minimum(x + vc * td - 0.5 * a * td * td, self.distance)
        return float(x) if x.ndim == 0 else x

    def velocity_at(self, t):
        """Speed (mm/s) after `t` seconds. Takes a number or an array."""
        t = np.clip(np.asarray(t, dtype=float), 0.0, self.duration)
        v = np.where(
            t < self.t_accel,
            self.v_start + self.accel * t,
            np.where(
                t < self.t_accel + self.t_cruise,
                self.v_cruise,
                self.v_cruise - self.accel * (t - self.t_accel - self.t_cruise),
            ),
        )
        v = np.maximum(v, 0.0)
        return float(v) if v.ndim == 0 else v


# ---------------------------------------------------------------- ideal step times


def max_error_ticks(hz: int, seconds: float = MAX_ERROR_S) -> int:
    """`seconds` of allowed step error as whole board ticks (25 us at 180 MHz is 4500)."""
    return int(math.floor(_finite("max error", seconds) * hz + 1e-9))


def _whole_steps(x: float, what: str = "The move") -> int:
    n = round(x)
    if abs(x - n) > 1e-6:
        raise MotionError(f"{what} is {x:.6g} microsteps, not a whole number.")
    return int(n)


@functools.lru_cache(maxsize=512)
def _relative_clocks(n: int, steps_per_mm: float, trap: Trapezoid, hz: int) -> np.ndarray:
    pos = (np.arange(1, n + 1, dtype=float) - 0.5) / steps_per_mm  # half-step crossings, like Klipper's solver
    rel = np.rint(np.asarray(trap.time_at(np.minimum(pos, trap.distance))) * hz).astype(np.int64)
    rel.setflags(write=False)
    return rel


def ideal_step_clocks(distance_mm: float, steps_per_mm: float, trap: Trapezoid, start_clock: int, hz: int):
    """Board clock (int64) of every microstep of a move that starts at `start_clock`.

    Step k (1-based) is due when the move has covered (k - 0.5) microsteps, rounded to the nearest tick.
    `distance_mm` must be a whole number of microsteps and match `trap.distance`.
    """
    dist = abs(_finite("distance", distance_mm))
    spm = _finite("steps_per_mm", steps_per_mm)
    if spm <= 0:
        raise MotionError("steps_per_mm must be above 0.")
    if abs(dist - trap.distance) > 1e-9 * max(1.0, dist):
        raise MotionError(f"The move is {dist:g} mm but its speed profile is for {trap.distance:g} mm.")
    n = _whole_steps(dist * spm)
    if n == 0:
        return np.empty(0, dtype=np.int64)
    return int(start_clock) + _relative_clocks(n, spm, trap, int(hz))


# ---------------------------------------------------------------- step compression


def step_windows(clocks, start_clock: int, max_error: int) -> tuple[np.ndarray, np.ndarray]:
    """Earliest and latest allowed clock for each step: [ideal - min(max_error, gap/2), ideal].

    `gap` is the ticks since the previous ideal step (or since `start_clock` for the first). Raises MotionError
    if the steps aren't strictly after `start_clock` and each other, or if a gap is too long for one interval.
    """
    c = np.asarray(clocks, dtype=np.int64)
    if c.ndim != 1:
        raise MotionError("Step clocks must be a flat list.")
    if isinstance(max_error, bool) or not isinstance(max_error, (int, np.integer)) or max_error < 0:
        raise MotionError("max_error must be a whole number of ticks, 0 or more.")
    if not c.size:
        return c, c
    gaps = np.diff(c, prepend=np.int64(start_clock))
    if (gaps < 1).any():
        raise MotionError("Steps must come after the start clock and at least one tick apart.")
    if (gaps > MAX_INTERVAL).any():
        raise MotionError(f"A gap between steps is over {MAX_INTERVAL} ticks: too slow for one queue_step interval.")
    return c - np.minimum(int(max_error), gaps // 2), c


def _try_add(add: int, lo: np.ndarray, hi: np.ndarray) -> tuple[int, int, bool | None]:
    """Longest run of steps one (interval, add) can hit, the latest such interval, and which way add should go.

    lo/hi are windows relative to the previous step. Step k lands at k*interval + add*k(k-1)/2, so each step
    bounds the interval to [ceil((lo - add*tri)/k), floor((hi - add*tri)/k)]; the run lasts while the running
    max of the lower bounds stays at or below the running min of the upper bounds.
    """
    w = lo.size
    k, tri = _K[:w], _TRI[:w]
    shift = add * tri
    lower = -((shift - lo) // k)  # ceil division
    upper = (hi - shift) // k
    lmax = np.maximum(np.maximum.accumulate(lower), 1)
    umin = np.minimum(np.minimum.accumulate(upper), MAX_INTERVAL)
    bad = lmax > umin
    if not bad[-1]:
        return w, int(umin[-1]), None
    f = int(np.argmax(bad))  # f >= 1: the first step alone always fits (its window is never empty)
    # Step f broke the run. If it wants a bigger interval than an earlier step allows, later steps need to come
    # later: raise add. If it wants a smaller one, lower add.
    want_more = int(lower[f]) - int(umin[f - 1])
    want_less = int(lmax[f - 1]) - int(upper[f])
    return f, int(umin[f - 1]), want_more > want_less


def _longest_run(lo: np.ndarray, hi: np.ndarray) -> tuple[int, int, int]:
    """(interval, count, add) covering as many of the first steps as one command can."""
    low_a, high_a = -MAX_ADD, MAX_ADD
    if lo.size >= 2:  # steps 1 and 2 land at interval and 2*interval + add, which bounds add
        low_a = max(low_a, int(lo[1]) - 2 * int(hi[0]))
        high_a = min(high_a, int(hi[1]) - 2 * int(lo[0]))
    if low_a > high_a:
        return int(min(hi[0], MAX_INTERVAL)), 1, 0
    a = min(max(0, low_a), high_a)
    best = None
    while True:
        count, interval, up = _try_add(a, lo, hi)
        if best is None or count > best[0] or (count == best[0] and abs(a) < abs(best[2])):
            best = (count, interval, a)
        if up is None:
            break
        if up:
            low_a = a + 1
        else:
            high_a = a - 1
        if low_a > high_a:
            break
        a = (low_a + high_a) // 2
    count, interval, add = best
    return interval, count, add


def compress(clocks, start_clock: int, max_error: int) -> list[tuple[int, int, int]]:
    """Pack step clocks into queue_step (interval, count, add) commands.

    Every packed step lands in [ideal - min(max_error, gap/2), ideal]: up to max_error early, never late.
    count <= 65535, |add| <= 32767, 1 <= interval < 2^31. The result is expanded and checked before it is
    returned, like Klipper's own check of each command.
    """
    lo, hi = step_windows(clocks, start_clock, max_error)
    n, pos, last = lo.size, 0, int(start_clock)
    cmds: list[tuple[int, int, int]] = []
    width = 64  # look-ahead; grows when a command fills it, so short runs stay cheap
    while pos < n:
        cap = min(n - pos, MAX_COUNT)
        w = min(cap, width)
        while True:
            interval, count, add = _longest_run(lo[pos : pos + w] - last, hi[pos : pos + w] - last)
            if count < w or w == cap:
                break
            w = min(cap, w * 8)
        width = max(64, 4 * count)
        cmds.append((interval, count, add))
        last += count * interval + add * (count * (count - 1) // 2)
        pos += count
    got = expand(start_clock, cmds)
    if got.size != n or (got < lo).any() or (got > hi).any():
        raise MotionError("Step compression check failed: a step left its window. This is a bug; please report it.")
    return cmds


def check_command(interval, count, add) -> None:
    """Raise MotionError unless (interval, count, add) is a queue_step the board can run as intended."""
    for name, v in (("interval", interval), ("count", count), ("add", add)):
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)):
            raise MotionError(f"queue_step {name} must be a whole number, not {v!r}.")
    if not 1 <= count <= MAX_COUNT:
        raise MotionError(f"queue_step count must be from 1 to {MAX_COUNT}, not {count}.")
    if not -MAX_ADD <= add <= MAX_ADD:
        raise MotionError(f"queue_step add must be from -{MAX_ADD} to {MAX_ADD}, not {add}.")
    if not 1 <= interval <= MAX_INTERVAL:
        raise MotionError(f"queue_step interval must be from 1 to {MAX_INTERVAL}, not {interval}.")
    final = int(interval) + (int(count) - 1) * int(add)
    if not 1 <= final <= MAX_INTERVAL:
        raise MotionError(f"queue_step interval would reach {final} ticks after {count} steps.")


def expand(start_clock: int, cmds) -> np.ndarray:
    """The board's view: replay queue_step commands into absolute step clocks (int64)."""
    out, last = [], int(start_clock)
    for interval, count, add in cmds:
        check_command(interval, count, add)
        t = last + _K[:count] * int(interval) + int(add) * _TRI[:count]
        out.append(t)
        last = int(t[-1])
    return np.concatenate(out) if out else np.empty(0, dtype=np.int64)


@functools.lru_cache(maxsize=512)
def _cached_cmds(n: int, spm: float, trap: Trapezoid, hz: int, max_error: int, offset: int) -> tuple:
    rel = _relative_clocks(n, spm, trap, hz) + offset
    return tuple(compress(rel, 0, max_error))


# ---------------------------------------------------------------- plans and steppers


@dataclass(frozen=True)
class Plan:
    """One move of one stepper, ready for the motion board.

    dir: +1 = position grows, -1 = shrinks, 0 = no move. steps: microsteps moved (0 or more).
    cmds: queue_step (interval, count, add); the first interval counts from base_clock.
    reset_clock: if set, the plan starts with reset_step_clock(reset_clock) and base_clock equals it.
    send_after: the board must not get this plan's reset_step_clock before its clock passes this tick (the
    previous plan's last step). Klipper's firmware refuses a clock reset while a stepper still has queued
    steps, and Klipper's host holds such a message back the same way.
    Clocks here are 64-bit host clocks; messages() sends the low 32 bits.
    """

    dir: int
    cmds: tuple[tuple[int, int, int], ...]
    end_clock: int
    steps: int
    oid: int = 0
    stepper: str = ""
    start_clock: int = 0
    base_clock: int = 0
    reset_clock: int | None = None
    send_after: int | None = None
    start_steps: int | None = None
    end_steps: int | None = None
    duration: float = 0.0
    homing: bool = False

    def step_clocks(self) -> np.ndarray:
        return expand(self.base_clock, self.cmds)

    @property
    def last_step_clock(self) -> int | None:
        if not self.cmds:
            return None
        last = self.base_clock
        for interval, count, add in self.cmds:
            last += count * interval + add * (count * (count - 1) // 2)
        return last

    def messages(self) -> list[tuple[str, dict]]:
        """MOTION messages for this plan, in order: reset_step_clock (if any), set_next_step_dir, queue_step..."""
        if not self.steps:
            return []
        out = []
        if self.reset_clock is not None:
            out.append(("reset_step_clock", {"oid": self.oid, "clock": self.reset_clock & CLOCK_MASK}))
        out.append(("set_next_step_dir", {"oid": self.oid, "dir": 1 if self.dir > 0 else 0}))
        out += [("queue_step", {"oid": self.oid, "interval": i, "count": c, "add": a}) for i, c, a in self.cmds]
        return out


class Stepper:
    """One stepper motor: position in whole microsteps, travel limits and an optional one-way lock.

    direction_lock: None, +1 or -1. During a print the build bed only goes down (-1) and the feed bed only up
    (+1), so each lead-screw nut stays pushed one way. A move the other way needs override=True (setup and
    unloading); homing is always allowed. Moves are refused until the stepper is homed or set_position_mm()
    is called. Planning a move commits it: the position is where the motor will be once the board has run it.
    """

    def __init__(
        self,
        name: str,
        oid: int,
        steps_per_mm: float,
        min_mm: float,
        max_mm: float,
        max_v: float,
        max_a: float,
        direction_lock: int | None = None,
        *,
        invert: bool = False,
        max_error_s: float = MAX_ERROR_S,
    ):
        if not isinstance(oid, int) or isinstance(oid, bool) or not 0 <= oid <= 255:
            raise MotionError(f"{name}: oid must be 0 to 255.")
        self.name, self.oid, self.invert = str(name), oid, bool(invert)
        self.steps_per_mm = _finite(f"{name} steps_per_mm", steps_per_mm)
        self.min_mm, self.max_mm = _finite(f"{name} min_mm", min_mm), _finite(f"{name} max_mm", max_mm)
        self.max_v, self.max_a = _finite(f"{name} max_v", max_v), _finite(f"{name} max_a", max_a)
        self.max_error_s = _finite(f"{name} max_error_s", max_error_s)
        if self.steps_per_mm <= 0 or self.max_v <= 0 or self.max_a <= 0 or self.max_error_s < 0:
            raise MotionError(f"{name}: steps_per_mm, max_v and max_a must be above 0, max_error_s 0 or more.")
        if self.max_mm <= self.min_mm:
            raise MotionError(f"{name}: max_mm must be above min_mm.")
        if direction_lock not in (None, 1, -1) or isinstance(direction_lock, bool):
            raise MotionError(f"{name}: direction_lock must be None, +1 or -1.")
        self.direction_lock = direction_lock
        self.min_steps = math.ceil(self.min_mm * self.steps_per_mm - 1e-6)
        self.max_steps = math.floor(self.max_mm * self.steps_per_mm + 1e-6)
        self.position_steps: int | None = None  # None: not homed
        self.busy_until = 0  # end clock of the last planned move
        self.last_step_clock: int | None = None  # None: the next plan resets the step clock
        self.hz: int | None = None
        self.last_dir = 0
        self._run: int | None = 0  # microsteps moved in last_dir since the last reversal; None = homed onto a stop

    # ---- state

    @property
    def homed(self) -> bool:
        return self.position_steps is not None

    @property
    def position_mm(self) -> float | None:
        return None if self.position_steps is None else self.position_steps / self.steps_per_mm

    def steps_for_mm(self, mm: float) -> int:
        """Nearest whole microstep to `mm`."""
        return round(_finite(f"{self.name} position", mm) * self.steps_per_mm)

    def set_position_mm(self, mm: float, clock: int | None = None) -> None:
        """Say where the motor is (after its switch triggered). `clock`: when it stopped; later moves start after."""
        steps = self.steps_for_mm(mm)
        if not self.min_steps <= steps <= self.max_steps:
            raise MotionError(f"{self.name}: {mm:g} mm is outside {self.min_mm:g} to {self.max_mm:g} mm.")
        self.position_steps = steps
        self.last_step_clock = None  # the board cleared its queue; the next plan resets the clock
        if clock is not None:
            self.busy_until = int(clock)

    def lose_position(self) -> None:
        """After an e-stop, shutdown or motor off: the position is unknown until the next homing."""
        self.position_steps = None
        self.last_step_clock = None
        self.last_dir, self._run = 0, 0

    def nut_loaded(self, direction: int, slack_steps: int = 0) -> bool:
        """True if the last moves went `direction` for at least `slack_steps` microsteps since a reversal."""
        if self.last_dir != direction:
            return False
        return self._run is None or self._run >= slack_steps

    def config_message(self) -> tuple[str, dict]:
        return ("config_stepper", {"oid": self.oid, "invert_dir": int(self.invert)})

    # ---- planning

    def _speed(self, v, a) -> tuple[float, float]:
        v = self.max_v if v is None else _finite(f"{self.name} speed", v)
        a = self.max_a if a is None else _finite(f"{self.name} accel", a)
        if not 0 < v <= self.max_v * (1 + 1e-12):
            raise MotionError(f"{self.name}: speed {v:g} mm/s must be above 0 and at most {self.max_v:g}.")
        if not 0 < a <= self.max_a * (1 + 1e-12):
            raise MotionError(f"{self.name}: acceleration {a:g} mm/s^2 must be above 0 and at most {self.max_a:g}.")
        return min(v, self.max_v), min(a, self.max_a)

    def _clock(self, start_clock, hz) -> tuple[int, int]:
        if isinstance(hz, bool) or not isinstance(hz, (int, np.integer)) or hz <= 0:
            raise MotionError(f"{self.name}: hz must be a whole number above 0.")
        if self.hz is not None and hz != self.hz:
            raise MotionError(f"{self.name}: planned at {self.hz} Hz before, now {hz} Hz.")
        if isinstance(start_clock, bool) or not isinstance(start_clock, (int, np.integer)) or start_clock < 0:
            raise MotionError(f"{self.name}: start_clock must be a whole number, 0 or more.")
        if start_clock < self.busy_until:
            raise MotionError(
                f"{self.name}: a move can't start at clock {start_clock}; the last one runs until {self.busy_until}."
            )
        return int(start_clock), int(hz)

    def _make(self, delta: int, start_clock: int, hz: int, v: float, a: float, homing: bool) -> Plan:
        n, d = abs(delta), (delta > 0) - (delta < 0)
        start = self.position_steps
        end = None if start is None or homing else start + delta
        if n == 0:
            return Plan(0, (), start_clock, 0, self.oid, self.name, start_clock, start_clock, None, None, start, end)
        trap = Trapezoid(n / self.steps_per_mm, v, a)
        rel = _relative_clocks(n, self.steps_per_mm, trap, hz)
        err = max_error_ticks(hz, self.max_error_s)
        last = self.last_step_clock
        if last is not None and not homing and start_clock + int(rel[0]) - last <= CLOCK_DIFF_MAX:
            base, reset, after = last, None, None  # chain on from the previous plan's last step
        else:
            base, reset, after = start_clock, start_clock, last
        cmds = _cached_cmds(n, self.steps_per_mm, trap, hz, err, start_clock - base)
        end_clock = start_clock + int(round(trap.duration * hz))
        return Plan(d, cmds, end_clock, n, self.oid, self.name, start_clock, base, reset, after, start, end,
                    trap.duration, homing)  # fmt: skip

    def _commit(self, plan: Plan, hz: int) -> None:
        self.hz = int(hz)
        if plan.steps:
            self.last_step_clock = plan.last_step_clock
            self.busy_until = plan.end_clock
            if plan.dir == self.last_dir and self._run is not None:
                self._run += plan.steps
            elif plan.dir != self.last_dir:
                self.last_dir, self._run = plan.dir, plan.steps
        if plan.homing:
            self.position_steps = None
            self.last_step_clock = None  # the switch stops the motor somewhere inside the plan
            self._run = None  # pushed onto its stop: the nut is loaded toward min
        else:
            self.position_steps = plan.end_steps

    def _prepare(self, target_steps: int, start_clock, hz, v, a, override: bool) -> Plan:
        start_clock, hz = self._clock(start_clock, hz)
        if self.position_steps is None:
            raise MotionError(f"{self.name} isn't homed: home it (or set its position) before moving it.")
        if isinstance(target_steps, bool) or not isinstance(target_steps, (int, np.integer)):
            raise MotionError(f"{self.name}: target must be a whole number of microsteps.")
        target_steps = int(target_steps)
        if not self.min_steps <= target_steps <= self.max_steps:
            raise MotionError(
                f"{self.name}: {target_steps / self.steps_per_mm:g} mm is outside its travel "
                f"({self.min_mm:g} to {self.max_mm:g} mm)."
            )
        delta = target_steps - self.position_steps
        if self.direction_lock and delta * self.direction_lock < 0 and not override:
            way = "down" if self.direction_lock < 0 else "up"
            raise MotionError(
                f"{self.name} only moves {way} during a print (asked to go from "
                f"{self.position_mm:g} to {target_steps / self.steps_per_mm:g} mm)."
            )
        v, a = self._speed(v, a)
        return self._make(delta, start_clock, hz, v, a, homing=False)

    def plan_steps(self, target_steps: int, start_clock: int, hz: int, v=None, a=None, override=False) -> Plan:
        """Move to an absolute position in microsteps. Raises MotionError (and changes nothing) if not allowed."""
        plan = self._prepare(target_steps, start_clock, hz, v, a, override)
        self._commit(plan, hz)
        return plan

    def plan(self, target_mm: float, start_clock: int, hz: int, v=None, a=None, override=False) -> Plan:
        """Move to `target_mm` (rounded to the nearest microstep) at up to v mm/s and a mm/s^2 (default: max)."""
        return self.plan_steps(self.steps_for_mm(target_mm), start_clock, hz, v, a, override)

    def home_plan(self, start_clock: int, hz: int, distance_mm: float | None = None, v=None, a=None) -> Plan:
        """A long move toward min for homing; the board's endstop_home stops it at the switch.

        distance_mm defaults to 1.5x the travel, so the switch is reached from anywhere. Always allowed, whatever
        the direction lock. Afterwards the position is unknown until set_position_mm() is called. If the switch
        never triggers, the motor stops at the end of this move and the caller must treat that as a fault.
        """
        start_clock, hz = self._clock(start_clock, hz)
        dist = 1.5 * (self.max_mm - self.min_mm) if distance_mm is None else _finite("homing distance", distance_mm)
        if dist <= 0:
            raise MotionError(f"{self.name}: the homing distance must be above 0.")
        v, a = self._speed(v, a)
        plan = self._make(-max(1, round(dist * self.steps_per_mm)), start_clock, hz, v, a, homing=True)
        self._commit(plan, hz)
        return plan


def homing_messages(
    plan: Plan, endstop_oid: int, hz: int, *, sample_s: float = 15e-6, sample_count: int = 4, pin_value: int = 1
) -> list[tuple[str, dict]]:
    """endstop_home for `plan`'s stepper, then the plan's own messages.

    pin_value=1: Tenth's slot sensors read high when blocked or when a wire is cut (pull-up), so both stop the
    motor. sample_count samples, sample_s apart, must agree. Values are ours; tune them on the real sensors.
    """
    if not plan.homing:
        raise MotionError("homing_messages needs a plan from home_plan().")
    if not 1 <= sample_count <= 255:
        raise MotionError("sample_count must be 1 to 255.")
    msg = {
        "oid": endstop_oid,
        "stepper_oid": plan.oid,
        "clock": plan.start_clock & CLOCK_MASK,
        "sample_ticks": max(1, round(sample_s * hz)),
        "sample_count": sample_count,
        "pin_value": int(pin_value),
    }
    return [("endstop_home", msg), *plan.messages()]


# ---------------------------------------------------------------- the recoater


@dataclass(frozen=True)
class Sweep:
    """A recoater pass: out to the far end (spreading powder), then back to park. One plan per motor each way."""

    out: tuple[Plan, ...]
    back: tuple[Plan, ...]
    end_clock: int


class RecoaterDrive:
    """One or two recoater motors that always get the same plan, so the roller stays square.

    Each side homes on its own switch, so a side that slipped is squared again at the next homing. Joint moves
    are refused unless every side is homed and they sit on the same microstep.
    """

    def __init__(self, sides: Sequence[Stepper]):
        sides = tuple(sides)
        if not 1 <= len(sides) <= 2:
            raise MotionError("The recoater has one or two motors.")
        first = sides[0]
        for s in sides:
            same = (s.steps_per_mm, s.min_mm, s.max_mm, s.max_v, s.max_a, s.max_error_s)
            if same != (first.steps_per_mm, first.min_mm, first.max_mm, first.max_v, first.max_a, first.max_error_s):
                raise MotionError("Both recoater motors need the same steps, travel, speed and acceleration.")
            if s.direction_lock is not None:
                raise MotionError("The recoater motors have no direction lock.")
        if len({s.oid for s in sides}) != len(sides):
            raise MotionError("Each recoater motor needs its own oid.")
        self.sides = sides

    @property
    def squared(self) -> bool:
        return all(s.homed for s in self.sides) and len({s.position_steps for s in self.sides}) == 1

    @property
    def position_mm(self) -> float | None:
        return self.sides[0].position_mm if self.squared else None

    def plan(self, target_mm: float, start_clock: int, hz: int, v=None, a=None) -> tuple[Plan, ...]:
        """The same move on every side. Raises MotionError (and moves no side) if they aren't squared."""
        if not self.squared:
            raise MotionError("The recoater sides aren't homed to the same place. Home the recoater first.")
        target = self.sides[0].steps_for_mm(target_mm)
        plans = tuple(s._prepare(target, start_clock, hz, v, a, False) for s in self.sides)
        if len({(p.cmds, p.base_clock, p.reset_clock, p.end_clock) for p in plans}) != 1:
            raise MotionError("The recoater sides would get different steps. Home the recoater again.")
        for s, p in zip(self.sides, plans):
            s._commit(p, hz)
        return plans

    def sweep(
        self, start_clock: int, hz: int, far_mm: float, sweep_v: float, return_v: float, a=None, park_mm=None
    ) -> Sweep:
        """Out to far_mm at sweep_v, then back to park_mm (default min) at return_v."""
        park = self.sides[0].min_mm if park_mm is None else park_mm
        side = self.sides[0]
        if not side.min_steps <= side.steps_for_mm(park) <= side.max_steps:
            raise MotionError(f"The recoater can't park at {park:g} mm: outside its travel.")
        out = self.plan(far_mm, start_clock, hz, sweep_v, a)
        back = self.plan(park, out[0].end_clock, hz, return_v, a)
        return Sweep(out, back, back[0].end_clock)

    def home_plans(self, start_clock: int, hz: int, distance_mm=None, v=None, a=None) -> tuple[Plan, ...]:
        """One homing move per side; each side's endstop stops only its own motor."""
        return tuple(s.home_plan(start_clock, hz, distance_mm, v, a) for s in self.sides)

    def set_home(self, side: int, clock: int | None = None, mm: float | None = None) -> None:
        """Side `side` reached its switch at `clock`: it is now at mm (default min)."""
        s = self.sides[side]
        s.set_position_mm(s.min_mm if mm is None else mm, clock)


# ---------------------------------------------------------------- the printer's axes and layers


@dataclass
class MotionAxes:
    build: Stepper
    feed: Stepper
    recoater: RecoaterDrive
    slack_mm: float = 0.0  # how far a bed must run its print direction before the nut counts as loaded

    @property
    def steppers(self) -> tuple[Stepper, ...]:
        return (self.build, self.feed, *self.recoater.sides)

    def config_messages(self) -> list[tuple[str, dict]]:
        return [s.config_message() for s in self.steppers]


def _bed_spm(bed) -> float:
    return bed.steps * bed.microsteps / bed.lead


def axes_from_profile(machine, *, oids: Sequence[int] = (0, 1, 2, 3), max_error_s: float = MAX_ERROR_S) -> MotionAxes:
    """Steppers for a MachineProfile: build bed locked down, feed bed locked up, 1 or 2 recoater motors."""
    machine.validate()
    b, f, r = machine.build, machine.feed, machine.recoater
    build = Stepper("build_bed", oids[0], _bed_spm(b), 0.0, b.travel, b.speed, b.accel, -1,
                    invert=b.invert, max_error_s=max_error_s)  # fmt: skip
    feed = Stepper("feed_bed", oids[1], _bed_spm(f), 0.0, f.travel, f.speed, f.accel, +1,
                   invert=f.invert, max_error_s=max_error_s)  # fmt: skip
    spm = r.steps * r.microsteps / r.mm_per_turn
    names = ("recoater_left", "recoater_right")
    sides = [
        Stepper(
            names[i],
            oids[2 + i],
            spm,
            0.0,
            r.travel,
            max(r.sweep_speed, r.return_speed),
            r.accel,
            invert=r.invert[i],
            max_error_s=max_error_s,
        )  # fmt: skip
        for i in range(r.motors)
    ]
    return MotionAxes(build, feed, RecoaterDrive(sides), machine.process.slack)


@dataclass(frozen=True)
class LayerTargets:
    """Where both beds must be for one powder layer, in absolute microsteps from their sensors."""

    number: int
    build_steps: int
    feed_steps: int
    build_full_steps: int  # full motor steps the build bed has gone down since the start
    feed_full_steps: int  # full motor steps the feed bed has gone up since the start


def _full_steps(total_mm, full_step: float, what: str, number: int) -> int:
    total = _finite(f"layer {number} {what}", total_mm)
    if total < -1e-9:
        raise MotionError(f"Layer {number}: the {what} total can't be below 0 ({total:g} mm).")
    x = total / full_step
    n = round(x)
    if abs(x - n) > 1e-6:
        raise MotionError(
            f"Layer {number}: {total:g} mm of {what} isn't a whole number of full motor steps "
            f"(one step is {full_step:g} mm)."
        )
    return int(n)


def layer_targets(machine, build_down_mm: float, feed_up_mm: float, number: int = 0) -> LayerTargets:
    """Turn a layer's totals since the start (as in the job's recoats) into whole-microstep bed targets.

    The build bed sits at build_level - build_down and the feed bed at feed_start + feed_up. Both totals must be
    whole full motor steps (see MachineProfile.layer_steps), so every layer lands on the same microstep phase
    and nothing is ever rounded. Raises MotionError otherwise, or if a bed would leave its travel.
    """
    b, f, p = machine.build, machine.feed, machine.process
    bfs = _full_steps(build_down_mm, b.full_step, "build bed travel", number)
    ffs = _full_steps(feed_up_mm, f.full_step, "feed bed travel", number)
    build = round(p.build_level * _bed_spm(b)) - bfs * b.microsteps
    feed = round(p.feed_start * _bed_spm(f)) + ffs * f.microsteps
    if build < 0:
        raise MotionError(f"Layer {number}: the build bed would go below its sensor.")
    if feed > math.floor(f.travel * _bed_spm(f) + 1e-6):
        raise MotionError(f"Layer {number}: the feed bed would go past the top of its travel ({f.travel:g} mm).")
    return LayerTargets(int(number), int(build), int(feed), bfs, ffs)


def _totals(r) -> tuple[float, float]:
    for down, up in (("build_down_mm", "feed_up_mm"), ("build_down", "feed_up")):
        if hasattr(r, down) and hasattr(r, up):
            return getattr(r, down), getattr(r, up)
    raise MotionError(f"A recoat needs build_down and feed_up totals, got {r!r}.")


def job_layer_targets(machine, recoats, layer_mm: float | None = None) -> list[LayerTargets]:
    """Check a whole job's recoats before anything heats or moves, and return every layer's targets.

    Recoats are job.Recoat (build_down/feed_up) or bundle RecoatStep (build_down_mm/feed_up_mm). Totals must
    never go back, and if layer_mm is given every layer must move exactly MachineProfile.layer_steps(layer_mm).
    """
    per_layer = None
    if layer_mm is not None:
        try:
            per_layer = machine.layer_steps(layer_mm)
        except ValueError as e:
            raise MotionError(str(e)) from e
    out, prev = [], (0, 0)
    for i, r in enumerate(recoats):
        number = getattr(r, "number", i + 1)
        if number != i + 1:
            raise MotionError(f"Recoat {i + 1} is numbered {number}: layers must count 1, 2, 3...")
        t = layer_targets(machine, *_totals(r), number)
        step = (t.build_full_steps - prev[0], t.feed_full_steps - prev[1])
        if step[0] < 0 or step[1] < 0:
            raise MotionError(f"Layer {number}: a bed total goes back. The build only goes down, the feed only up.")
        if per_layer is not None and step != per_layer:
            raise MotionError(f"Layer {number} moves {step} full steps; {layer_mm:g} mm layers move {per_layer}.")
        out.append(t)
        prev = (t.build_full_steps, t.feed_full_steps)
    return out


@dataclass(frozen=True)
class BedMoves:
    plans: tuple[Plan, ...]
    end_clock: int


def prepare_beds(axes: MotionAxes, machine, start_clock: int, hz: int) -> BedMoves:
    """After homing: take up the screw slack the way each bed moves while printing (as SLS_START does).

    Build bed: up to build_level + slack, then down to build_level. Feed bed: to feed_start - slack, then up to
    feed_start. The first leg of each is an explicit override of the direction lock. Both beds move at once.
    """
    p = machine.process
    for s in (axes.build, axes.feed):
        if not s.homed:
            raise MotionError(f"{s.name} isn't homed: home both beds before taking up the slack.")
    plans = (
        axes.build.plan(p.build_level + p.slack, start_clock, hz, override=True),
        axes.feed.plan(p.feed_start - p.slack, start_clock, hz, override=True),
    )
    plans += (
        axes.build.plan(p.build_level, plans[0].end_clock, hz),
        axes.feed.plan(p.feed_start, plans[1].end_clock, hz),
    )
    return BedMoves(plans, max(x.end_clock for x in plans))


def plan_layer_beds(
    axes: MotionAxes, targets: LayerTargets, start_clock: int, hz: int, *, sequential: bool = False
) -> BedMoves:
    """Build bed down and feed bed up to `targets`, at once (or feed after build if sequential).

    Refuses (MotionError, nothing moved) if a bed's nut isn't loaded in its print direction yet (run
    prepare_beds after homing), or if a move would go against a direction lock or out of travel.
    """
    for s, way in ((axes.build, -1), (axes.feed, +1)):
        if not s.nut_loaded(way, round(axes.slack_mm * s.steps_per_mm)):
            raise MotionError(f"{s.name}: take up the screw slack first (prepare_beds), so layer moves are exact.")
    build = axes.build._prepare(targets.build_steps, start_clock, hz, None, None, False)
    feed_start = build.end_clock if sequential else start_clock
    feed = axes.feed._prepare(targets.feed_steps, feed_start, hz, None, None, False)
    for s, p in ((axes.build, build), (axes.feed, feed)):
        s._commit(p, hz)
    return BedMoves((build, feed), max(build.end_clock, feed.end_clock))
