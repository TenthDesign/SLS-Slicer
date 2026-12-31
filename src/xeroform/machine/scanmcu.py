"""Python reference model of the Tenth scan board firmware (Teensy 4.1: galvo DAC + laser). Simulated only.

This is the spec for ``firmware/scan/scan_core.c``. The tests compile the C and check it gives the same output as this
model, tick for tick, for the same message stream. Neither has run on a Teensy, a galvo or a laser yet: what the
simulation can and can't prove is listed in ``firmware/scan/README.md``.

One tick = one galvo sample at ``SCAN_TICK_HZ`` (100 kHz). Each tick, in this order:

1. inputs (interlock sense, bed ready) and any messages that arrived are applied, in arrival order;
2. the heartbeat watchdog is checked;
3. a start or resume that is due is taken (or dropped if an input is off);
4. a running layer advances one tick and the outputs ``(x, y, laser permille)`` are set.

The laser output is ``power`` only if ALL of: armed for this layer, interlock_ok, bed_ready, the layer passed its CRC
and bounds checks (it is LOADED/RUNNING), the state is RUNNING, the segment is a MARK, and ``power <= max_power``.
Otherwise it is 0, in the same tick.

States are ``commands.LayerState``. Rules the host relies on:

- Loading: ``layer_begin`` (refused while running or paused, if 0 segments, or more than ``max_segments``), one
  ``seg`` per segment, ``layer_commit``. Every segment is bounds-checked as it arrives (kind, ticks >= 1, power <= 1000
  and <= max_power, power 0 unless MARK, first segment a JUMP, a DWELL may not move, no mirror step above
  ``max_step`` codes per tick). Commit checks the count and the CRC-32. Any refusal discards the layer (EMPTY), and
  the rest of that layer's ``seg`` and ``layer_commit`` messages are then dropped without a fault each (one refusal
  per bad layer, not thousands).
  Loading needs ``scan_config`` first if any segment has power: before it, max_power is 0.
- ``arm(layer)`` lets the laser fire for that loaded layer only; it is dropped when the layer ends. ``layer_start``
  without arm is a dry run: the mirrors move, the laser stays off.
- ``layer_start(layer, clock)`` starts at ``clock`` (or now, if it has passed). The start is dropped, and the state
  re-reported, if interlock or bed_ready is off at that tick.
- Interlock or bed_ready dropping while RUNNING: laser off in that same tick, state PAUSED, mirrors hold. Resume needs
  both inputs back AND the host sending ``layer_start`` again (two yeses, as before the layer). On resume the board
  continues at the first JUMP at or after the interrupted segment, from where the mirrors stopped; the rest of the
  interrupted run is skipped, never marked twice, and the laser never restarts on stopped mirrors. The ``done`` count
  in the RUNNING report after a resume shows where it picked up; ``skipped`` counts what was left out. That first
  JUMP starts from where the mirrors stopped, so it can move faster than planned (laser off, and its jump delay
  follows); the same is true of a layer's first JUMP after an abort (``galvo.plan_park`` brings them home slowly).
- ``scan_config`` values outside the board's own limits are refused (REFUSE_CONFIG), and the old values stay:
  ``watchdog_ticks`` ``WATCHDOG_MIN_TICKS`` .. ``WATCHDOG_MAX_TICKS`` (1 ms .. 1 s), ``dwell_limit_ticks``
  ``DWELL_LIMIT_MIN_TICKS`` .. ``DWELL_LIMIT_MAX_TICKS`` (10 us .. 10 ms), ``dwell_move`` ``DWELL_MOVE_MIN`` ..
  ``DWELL_MOVE_MAX`` codes (galvo.py and scan_core.h hold the same numbers). No host value can switch a guard off.
- Heartbeat watchdog: while armed, running or paused, no ``heartbeat`` for more than ``watchdog_ticks`` -> fault.
- Dwell guard (needs real movement, not just a changing code): on the first lit tick the spot's position becomes the
  anchor and the count is 1. Each later lit tick adds 1 to the count, except one at least ``dwell_move`` codes
  (straight-line distance) from the anchor: that tick becomes the anchor and the count starts again at 1, unless it
  is also within ``dwell_move`` of the anchor before, in which case the count just goes on (stepping back and forth
  between two places is not progress). A tick with the laser off ends it all (count 0). A count above
  ``dwell_limit_ticks`` -> laser off in that tick, fault. Per tick that is a few subtractions, at most two squared
  distances and a compare, on six small stored values (count, anchor, the anchor before, a flag): no division, no
  table. Dithering by any amount smaller than ``dwell_move`` trips it after ``dwell_limit_ticks``; stepping between
  two points trips it after that plus the ticks before the first step (until the spot comes back, a first step looks
  like progress). A pattern that keeps reaching places ``dwell_move`` from the last two anchors in a small area (a
  ring of three points, a sweep back and forth over twice ``dwell_move``) does not trip it (galvo.py's module
  docstring has the reasoning, and ``galvo.dwell_peak`` the same count for the planner).
- Hard faults (codes below 16: watchdog, dwell, e-stop) turn the laser off in that tick, abort the layer, disarm, and
  latch: arm and layer_start are refused until a new ``scan_config`` (e-stop: until the board is reset).
- Refusals (codes 16 and up) only reject that command; a refusal during loading discards the layer being loaded.
- Clocks are u32. Comparisons are wrap-safe (half range), but the host side of the wrap is not simulated.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

import numpy as np

from .commands import SCAN, LayerState, SegKind
from .protocol import MAX_PAYLOAD
from .galvo import (
    CENTER_CODE,
    DWELL_LIMIT_MAX_TICKS,
    DWELL_LIMIT_MIN_TICKS,
    DWELL_MOVE_MAX,
    DWELL_MOVE_MIN,
    MAX_STEP_PER_TICK,
    SCAN_MAX_SEGMENTS,
    SEGMENT_FORMAT,
    WATCHDOG_MAX_TICKS,
    WATCHDOG_MIN_TICKS,
)

__all__ = [
    "FAULT_DWELL",
    "FAULT_ESTOP",
    "FAULT_WATCHDOG",
    "HARD_FAULTS",
    "REFUSE_CONFIG",
    "REFUSE_COUNT",
    "REFUSE_CRC",
    "REFUSE_LATCHED",
    "REFUSE_PROTOCOL",
    "REFUSE_SEGMENT",
    "REFUSE_STATE",
    "REFUSE_TOO_BIG",
    "ScanController",
]

MASK32 = 0xFFFFFFFF

# fault(code) values. Keep in step with firmware/scan/scan_core.h (the tests compare them).
FAULT_WATCHDOG = 1  # no heartbeat in time
FAULT_DWELL = 2  # laser on, mirrors still too long
FAULT_ESTOP = 3  # emergency_stop message
HARD_FAULTS = frozenset({FAULT_WATCHDOG, FAULT_DWELL, FAULT_ESTOP})
REFUSE_STATE = 16  # command not allowed in this state
REFUSE_CRC = 17  # layer CRC mismatch
REFUSE_SEGMENT = 18  # a segment failed its bounds checks
REFUSE_TOO_BIG = 19  # layer has more segments than the board holds
REFUSE_COUNT = 20  # wrong layer number, zero segments, or segment count mismatch
REFUSE_CONFIG = 21  # bad scan_config values, or not configured yet
REFUSE_LATCHED = 22  # a hard fault is latched
REFUSE_PROTOCOL = 23  # a payload didn't decode (unknown id, truncated, out of range)

EMPTY, LOADING, LOADED, RUNNING, PAUSED, DONE, ABORTED = (int(s) for s in LayerState)
JUMP, MARK, DWELL = (int(k) for k in SegKind)
HOST_COMMANDS = frozenset(c.name for c in SCAN if c.direction == "host")


def _interp(a: int, b: int, k: int, t: int) -> int:
    d = b - a
    q = (abs(d) * k * 2 + t) // (2 * t)
    return a + q if d >= 0 else a - q


def _due(now: int, when: int) -> bool:
    """Wrap-safe ``now >= when`` for u32 clocks less than 2**31 apart."""
    return ((now - when) & MASK32) < 0x80000000


@dataclass(slots=True)
class _Seg:
    kind: int
    x: int
    y: int
    ticks: int
    power: int


class ScanController:
    """Tick-exact model of one scan board. Drive it with ``set_inputs``, ``handle``/``feed`` and ``tick``/``run``.

    ``outbox`` collects what the board would send: ``(clock, name, params)`` with names from ``commands.SCAN``.
    """

    def __init__(self, max_segments: int = SCAN_MAX_SEGMENTS, max_step: int = MAX_STEP_PER_TICK):
        self.max_segments = int(max_segments)
        self.max_step = int(max_step)
        self.reset()

    def reset(self) -> None:
        """Power-on state: nothing configured, laser off, mirrors at mid-scale, all inputs off."""
        self.clock = 0
        self.interlock_ok = False
        self.bed_ready = False
        self.configured = False
        self.max_power = 0
        self.watchdog_ticks = 0
        self.dwell_limit = 0
        self.dwell_move = 0
        self.latched = 0
        self.estop = False
        self.state = EMPTY
        self.layer = 0
        self.expect = 0
        self.crc_expect = 0
        self.crc = 0
        self.segs: list[_Seg] = []
        self.armed = False
        self.start_pending = False
        self.start_clock = 0
        self.discard = False  # dropping the rest of a refused layer's seg / layer_commit messages silently
        self.cur = 0
        self.k = 0
        self.sx = self.sy = CENTER_CODE
        self.x = self.y = CENTER_CODE
        self.laser = 0
        self.still = 0  # the dwell count: lit ticks near the anchor (0 = laser off, nothing else below matters)
        self.ax = self.ay = 0  # dwell anchor
        self.px = self.py = 0  # the anchor before it
        self.has_prev = False
        self.last_hb = 0
        self.skipped = 0
        self.outbox: list[tuple[int, str, dict]] = []

    # ----------------------------------------------------------------------------------------------------------------
    # outputs to the host

    def _emit(self, name: str, **params) -> None:
        self.outbox.append((self.clock, name, params))

    def _report(self) -> None:
        self._emit("layer_state", layer=self.layer, state=self.state, done=self.cur)

    def _set_state(self, state: int) -> None:
        self.state = state
        self._report()

    def _fault(self, code: int) -> None:
        self.laser = 0
        self.armed = False
        self.start_pending = False
        self.latched = code
        if code == FAULT_ESTOP:
            self.estop = True
        self._emit("fault", code=code, clock=self.clock)
        if self.state in (LOADING, LOADED, RUNNING, PAUSED):
            self._set_state(ABORTED)

    def _refuse(self, code: int) -> None:
        self._emit("fault", code=code, clock=self.clock)

    def _refuse_load(self, code: int, layer: int | None = None) -> None:
        self._refuse(code)
        self.discard = True
        self.segs = []
        self.armed = False
        self.start_pending = False
        if layer is not None:
            self.layer = layer
        self.cur = 0
        self._set_state(EMPTY)

    # ----------------------------------------------------------------------------------------------------------------
    # inputs

    def set_inputs(self, interlock_ok: bool, bed_ready: bool) -> None:
        """The two hardware sense lines, as the next tick will read them."""
        self.interlock_ok = bool(interlock_ok)
        self.bed_ready = bool(bed_ready)

    def feed(self, payload: bytes) -> None:
        """One block payload of SCAN messages. A payload that doesn't decode is refused whole (REFUSE_PROTOCOL)."""
        try:
            if len(payload) > MAX_PAYLOAD:
                raise ValueError("payload longer than one block")
            msgs = SCAN.decode(payload)
        except ValueError:
            self._refuse(REFUSE_PROTOCOL)
            return
        for name, params in msgs:
            self.handle(name, params)

    def handle(self, name: str, params: dict | None = None) -> None:
        """Apply one host->board message (as decoded by ``commands.SCAN``) at the current clock."""
        p = params or {}
        if name not in HOST_COMMANDS:
            return  # board->host names and anything else: ignored, as the firmware does
        getattr(self, f"_cmd_{name}")(p)

    def _cmd_identify(self, p):
        pass  # the data dictionary reply is not in the message list yet (commands.py open item)

    def _cmd_get_clock(self, p):
        self._emit("clock", clock=self.clock)

    def _cmd_heartbeat(self, p):
        self.last_hb = self.clock

    def _cmd_emergency_stop(self, p):
        self._fault(FAULT_ESTOP)

    def _cmd_scan_config(self, p):
        if self.estop:
            return self._refuse(REFUSE_LATCHED)
        if self.armed or self.state in (RUNNING, PAUSED):
            return self._refuse(REFUSE_STATE)
        mp, wd, dl, mv = p["max_power"], p["watchdog_ticks"], p["dwell_limit_ticks"], p["dwell_move"]
        if (
            mp > 1000
            or not WATCHDOG_MIN_TICKS <= wd <= WATCHDOG_MAX_TICKS
            or not DWELL_LIMIT_MIN_TICKS <= dl <= DWELL_LIMIT_MAX_TICKS
            or not DWELL_MOVE_MIN <= mv <= DWELL_MOVE_MAX
        ):
            return self._refuse(REFUSE_CONFIG)  # out of the board's own limits: refused, the old values stay
        self.max_power, self.watchdog_ticks, self.dwell_limit, self.dwell_move = mp, wd, dl, mv
        self.configured = True
        self.latched = 0

    def _cmd_layer_begin(self, p):
        if self.state in (RUNNING, PAUSED):
            self.discard = True  # its segments follow: one refusal is enough
            return self._refuse(REFUSE_STATE)
        n = p["segments"]
        if n == 0:
            return self._refuse_load(REFUSE_COUNT, p["layer"])
        if n > self.max_segments:
            return self._refuse_load(REFUSE_TOO_BIG, p["layer"])
        self.layer, self.expect, self.crc_expect = p["layer"], n, p["crc"] & MASK32
        self.crc = 0
        self.segs = []
        self.armed = False
        self.start_pending = False
        self.discard = False
        self.cur = 0
        self.k = 0
        self._set_state(LOADING)

    def _cmd_seg(self, p):
        if self.state != LOADING:
            return None if self.discard else self._refuse(REFUSE_STATE)
        kind, x, y, ticks, power = p["kind"], p["x"], p["y"], p["ticks"], p["power"]
        if len(self.segs) >= self.expect:
            return self._refuse_load(REFUSE_COUNT)
        ok = kind in (JUMP, MARK, DWELL) and 0 <= x <= 0xFFFF and 0 <= y <= 0xFFFF and 1 <= ticks <= MASK32
        ok = ok and 0 <= power <= 1000 and power <= self.max_power
        ok = ok and (kind == MARK or power == 0)
        if ok and not self.segs:
            ok = kind == JUMP  # the first move starts from wherever the mirrors are
        elif ok:
            prev = self.segs[-1]
            if kind == DWELL:
                ok = x == prev.x and y == prev.y
            else:
                ok = abs(x - prev.x) <= self.max_step * ticks and abs(y - prev.y) <= self.max_step * ticks
        if not ok:
            return self._refuse_load(REFUSE_SEGMENT)
        self.segs.append(_Seg(kind, x, y, ticks, power))
        self.crc = zlib.crc32(struct.pack(SEGMENT_FORMAT, kind, x, y, ticks, power), self.crc)

    def _cmd_layer_commit(self, p):
        if self.state != LOADING:
            if self.discard:
                self.discard = False  # end of the refused layer's stream
                return None
            return self._refuse(REFUSE_STATE)
        if p["layer"] != self.layer or len(self.segs) != self.expect:
            return self._refuse_load(REFUSE_COUNT)
        if self.crc & MASK32 != self.crc_expect:
            return self._refuse_load(REFUSE_CRC)
        self._set_state(LOADED)

    def _start_checks(self, layer: int) -> int:
        if self.estop or self.latched:
            return REFUSE_LATCHED
        if not self.configured:
            return REFUSE_CONFIG
        if self.state not in (LOADED, PAUSED):
            return REFUSE_STATE
        if layer != self.layer:
            return REFUSE_COUNT
        return 0

    def _cmd_arm(self, p):
        code = self._start_checks(p["layer"])
        if code:
            return self._refuse(code)
        self.armed = True

    def _cmd_disarm(self, p):
        self.armed = False

    def _cmd_layer_start(self, p):
        code = self._start_checks(p["layer"])
        if code:
            return self._refuse(code)
        self.start_pending = True
        self.start_clock = p["clock"]

    def _cmd_abort(self, p):
        self.laser = 0
        self.armed = False
        self.start_pending = False
        if self.state in (LOADING, LOADED, RUNNING, PAUSED):
            self._set_state(ABORTED)

    # ----------------------------------------------------------------------------------------------------------------
    # the tick

    def tick(self) -> tuple[int, int, int]:
        """Run one tick at ``self.clock`` and return ``(x, y, laser_permille)``; then the clock advances."""
        laser = 0
        if (self.armed or self.state in (RUNNING, PAUSED)) and self.configured:
            if ((self.clock - self.last_hb) & MASK32) > self.watchdog_ticks:
                self._fault(FAULT_WATCHDOG)
        gates = self.interlock_ok and self.bed_ready
        if self.start_pending and self.state in (LOADED, PAUSED) and _due(self.clock, self.start_clock):
            self.start_pending = False
            if not gates:
                self._report()  # start dropped: an input is off
            elif self.state == LOADED:
                self.cur, self.k, self.sx, self.sy = 0, 0, self.x, self.y
                self.still = 0
                self._set_state(RUNNING)
            else:
                self._resume()
        if self.state == RUNNING:
            if not gates:
                self._set_state(PAUSED)
            else:
                s = self.segs[self.cur]
                self.k += 1
                nx = _interp(self.sx, s.x, self.k, s.ticks)
                ny = _interp(self.sy, s.y, self.k, s.ticks)
                if s.kind == MARK and self.armed and s.power <= self.max_power:
                    laser = s.power
                self.x, self.y = nx, ny
                if laser and self._dwell(nx, ny):
                    laser = 0
                    self.still = 0
                    self._fault(FAULT_DWELL)
                elif self.k == s.ticks:
                    self.cur += 1
                    self.k = 0
                    self.sx, self.sy = self.x, self.y
                    if self.cur == len(self.segs):
                        self.armed = False
                        self._set_state(DONE)
        if not laser:
            self.still = 0
        self.laser = laser
        out = (self.x, self.y, laser)
        self.clock = (self.clock + 1) & MASK32
        return out

    def _dwell(self, x: int, y: int) -> bool:
        """One lit tick through the dwell guard (module docstring). True: the count is over the limit."""
        m2 = self.dwell_move * self.dwell_move
        if self.still == 0:
            self.ax, self.ay, self.still, self.has_prev = x, y, 1, False
        elif (x - self.ax) ** 2 + (y - self.ay) ** 2 >= m2:
            if self.has_prev and (x - self.px) ** 2 + (y - self.py) ** 2 < m2:
                self.still += 1  # back near the anchor before: not progress
            else:
                self.still = 1
            self.px, self.py, self.has_prev = self.ax, self.ay, True
            self.ax, self.ay = x, y
        else:
            self.still += 1
        return self.still > self.dwell_limit

    def _resume(self) -> None:
        j = self.cur
        while j < len(self.segs) and self.segs[j].kind != JUMP:
            j += 1
        self.skipped += j - self.cur
        self.cur, self.k, self.sx, self.sy = j, 0, self.x, self.y
        self.still = 0
        if j == len(self.segs):
            self.armed = False
            self._set_state(DONE)
        else:
            self._set_state(RUNNING)

    def run(self, ticks: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """``ticks`` ticks with no new inputs or messages: per-tick ``x``, ``y``, ``laser`` arrays (int64)."""
        out = np.empty((int(ticks), 3), np.int64)
        for i in range(int(ticks)):
            out[i] = self.tick()
        return out[:, 0], out[:, 1], out[:, 2]

    def run_script(self, events, total_ticks: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Replay ``events`` = ``[(tick, "inputs", (interlock, bed)) | (tick, "payload", bytes) |
        (tick, "msg", (name, params))]`` (sorted by tick) from the current clock for ``total_ticks`` ticks.

        Events at tick t apply before tick t runs, in list order. This is what ``firmware/scan/host_harness.c``
        does with a script file.
        """
        out = np.empty((int(total_ticks), 3), np.int64)
        evs = sorted(enumerate(events), key=lambda e: (e[1][0], e[0]))
        i = 0
        for t in range(int(total_ticks)):
            while i < len(evs) and evs[i][1][0] <= t:
                _, (_, what, data) = evs[i]
                if what == "inputs":
                    self.set_inputs(*data)
                elif what == "payload":
                    self.feed(data)
                elif what == "msg":
                    self.handle(*data)
                else:
                    raise ValueError(f"unknown event {what!r}")
                i += 1
            out[t] = self.tick()
        return out[:, 0], out[:, 1], out[:, 2]
