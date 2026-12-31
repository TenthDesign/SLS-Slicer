"""The whole Tenth printer as a discrete-event simulation in virtual time. SIMULATED ONLY.

Nothing in this file has run on, or been compared with, real hardware. It is the "pretend printer" the print service
(``service.py``) is tested against: the same bytes the service would write to two USB serial ports go through two
simulated boards, and the boards act on a simulated machine. Every number that describes the machine (start
positions, bin sizes, heater plants, link loss, clock drift) is a guess chosen to exercise the code.

What is simulated, and how faithfully
-------------------------------------
``LossyPipe``
    One direction of a USB link. Whole writes arrive in order after a latency (plus jitter and a byte rate), or are
    dropped, or arrive with a burst of 1 to 16 flipped bits. Bursts that short are always caught by the block CRC-16
    (``protocol.crc16_ccitt``), so the sim never delivers a damaged block that passes the CRC; real lines can, about
    once in 65536 damaged blocks. Fixed seed, so every run is the same.
``SimMotionMCU``
    The motion board (Octopus, STM32F446) as a reference model, written for this sim: there is no motion firmware
    yet. It speaks the ``commands.MOTION`` bytes through its own ``protocol.Link``. It executes ``queue_step`` /
    ``reset_step_clock`` / ``set_next_step_dir`` exactly (every microstep at its clock, vectorised with numpy),
    homes with ``endstop_home`` (sampled every ``sample_ticks``, ``sample_count`` agreeing samples stop the motor),
    schedules ``set_pwm`` and ``set_digital_out`` at their clocks, samples thermistors into ``analog_in_state``,
    and guards each heater with ``thermal.McuHeaterGuard`` (ADC window and ``max_duration``). It shuts down
    (every output to its default, every queue dropped, a ``shutdown`` message) on: no heartbeat for 1 s, a heater
    guard trip, a step or timer in the past, a clock reset while a stepper still has steps, or ``emergency_stop``.
    It drives the bed-ready wire only while no stepper has steps queued, both recoater park switches are pressed and
    the lower door is shut (the firmware half of "two yeses"). Every sensed input (door switches, e-stop contact,
    relay feedback, ...) is reported as ``endstop_state`` on each change; see ``service.BoardMap``.
``SimScanMCU``
    ``scanmcu.ScanController`` (the tick-exact reference model of the Teensy firmware) behind the ``commands.SCAN``
    bytes on its own lossy link. It ticks at 100 kHz only while a layer runs or a start is due; otherwise it skips
    ahead without changing the result (the watchdog trip tick is computed exactly). Every tick with laser output is
    logged with its mirror codes and the segment it came from.
``Simulator``
    The physical world and the event loop: virtual time jumps from one event to the next (a block arriving, a
    scheduled board action, a switch edge, an ADC sample, a host wake-up, an injected fault). Bed and carriage
    positions are whole microsteps, with a physical frame where 0 is the switch trigger point and hard stops just
    past it. Powder is a volume account (feed rise x area against build drop x area per recoater stroke).
    The laser safety chain is ``safety.HardwareChain`` and the light at the powder is ``safety.LaserGate.emitted``
    (relays AND enable AND the AND gate on sense and bed-ready). Heat is ``thermal.ThermalRig`` with the guessed
    plants. ``safety.FaultInjector`` drives ``Simulator.inject``; a few sim-only faults (sensor off its heater,
    recoater stall, one direction of a link lost) go through ``Simulator.at``.

Clocks: each board counts its own ticks from its own power-up, with a fixed offset and a drift in ppm, so the
host has to estimate them (``service.ClockSync``). Board clocks travel as u32 and wrap (every 23.9 s at 180 MHz);
the boards widen an incoming u32 to the 64-bit value nearest their own clock, as wrap-safe firmware comparisons
do, so the host must schedule within about 11.9 s of "now" on the motion board.

What this cannot show: motor torque and missed steps (beyond an injected stall), mirror dynamics, laser physics,
real thermal behaviour, USB timing, firmware interrupt latency, or anything about wiring. The bench checks that
would are listed in ``firmware/scan/README.md`` (bring-up) and ``docs/notes/machine-safety.md`` ("Proving it on
the machine").
"""

from __future__ import annotations

import heapq
import math
import random
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from .commands import MOTION, MOTION_HZ, MOTION_SHA256, SCAN, SCAN_SHA256, SCAN_TICK_HZ, LayerState
from .protocol import Link, ProtocolError
from .safety import ChainConfig, FaultKind, HardwareChain, LaserGate
from .scanmcu import ScanController
from .service import BoardMap, MotionShutdown
from .thermal import GUESSED_PLANTS, SHUTDOWN, HeaterModel, McuHeaterGuard, SensorModel, ThermalRig

__all__ = [
    "BoardClock",
    "LinkConfig",
    "LossyPipe",
    "LitTick",
    "Operator",
    "PowderModel",
    "ScanLoad",
    "SimMotionMCU",
    "SimPort",
    "SimScanMCU",
    "SimStepper",
    "Simulator",
    "Spread",
    "WorldConfig",
    "SIM_FAULTS",
    "demo_job",
    "run_print",
]

MASK32 = 0xFFFFFFFF
HALF32 = 0x80000000
RUNNING = int(LayerState.RUNNING)
PAUSED = int(LayerState.PAUSED)
INF = math.inf

# Faults the sim knows beyond safety.FaultKind (use Simulator.at / Simulator.fault; FaultInjector only takes FaultKind).
SIM_FAULTS = {
    "heater_runaway": "a thermistor falls off its heater (reads room temperature) [target: heater name]",
    "heater_stuck_on": "a heater switch fails closed: full heat whatever the duty [target: heater name]",
    "recoater_stall": "one recoater side is blocked and loses 6 mm of travel toward park [target: left or right]",
    "scan_tx_lost": "the host-to-laser-board direction of the USB link stops",
    "scan_rx_lost": "the laser-board-to-host direction of the USB link stops",
    "motion_tx_lost": "the host-to-motor-board direction of the USB link stops",
    "motion_rx_lost": "the motor-board-to-host direction of the USB link stops",
}


def _signed32(v: int) -> int:
    v &= MASK32
    return v - (1 << 32) if v & HALF32 else v


# ---------------------------------------------------------------------------------------------------------------------
# Clocks and links


@dataclass(frozen=True)
class BoardClock:
    """A board's tick counter as a function of virtual time: ``offset + t * hz * (1 + ppm / 1e6)`` (64-bit)."""

    hz: int
    ppm: float = 0.0
    offset: int = 0

    @property
    def rate(self) -> float:
        return self.hz * (1.0 + self.ppm * 1e-6)

    def ticks(self, t: float) -> int:
        """The tick running at time t."""
        return self.offset + math.floor(t * self.rate)

    def time(self, ticks: int) -> float:
        """The middle of tick ``ticks``, so ``ticks(time(c)) == c`` despite rounding."""
        return (ticks - self.offset + 0.5) / self.rate


@dataclass(frozen=True)
class LinkConfig:
    """One USB link, both directions: loss, damage, latency, jitter and byte rate (guesses for full-speed USB)."""

    drop: float = 0.0
    corrupt: float = 0.0
    latency_s: float = 0.0004
    jitter_s: float = 0.0002
    bytes_per_s: float = 1.0e6


class LossyPipe:
    """One direction of a link. ``write`` is what a ``protocol.Link`` calls; ``due(t)`` hands out what has arrived."""

    def __init__(self, name: str, now: Callable[[], float], rng: random.Random, cfg: LinkConfig):
        self.name, self._now, self._rng, self.cfg = name, now, rng, cfg
        self.queue: deque[tuple[float, bytes]] = deque()
        self.down = False  # an injected cut: everything written is lost
        self._free_at = 0.0
        self._last_t = 0.0
        self.writes = self.dropped = self.corrupted = self.lost = self.bytes = 0

    def write(self, data: bytes) -> None:
        self.writes += 1
        if self.down:
            self.lost += 1
            return
        cfg, rng = self.cfg, self._rng
        if cfg.drop and rng.random() < cfg.drop:
            self.dropped += 1
            return
        data = bytes(data)
        if cfg.corrupt and data and rng.random() < cfg.corrupt:
            data = self._damage(data)
            self.corrupted += 1
        now = self._now()
        start = max(now, self._free_at)
        self._free_at = start + len(data) / cfg.bytes_per_s
        t = max(self._free_at + cfg.latency_s + rng.random() * cfg.jitter_s, self._last_t)
        self._last_t = t
        self.bytes += len(data)
        self.queue.append((t, data))

    def _damage(self, data: bytes) -> bytes:
        """Flip one burst of 1..16 bits (always caught by CRC-16)."""
        buf = bytearray(data)
        nbits = len(buf) * 8
        length = self._rng.randint(1, min(16, nbits))
        start = self._rng.randrange(0, nbits - length + 1)
        for b in range(start, start + length):
            if b == start or b == start + length - 1 or self._rng.random() < 0.5:
                buf[b >> 3] ^= 0x80 >> (b & 7)
        return bytes(buf)

    def next_time(self) -> float:
        return self.queue[0][0] if self.queue else INF

    def due(self, t: float) -> list[bytes]:
        out = []
        q = self.queue
        while q and q[0][0] <= t:
            out.append(q.popleft()[1])
        return out


class SimPort:
    """The host end of one simulated USB serial port: ``write(bytes)`` and ``read() -> bytes``, like a real port.

    ``firmware_sha256`` is what an out-of-band firmware check would report (the MOTION/SCAN dictionaries have no
    ``identify_response`` yet); set it to something else to test that the service refuses a mismatched board.
    """

    def __init__(self, name: str, to_board: LossyPipe, firmware_sha256: str | None):
        self.name = name
        self._to_board = to_board
        self._rx = bytearray()
        self.firmware_sha256 = firmware_sha256
        self.written = 0

    def write(self, data: bytes) -> None:
        self.written += len(data)
        self._to_board.write(data)

    def read(self) -> bytes:
        if not self._rx:
            return b""
        data = bytes(self._rx)
        self._rx.clear()
        return data

    def deliver(self, data: bytes) -> None:
        self._rx += data


# ---------------------------------------------------------------------------------------------------------------------
# Motion board

_K = np.arange(1, 65536, dtype=np.int64)
_TRI = _K * (_K - 1) // 2


class SimStepper:
    """One stepper driver and what it moves.

    ``count`` is the board's own position counter (commanded direction). ``phys`` is where the axis really is, in
    microsteps above its switch's trigger point (0), between hard stops ``lo`` and ``hi``. A step moves ``phys`` by
    ``dir * polarity`` unless the driver is unpowered, the step is lost to an injected stall (``skip``), or the axis
    is against a hard stop. ``polarity`` is +1 when ``config_stepper``'s invert flag matches how the motor is wired.
    """

    def __init__(self, name: str, oid: int, phys: int, lo: int, hi: int, wiring_invert: bool = False):
        self.name, self.oid = name, oid
        self.count = 0
        self.phys = int(phys)
        self.lo, self.hi = int(lo), int(hi)
        self.wiring_invert = bool(wiring_invert)
        self.invert = False
        self.powered = True
        self.enabled = True  # driver enable pin (only the stock-Klipper board drives it; see sim_klipper)
        self.skip = 0  # injected stall: this many steps toward the switch are lost
        self.stuck_pressed = False  # injected: its switch reads pressed whatever
        self.moves: deque[list] = deque()  # [clocks (int64 array), dir, next index]
        self.base: int | None = None  # the board's step clock; None until reset_step_clock
        self.next_dir = 1
        self.upto = 0  # board clock it has been run to
        self.last_step: int | None = None
        self.steps_done = 0
        self.lost_steps = 0
        self.home_count: int | None = None  # count when a homing move last stopped it on its switch
        self.home_phys: int | None = None
        self.extent = [self.phys, self.phys]
        self.version = 0
        self._edge: tuple[int, int | None] | None = None

    @property
    def polarity(self) -> int:
        return 1 if self.invert == self.wiring_invert else -1

    @property
    def busy(self) -> bool:
        return bool(self.moves)

    def pressed(self) -> bool:
        return self.stuck_pressed or self.phys <= 0

    def drain_clock(self) -> int | None:
        return int(self.moves[-1][0][-1]) if self.moves else None

    def changed(self) -> None:
        self.version += 1

    def queue(self, interval: int, count: int, add: int, now: int) -> MotionShutdown | None:
        """Add one queue_step; returns a shutdown reason if the board must refuse it."""
        if self.base is None:
            return MotionShutdown.NO_STEP_CLOCK
        if count < 1:
            return MotionShutdown.BAD_MESSAGE
        clocks = self.base + _K[:count] * int(interval) + int(add) * _TRI[:count]
        if count > 1 and int(np.diff(clocks).min()) < 1 or int(clocks[0]) <= self.base:
            return MotionShutdown.BAD_MESSAGE
        if int(clocks[0]) < now:
            return MotionShutdown.STEP_IN_PAST
        self.moves.append([clocks, self.next_dir, 0])
        self.base = int(clocks[-1])
        self.changed()
        return None

    def stop(self) -> None:
        self.moves.clear()
        self.base = None
        self.changed()

    def _apply(self, d: int, n: int) -> None:
        self.count += d * n
        self.steps_done += n
        if not (self.powered and self.enabled):
            self.lost_steps += n
            return
        pd = d * self.polarity
        moved = n
        if pd < 0 and self.skip:
            lost = min(self.skip, n)
            self.skip -= lost
            moved -= lost
            self.lost_steps += lost
        new = self.phys + pd * moved
        clamped = min(max(new, self.lo), self.hi)
        self.lost_steps += abs(new - clamped)
        self.phys = clamped
        if clamped < self.extent[0]:
            self.extent[0] = clamped
        if clamped > self.extent[1]:
            self.extent[1] = clamped

    def run_to(self, clock: int) -> None:
        """Execute every queued step due at or before ``clock``."""
        moves = self.moves
        while moves:
            mv = moves[0]
            clocks, d, i = mv
            j = int(np.searchsorted(clocks, clock, side="right"))
            if j > i:
                self._apply(d, j - i)
                mv[2] = j
                self.last_step = int(clocks[j - 1])
            if j < len(clocks):
                break
            moves.popleft()
        if clock > self.upto:
            self.upto = clock

    def next_edge(self) -> int | None:
        """Clock of the next step at which its switch reading flips, from what is queued now (cached)."""
        e = self._edge
        if e is not None and e[0] == self.version and (e[1] is None or e[1] > self.upto):
            return e[1]
        result = None
        if not self.stuck_pressed and self.powered and self.enabled:
            state = self.phys <= 0
            p, skip = self.phys, self.skip
            for clocks, d, i in self.moves:
                n = len(clocks) - i
                if n <= 0:
                    continue
                pd = d * self.polarity
                k = _K[:n]
                eff = np.maximum(k - skip, 0) if (pd < 0 and skip) else k
                pos = np.clip(p + pd * eff, self.lo, self.hi)
                flips = np.flatnonzero((pos <= 0) != state)
                if flips.size:
                    result = int(clocks[i + int(flips[0])])
                    break
                p = int(pos[-1])
                if pd < 0:
                    skip = max(0, skip - n)
        self._edge = (self.version, result)
        return result


@dataclass
class _Pwm:
    guard: McuHeaterGuard
    name: str | None


@dataclass
class _Adc:
    sample_ticks: int
    next: int
    name: str


@dataclass
class _Homing:
    oid: int
    stepper: SimStepper
    start: int
    sample_ticks: int
    count: int
    pin_value: int
    match_since: int | None
    saw_moves: bool = False


class SimMotionMCU:
    """Reference model of the motion board firmware (planned, not written): see the module docstring."""

    def __init__(
        self,
        sim: Simulator,
        board_map: BoardMap,
        clock: BoardClock,
        to_host: LossyPipe,
        steppers: dict[int, SimStepper],
        inputs: dict[int, Callable[[], int]],
        adc_reader: Callable[[str], int],
        heartbeat_timeout_s: float = 1.0,
    ):
        self.sim, self.map, self.clock = sim, board_map, clock
        self.link = Link(MOTION, to_host.write)
        self.steppers = steppers
        self.inputs = inputs
        self.adc_reader = adc_reader
        self.hb_timeout = round(heartbeat_timeout_s * clock.hz)
        self.now = clock.ticks(0.0)
        self.shutdown_reason: MotionShutdown | None = None
        self.shutdown_clock: int | None = None
        self.pwm: dict[int, _Pwm] = {}
        self.adc: dict[int, _Adc] = {}
        self.douts: dict[int, list[int]] = {}  # oid -> [default, value]
        self.heap: list[tuple[int, int, str, int, int]] = []
        self._seq = 0
        self.homing: dict[int, _Homing] = {}
        self.reported: dict[int, int] = {}
        self.last_hb: int | None = None
        self.moves_pending = False
        self.ignored = 0
        self.protocol_errors = 0
        self.messages = 0
        self._pwm_of_adc = {a: p for _, p, a in board_map.heaters if a is not None}
        self._name_of_pwm = {p: n for n, p, _ in board_map.heaters}
        self._name_of_adc = {a: n for n, _, a in board_map.heaters if a is not None}
        self.endstop_stepper = {e: steppers[s] for s, e in board_map.stepper_endstops.items() if s in steppers}
        self._adc_cfg: dict[int, tuple[int, int, int]] = {}

    # -- clocks ---------------------------------------------------------------------------------------------------
    def widen(self, c32: int) -> int:
        return self.now + _signed32(c32 - self.now)

    def time(self, clock: int) -> float:
        return self.clock.time(clock)

    # -- outputs the world reads ----------------------------------------------------------------------------------
    def dout(self, oid: int) -> int:
        d = self.douts.get(oid)
        return 0 if d is None else d[1]

    def permit_pin(self) -> bool:
        return self.shutdown_reason is None and bool(self.dout(self.map.permit_out))

    def bed_ready_pin(self) -> bool:
        """The firmware's bed-ready rule: commanded on AND nothing queued AND both park switches AND lower door."""
        if self.shutdown_reason is not None or not self.dout(self.map.bed_ready_out):
            return False
        if any(s.busy for s in self.steppers.values()):
            return False
        for e in self.map.park_endstops:
            st = self.endstop_stepper.get(e)
            if st is None or not st.pressed():
                return False
        return bool(self.inputs[self.map.input_oid("lower_door")]())

    def duty(self, name: str) -> float:
        for p in self.pwm.values():
            if p.name == name:
                return p.guard.output / 65535.0
        return 0.0

    # -- messages -------------------------------------------------------------------------------------------------
    def receive(self, data: bytes, t: float) -> None:
        try:
            msgs = self.link.receive(data, t)
        except ProtocolError:
            self.protocol_errors += 1
            self.link.reset()
            self.shutdown(MotionShutdown.BAD_MESSAGE)
            return
        for name, p in msgs:
            self.messages += 1
            self.handle(name, p)

    def _send(self, name: str, **values) -> None:
        self.link.send(name, **values)

    def handle(self, name: str, p: dict) -> None:
        now = self.now
        if self.shutdown_reason is not None and name not in ("identify", "get_clock", "heartbeat", "query_stepper"):
            self.ignored += 1
            return
        if name == "get_clock":
            self._send("clock", clock=now & MASK32)
        elif name == "heartbeat":
            self.last_hb = now
        elif name == "identify":
            pass  # no identify_response in the MOTION dictionary yet (commands.py open item)
        elif name == "emergency_stop":
            self.shutdown(MotionShutdown.EMERGENCY_STOP)
        elif name in ("config_stepper", "set_next_step_dir", "reset_step_clock", "queue_step", "query_stepper"):
            st = self.steppers.get(p["oid"])
            if st is None:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            if name == "config_stepper":
                st.invert = bool(p["invert_dir"])
                st.changed()
            elif name == "set_next_step_dir":
                st.next_dir = 1 if p["dir"] else -1
            elif name == "reset_step_clock":
                if st.busy:
                    return self.shutdown(MotionShutdown.RESET_WHILE_MOVING)
                st.base = self.widen(p["clock"])
            elif name == "queue_step":
                why = st.queue(p["interval"], p["count"], p["add"], now)
                if why is not None:
                    return self.shutdown(why)
                self.moves_pending = True
                for h in self.homing.values():
                    if h.stepper is st:
                        h.saw_moves = True
            else:
                pos = max(-(2**31), min(2**31 - 1, st.count))
                self._send("stepper_position", oid=p["oid"], pos=pos)
        elif name == "endstop_home":
            oid = p["oid"]
            if oid not in self.inputs:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            self.homing.pop(oid, None)
            if p["sample_count"] == 0:  # stop homing; by Tenth's convention the board then reports the pin
                v = int(self.inputs[oid]())
                self.reported[oid] = v
                self._send("endstop_state", oid=oid, triggered=v, clock=now & MASK32)
                return
            st = self.steppers.get(p["stepper_oid"])
            if st is None:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            match = int(self.inputs[oid]()) == p["pin_value"]
            self.homing[oid] = _Homing(
                oid, st, self.widen(p["clock"]), max(1, p["sample_ticks"]), p["sample_count"], p["pin_value"],
                now if match else None,
            )  # fmt: skip
            self.reported[oid] = int(self.inputs[oid]())
        elif name == "config_pwm":
            oid = p["oid"]
            guard = McuHeaterGuard(0, 65535, 1, p["max_duration"], p["shutdown_value"])
            guard.last_set = now
            adc = next((a for a, pw in self._pwm_of_adc.items() if pw == oid), None)
            if adc is not None and adc in self.adc:
                self._window(guard, self._adc_cfg[adc])
            self.pwm[oid] = _Pwm(guard, self._name_of_pwm.get(oid))
        elif name == "set_pwm":
            if p["oid"] not in self.pwm:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            self._schedule(p["clock"], "pwm", p["oid"], p["value"])
        elif name == "config_analog_in":
            oid = p["oid"]
            if oid not in self._name_of_adc:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            self._adc_cfg[oid] = (p["min_value"], p["max_value"], max(1, p["range_check_count"]))
            self.adc[oid] = _Adc(max(1, p["sample_ticks"]), now + max(1, p["sample_ticks"]), self._name_of_adc[oid])
            pw = self._pwm_of_adc.get(oid)
            if pw in self.pwm:
                self._window(self.pwm[pw].guard, self._adc_cfg[oid])
        elif name == "config_digital_out":
            self.douts[p["oid"]] = [p["value"], p["value"]]
        elif name == "set_digital_out":
            if p["oid"] not in self.douts:
                return self.shutdown(MotionShutdown.UNKNOWN_OID)
            self._schedule(p["clock"], "dout", p["oid"], p["value"])

    @staticmethod
    def _window(guard: McuHeaterGuard, cfg) -> None:
        guard.min_value, guard.max_value, guard.range_check_count = cfg

    def _schedule(self, c32: int, kind: str, oid: int, value: int) -> None:
        clock = self.widen(c32)
        if clock < self.now:
            self.shutdown(MotionShutdown.TIMER_TOO_CLOSE)
            return
        self._seq += 1
        heapq.heappush(self.heap, (clock, self._seq, kind, oid, value))

    # -- shutdown -------------------------------------------------------------------------------------------------
    def shutdown(self, reason: MotionShutdown) -> None:
        if self.shutdown_reason is not None:
            return
        self.shutdown_reason = MotionShutdown(reason)
        self.shutdown_clock = self.now
        self.sim._rig_to(self.time(self.now))
        for p in self.pwm.values():
            if not p.guard.shutdown:
                p.guard.shutdown = SHUTDOWN
        for d in self.douts.values():
            d[1] = d[0]
        self.heap.clear()
        for st in self.steppers.values():
            st.stop()
        self.homing.clear()
        self._send("shutdown", clock=self.now & MASK32, reason=int(reason))
        self.sim._world_changed = True

    # -- time -----------------------------------------------------------------------------------------------------
    def _homing_decision(self, h: _Homing) -> int | None:
        since = h.match_since
        if since is None:
            if h.stepper.pressed() == bool(h.pin_value):
                since = self.now
            else:
                edge = h.stepper.next_edge()
                if edge is None:
                    return None
                since = edge
        if since <= h.start:
            first = h.start
        else:
            first = h.start + -(-(since - h.start) // h.sample_ticks) * h.sample_ticks
        return max(first + (h.count - 1) * h.sample_ticks, self.now)

    def next_event_clock(self) -> int | None:
        cands = []
        if self.heap:
            cands.append(self.heap[0][0])
        for a in self.adc.values():
            cands.append(a.next)
        if self.shutdown_reason is None:
            if self.last_hb is not None:
                cands.append(self.last_hb + self.hb_timeout + 1)
            for p in self.pwm.values():
                g = p.guard
                if g.max_duration and g.value != g.shutdown_value and not g.shutdown:
                    cands.append(g.last_set + g.max_duration + 1)
            for h in self.homing.values():
                d = self._homing_decision(h)
                if d is not None:
                    cands.append(d)
        for st in self.steppers.values():
            if st.moves:
                e = st.next_edge()
                if e is not None:
                    cands.append(e)
                cands.append(st.drain_clock())
        return min(cands) if cands else None

    def advance(self, to_clock: int) -> None:
        """Run the board to ``to_clock``, handling every internal event in order."""
        for _ in range(100_000):
            c = self.next_event_clock()
            if c is None or c > to_clock:
                break
            self._process(max(c, self.now))
        else:  # pragma: no cover - a bug in event bookkeeping
            raise RuntimeError(f"motion board stuck at clock {self.now}")
        self._run_steppers(to_clock)
        if to_clock > self.now:
            self.now = to_clock
        self._check_moves_done()

    def _run_steppers(self, clock: int) -> None:
        for st in self.steppers.values():
            if st.moves:
                st.run_to(clock)
            elif clock > st.upto:
                st.upto = clock

    def _process(self, c: int) -> None:
        self._run_steppers(c)
        self.now = c
        self._sample_inputs()
        for oid, h in list(self.homing.items()):
            d = self._homing_decision(h)
            if d is not None and d <= c:
                st = h.stepper
                st.stop()
                st.home_count, st.home_phys = st.count, st.phys
                del self.homing[oid]
                self.reported[oid] = int(self.inputs[oid]())
                self._send("endstop_state", oid=oid, triggered=1, clock=c & MASK32)
            elif h.saw_moves and not h.stepper.busy:
                del self.homing[oid]
                self.reported[oid] = int(self.inputs[oid]())
                self._send("endstop_state", oid=oid, triggered=0, clock=c & MASK32)
        heap = self.heap
        while heap and heap[0][0] <= c:
            clock, _, kind, oid, value = heapq.heappop(heap)
            if kind == "pwm":
                self.sim._rig_to(self.time(clock))
                g = self.pwm[oid].guard
                g.set_pwm(clock, value)
                if g.shutdown:
                    self.shutdown(MotionShutdown.PWM_TIMEOUT)
                    return
            else:
                self.douts[oid][1] = int(bool(value))
                self.sim._world_changed = True
        for oid, a in self.adc.items():
            if a.next <= c:
                self.sim._rig_to(self.time(a.next))
                raw = int(self.adc_reader(a.name))
                pw = self._pwm_of_adc.get(oid)
                if pw in self.pwm and self.shutdown_reason is None:
                    g = self.pwm[pw].guard
                    g.adc(a.next, raw)
                    if g.shutdown:
                        self.shutdown(MotionShutdown.ADC_OUT_OF_RANGE)
                self._send("analog_in_state", oid=oid, clock=a.next & MASK32, value=raw)
                self.sim._on_adc(a.name, self.time(a.next))
                a.next += a.sample_ticks
                if a.next <= c:  # far behind (should not happen): skip ahead
                    a.next = c + a.sample_ticks
        if self.shutdown_reason is None:
            for p in self.pwm.values():
                p.guard.poll(c)
                if p.guard.shutdown:
                    self.shutdown(MotionShutdown.PWM_TIMEOUT)
                    return
            if self.last_hb is not None and c > self.last_hb + self.hb_timeout:
                self.shutdown(MotionShutdown.HEARTBEAT_LOST)
                return
        self._sample_inputs()
        self._check_moves_done()

    def _sample_inputs(self) -> None:
        for h in self.homing.values():
            match = int(self.inputs[h.oid]()) == h.pin_value
            if not match:
                h.match_since = None
            elif h.match_since is None:
                h.match_since = self.now
        for oid, last in self.reported.items():
            if oid in self.homing:
                continue
            v = int(self.inputs[oid]())
            if v != last:
                self.reported[oid] = v
                self._send("endstop_state", oid=oid, triggered=v, clock=self.now & MASK32)

    def _check_moves_done(self) -> None:
        if self.moves_pending and not any(s.busy for s in self.steppers.values()):
            self.moves_pending = False
            last = max((s.last_step for s in self.steppers.values() if s.last_step is not None), default=self.now)
            self._send("moves_done", clock=last & MASK32)
            self.sim._world_changed = True


# ---------------------------------------------------------------------------------------------------------------------
# Scan board


@dataclass
class ScanLoad:
    """One layer as the scan board received it (layer_begin, every seg, and whether the board accepted it)."""

    load_id: int
    layer: int
    t: float
    expected: int
    crc: int
    segments: list[tuple[int, int, int, int, int]] = field(default_factory=list)
    accepted: bool = False


@dataclass(frozen=True)
class LitTick:
    """One tick with laser output: which load and segment (0-based) it came from, tick k within it (1-based)."""

    tick: int
    load_id: int
    seg: int
    k: int
    x: int
    y: int
    laser: int  # what the firmware output (permille)
    light: int  # what reached the powder after the relays and the AND gate (permille)


class SimScanMCU:
    """``scanmcu.ScanController`` on a simulated USB link, advanced in virtual time (see the module docstring)."""

    def __init__(self, sim: Simulator, clock: BoardClock, to_host: LossyPipe, controller: ScanController | None = None):
        self.sim, self.clock = sim, clock
        self.ctrl = controller or ScanController()
        self.link = Link(SCAN, to_host.write)
        self.tick = clock.ticks(0.0)
        self.ctrl.clock = self.tick & MASK32
        self.light_ok = False  # set by the sim: would firmware laser output reach the powder right now?
        self.stuck_on = False  # injected firmware bug: enable and full power forced on
        self.forced_light_ticks = 0
        self.lit: list[tuple] = []
        self.loads: list[ScanLoad] = []
        self.active_load: int | None = None
        self.running_ticks = 0
        self.protocol_errors = 0
        self._suffix_for: int | None = None
        self._suffix: np.ndarray | None = None

    def set_inputs(self, interlock_ok: bool, bed_ready: bool) -> None:
        self.ctrl.set_inputs(interlock_ok, bed_ready)

    # -- messages -------------------------------------------------------------------------------------------------
    def receive(self, data: bytes, t: float) -> None:
        try:
            msgs = self.link.receive(data, t)
        except ProtocolError:
            self.protocol_errors += 1
            self.link.reset()
            self.ctrl.feed(b"\xff\xff\xff\xff\xff")  # the firmware's refusal of a payload that won't decode
            msgs = []
        c = self.ctrl
        for name, p in msgs:
            if name == "layer_begin":
                self.loads.append(ScanLoad(len(self.loads), p["layer"], t, p["segments"], p["crc"]))
            elif name == "seg" and self.loads:
                self.loads[-1].segments.append((p["kind"], p["x"], p["y"], p["ticks"], p["power"]))
            c.handle(name, p)
            if name == "layer_commit" and self.loads and c.state == int(LayerState.LOADED):
                self.loads[-1].accepted = True
                self.active_load = self.loads[-1].load_id
        self.flush()

    def flush(self) -> None:
        out = self.ctrl.outbox
        if out:
            for _, name, params in out:
                self.link.send(name, **params)
            out.clear()

    # -- time -----------------------------------------------------------------------------------------------------
    def _remaining(self) -> int:
        c = self.ctrl
        if self._suffix_for != id(c.segs):
            ticks = np.fromiter((s.ticks for s in c.segs), dtype=np.int64, count=len(c.segs))
            self._suffix = np.r_[np.cumsum(ticks[::-1])[::-1], 0]
            self._suffix_for = id(c.segs)
        return int(self._suffix[c.cur]) - c.k

    def _until_watchdog(self) -> int | None:
        c = self.ctrl
        if not ((c.armed or c.state in (RUNNING, PAUSED)) and c.configured):
            return None
        return max(0, c.watchdog_ticks + 1 - ((c.clock - c.last_hb) & MASK32))

    def next_event_tick(self) -> int | None:
        """The tick count to advance to so that the next thing that changes the board's state has run."""
        c = self.ctrl
        cands = []
        wd = self._until_watchdog()
        if wd is not None:
            cands.append(self.tick + wd + 1)
        if c.state == RUNNING:
            cands.append(self.tick + max(1, self._remaining()))
        elif c.start_pending:
            due = (c.start_clock - c.clock) & MASK32
            cands.append(self.tick + (0 if due >= HALF32 else due) + 1)
        return min(cands) if cands else None

    def advance(self, to_tick: int) -> None:
        c = self.ctrl
        start = self.tick
        lit_before = len(self.lit)
        while self.tick < to_tick:
            n = to_tick - self.tick
            if c.state == RUNNING:
                self._run(n)
                continue
            if c.start_pending:
                due = (c.start_clock - c.clock) & MASK32
                due = 0 if due >= HALF32 else due
                if due == 0:
                    self._run(1)
                    continue
                n = min(n, due)
            wd = self._until_watchdog()
            if wd is not None:
                if wd == 0:
                    self._run(1)
                    continue
                n = min(n, wd)
            self._skip(n)
        lit = len(self.lit) - lit_before
        if self.stuck_on and to_tick > start:
            self.forced_light_ticks += to_tick - start if self.light_ok else 0
            if self.light_ok:
                self.sim._check_light(self.clock.time(start), self.clock.time(to_tick), to_tick - start, forced=True)
        if lit:
            self.sim._check_light(self.clock.time(start), self.clock.time(to_tick), lit)
        self.flush()

    def _skip(self, n: int) -> None:
        c = self.ctrl
        c.clock = (c.clock + n) & MASK32
        c.laser = 0
        c.still = 0
        self.tick += n

    def _run(self, n: int) -> int:
        c = self.ctrl
        tick = c.tick
        segs = c.segs
        lit = self.lit
        ok = self.light_ok
        load = self.active_load
        t0 = self.tick
        done = n
        for i in range(n):
            x, y, laser = tick()
            if laser:
                kk = c.k
                if kk == 0:
                    seg = c.cur - 1
                    kk = segs[seg].ticks
                else:
                    seg = c.cur
                lit.append((t0 + i, load, seg, kk, x, y, laser, laser if ok else 0))
            if c.state != RUNNING and not c.start_pending:
                done = i + 1
                break
        self.tick = t0 + done
        self.running_ticks += done
        return done

    def lit_ticks(self) -> list[LitTick]:
        return [LitTick(*t) for t in self.lit]


# ---------------------------------------------------------------------------------------------------------------------
# Powder


@dataclass(frozen=True)
class Spread:
    number: int
    t: float
    needed_mm3: float
    available_mm3: float
    deposited_mm3: float
    reach_mm: float
    short: bool


class PowderModel:
    """Volume account of the powder, per recoater stroke (out from park and back).

    The feed bin's powder is level with the deck when its piston is at ``feed_level_mm`` (physical mm above its
    switch); rising pushes ``rise x area`` above the deck. The build bin is empty and level with the deck at
    ``build_level_mm``; dropping opens ``drop x area`` to fill. A stroke that reaches past the build bin's far edge
    carries what is above the feed deck into the build bin's gap, and the rest on into the overflow if it reaches
    that far. A stroke that leaves more than ``tol_mm`` x area unfilled is a short recoat. Real powder flows,
    compacts and sticks; none of that is here.
    """

    def __init__(self, area_mm2: float, feed_level_mm: float, feed_top_mm: float, build_level_mm: float,
                 build_end_mm: float, overflow_mm: float, tol_mm: float = 0.003):  # fmt: skip
        self.area = float(area_mm2)
        self.feed_level, self.feed_top, self.build_level = feed_level_mm, feed_top_mm, build_level_mm
        self.build_end, self.overflow_x, self.tol = build_end_mm, overflow_mm, tol_mm
        self.taken = self.deposited = self.overflow = 0.0
        self.spreads: list[Spread] = []
        self.in_stroke = False

    def heap_mm3(self, feed_mm: float) -> float:
        return (min(feed_mm, self.feed_top) - self.feed_level) * self.area - self.taken

    def gap_mm3(self, build_mm: float) -> float:
        return (self.build_level - build_mm) * self.area - self.deposited

    @property
    def shorts(self) -> list[Spread]:
        return [s for s in self.spreads if s.short]

    def stroke(self, t: float, reach_mm: float, feed_mm: float, build_mm: float) -> Spread:
        heap = max(0.0, self.heap_mm3(feed_mm))
        gap = max(0.0, self.gap_mm3(build_mm))
        fill = min(heap, gap) if reach_mm >= self.build_end else 0.0
        self.deposited += fill
        self.taken += fill
        if reach_mm >= self.overflow_x:
            self.overflow += heap - fill
            self.taken += heap - fill
        s = Spread(len(self.spreads) + 1, t, gap, heap, fill, reach_mm, gap - fill > self.tol * self.area)
        self.spreads.append(s)
        return s


# ---------------------------------------------------------------------------------------------------------------------
# The world


@dataclass
class WorldConfig:
    """Physical guesses for the simulated Tenth. Positions in mm above each switch's trigger point."""

    build_start_mm: float = 40.0
    feed_start_mm: float = 20.0
    recoater_start_mm: tuple[float, ...] = (120.0, 121.5)  # the two sides start out of square
    hard_stop_mm: float = 1.0  # how far past its switch an axis can go before it hits metal
    build_bin_mm: tuple[float, float] = (140.0, 240.0)  # recoater travel over the build bin, from park
    overflow_mm: float = 260.0
    bin_area_mm2: float = 100.0 * 100.0
    ambient_c: float = 25.0
    sensor_noise_c: float = 0.3
    motion_clock: BoardClock = field(default_factory=lambda: BoardClock(MOTION_HZ, ppm=30.0, offset=123_456_789))
    scan_clock: BoardClock = field(default_factory=lambda: BoardClock(SCAN_TICK_HZ, ppm=-20.0, offset=4_321))
    motion_link: LinkConfig = field(default_factory=LinkConfig)
    scan_link: LinkConfig = field(default_factory=LinkConfig)
    relays: int = 2
    and_gate: bool = True
    warn_s: float = 2.0
    motion_heartbeat_timeout_s: float = 1.0
    motion_firmware_sha256: str | None = MOTION_SHA256
    scan_firmware_sha256: str | None = SCAN_SHA256
    stall_mm: float = 6.0  # how much travel a recoater_stall loses
    # Which firmware the motion board runs: "tenth" (SimMotionMCU, Tenth's own reference model, MOTION bytes) or
    # "klipper" (sim_klipper.SimKlipperMCU, stock Klipper behind klipper_mcu.KlipperMotionPort). With "klipper" the
    # bed-ready line is wired through both park switches and the lower-door switch instead of a firmware rule.
    motion_firmware: str = "tenth"
    klipper_move_count: int = 1024  # the Octopus's move queue slots as its config reports them (a guess)


class Operator:
    """A person at the machine (simulated). Presses the reset button when the chain is open but looks safe and the
    motor board's permit is on, and presses Resume ``resume_after_s`` after the service pauses (None: never).
    ``max_resumes`` caps how often (None: no cap). Scripted actions go through ``Simulator.at`` instead."""

    def __init__(self, auto_reset: bool = True, resume_after_s: float | None = None, max_resumes: int | None = None,
                 reset_hold_s: float = 0.1, every_s: float = 0.25):  # fmt: skip
        self.auto_reset, self.resume_after_s, self.max_resumes = auto_reset, resume_after_s, max_resumes
        self.reset_hold_s, self.every_s = reset_hold_s, every_s
        self.next_t = 0.0
        self._release_at: float | None = None
        self._paused_since: float | None = None
        self.resets = 0
        self.resumes = 0

    def next_time(self) -> float:
        return min(self.next_t, self._release_at if self._release_at is not None else INF)

    def act(self, sim: Simulator, service, t: float) -> None:
        c = sim.chain
        if self._release_at is not None and t >= self._release_at - 1e-12:
            sim._chain_to(t)  # the button's timing is the chain's clock
            c.release_reset()
            self._release_at = None
            sim._world_changed = True
            sim.log(t, "operator releases the reset button")
        if t < self.next_t - 1e-12:
            return
        self.next_t = t + self.every_s
        looks_safe = c.door_closed and not c.estop_pressed and c.key_on and c.remote_plugged and c.power_ok
        if self.auto_reset and self._release_at is None and not c.latched and looks_safe and sim.motion.permit_pin():
            sim._chain_to(t)
            c.press_reset()
            self._release_at = t + self.reset_hold_s
            self.resets += 1
            sim.log(t, "operator presses the reset button")
            return
        if service is None or self.resume_after_s is None:
            return
        if getattr(service, "state", None) == "PAUSED":
            if self._paused_since is None:
                self._paused_since = t
            capped = self.max_resumes is not None and self.resumes >= self.max_resumes
            if not capped and t - self._paused_since >= self.resume_after_s and c.latched:
                self.resumes += 1
                sim.log(t, "operator presses Resume")
                service.resume()
                self._paused_since = t
        else:
            self._paused_since = None


class Simulator:
    """The simulated printer: two boards on lossy links, the safety chain, the beds, the powder and the heat.

    Typical use::

        sim = Simulator(machine, seed=1)
        service = PrintService(machine, sim.motion_port, sim.scan_port, config)
        service.load(path); service.start()
        sim.run(service, stop=lambda: service.finished)

    ``sim.violations`` lists every chunk of laser light that reached the powder while a physical precondition was
    false (door open, e-stop, chain open, roller off park or moving, a bed moving, bed-ready low, lower door open,
    a temperature out of window, or a short layer). ``temp_targets`` (by heater group) and ``temp_window_c`` set
    that temperature check; the service's own rule is separate.
    """

    def __init__(
        self,
        machine,
        *,
        seed: int = 0,
        world: WorldConfig | None = None,
        board_map: BoardMap | None = None,
        injector=None,
        operator: Operator | None = None,
        temp_targets: dict[str, float] | None = None,
        temp_window_c: float = 5.0,
    ):
        self.machine = machine
        self.world = w = world or WorldConfig()
        self.map = board_map or BoardMap.for_profile(machine)
        self.injector = injector
        self.operator = operator if operator is not None else Operator()
        self.temp_targets = dict(temp_targets or {})
        self.temp_window_c = temp_window_c
        self.t = 0.0
        rng = random.Random(seed)
        now = self._now
        self.m_down = LossyPipe("host->motion", now, random.Random(rng.random()), w.motion_link)
        self.m_up = LossyPipe("motion->host", now, random.Random(rng.random()), w.motion_link)
        self.s_down = LossyPipe("host->scan", now, random.Random(rng.random()), w.scan_link)
        self.s_up = LossyPipe("scan->host", now, random.Random(rng.random()), w.scan_link)
        self.motion_port = SimPort("motion", self.m_down, w.motion_firmware_sha256)
        self.motion_serial = self.motion_port  # the byte end of the motor board's USB (the same port unless Klipper)
        self.scan_port = SimPort("scan", self.s_down, w.scan_firmware_sha256)
        # the machine
        b, f, r = machine.build, machine.feed, machine.recoater
        self.spm_build = b.steps * b.microsteps / b.lead
        self.spm_feed = f.steps * f.microsteps / f.lead
        self.spm_rec = r.steps * r.microsteps / r.mm_per_turn
        stop = w.hard_stop_mm
        m = self.map
        self.build = SimStepper(
            "build_bed",
            m.build_stepper,
            round(w.build_start_mm * self.spm_build),
            round(-stop * self.spm_build),
            round((b.travel + stop) * self.spm_build),
            b.invert,
        )
        self.feed = SimStepper(
            "feed_bed",
            m.feed_stepper,
            round(w.feed_start_mm * self.spm_feed),
            round(-stop * self.spm_feed),
            round((f.travel + stop) * self.spm_feed),
            f.invert,
        )
        self.recoater = [
            SimStepper(("recoater_left", "recoater_right")[i], oid,
                       round(w.recoater_start_mm[min(i, len(w.recoater_start_mm) - 1)] * self.spm_rec),
                       round(-stop * self.spm_rec), round((r.travel + stop) * self.spm_rec), r.invert[i])
            for i, oid in enumerate(m.recoater_steppers)
        ]  # fmt: skip
        steppers = {s.oid: s for s in (self.build, self.feed, *self.recoater)}
        self.chain = HardwareChain(ChainConfig(relays=w.relays))
        self.gate = LaserGate(warn_s=w.warn_s, hardware_and_gate=w.and_gate)
        # world flags
        self.lower_door_closed = True
        self.levers_up = True
        self.motor_power = True
        self.heater_power = True
        self.wire_fault: str | None = None  # bed-ready wire: "low" or "high"
        self.force_bed_ready = False
        self.temp_offset = 0.0
        self.frozen = False
        self._world_changed = True
        # heat
        plants, sensors, self.heater_group = {}, {}, {}
        for i, h in enumerate(machine.heaters):
            kind = h.group if h.group in GUESSED_PLANTS else "piston"
            plants[h.name] = HeaterModel(**GUESSED_PLANTS[kind], ambient=w.ambient_c)
            sensors[h.name] = SensorModel(tau_s=2.0, noise_c=w.sensor_noise_c, seed=seed * 101 + i, ambient=w.ambient_c)
            self.heater_group[h.name] = h.group
        self.rig = ThermalRig(plants, sensors)
        self._rig_t = 0.0
        # inputs as the motion board reads them (1 = closed / pressed / OK)
        sig = lambda: self.chain.signals  # noqa: E731
        readers: dict[int, Callable[[], int]] = {
            m.input_oid("estop"): lambda: int(not self.chain.estop_pressed),
            m.input_oid("key"): lambda: int(self.chain.key_on),
            m.input_oid("remote"): lambda: int(self.chain.remote_plugged),
            m.input_oid("door_a"): lambda: int(sig().door_a_closed),
            m.input_oid("door_b"): lambda: int(sig().door_b_closed),
            m.input_oid("chain"): lambda: int(sig().sense_motion),
            m.input_oid("laser_supply"): lambda: int(sig().supply_on),
            m.input_oid("relay_k1"): lambda: int(sig().released[0]),
            m.input_oid("relay_k2"): lambda: int(sig().released[-1]),
            m.input_oid("safety_power"): lambda: int(self.chain.power_ok),
            m.input_oid("lower_door"): lambda: int(self.lower_door_closed),
            m.input_oid("levers"): lambda: int(self.levers_up),
            m.input_oid("bed_ready_sense"): lambda: int(self.bed_ready_wire()),
        }
        for s_oid, e_oid in m.stepper_endstops.items():
            st = steppers[s_oid]
            readers[e_oid] = lambda st=st: int(st.pressed())
        if w.motion_firmware == "klipper":
            from .klipper_mcu import KlipperMotionPort
            from .sim_klipper import SimKlipperMCU

            self.motion = SimKlipperMCU(self, m, w.motion_clock, self.m_up, steppers, readers, self._adc_raw,
                                        motor_power=lambda: self.motor_power, move_count=w.klipper_move_count)  # fmt: skip
            for st in steppers.values():
                st.enabled = False  # TMC2209 EN pins idle high: off until the host drives them
            self.motion_serial = self.motion_port  # raw bytes; the service gets the translating port
            self.motion_port = KlipperMotionPort(self.motion_serial.write, self.motion_serial.read, machine,
                                                 board_map=m)  # fmt: skip
        elif w.motion_firmware == "tenth":
            self.motion = SimMotionMCU(self, m, w.motion_clock, self.m_up, steppers, readers, self._adc_raw,
                                       w.motion_heartbeat_timeout_s)  # fmt: skip
        else:
            raise ValueError(f"unknown motion firmware {w.motion_firmware!r}: 'tenth' or 'klipper'")
        self.scan = SimScanMCU(self, w.scan_clock, self.s_up)
        b_level = machine.process.build_level
        self.powder = PowderModel(w.bin_area_mm2, machine.process.feed_start, f.travel, b_level,
                                  w.build_bin_mm[1], w.overflow_mm)  # fmt: skip
        self._park_pressed = self.recoater[0].pressed()
        # host and scripted events
        self._service = None
        self._host_wake = 0.0
        self._script: list[tuple[float, int, Callable[[], None], str]] = []
        self._script_seq = 0
        self._chain_busy_until = 0.0
        # logs
        self.violations: list[tuple[float, str]] = []
        self.light_s = 0.0
        self.forced_light_s = 0.0
        self.thermal_log: list[tuple[float, dict[str, float], dict[str, float]]] = []
        self.log_lines: list[tuple[float, str]] = []
        self.iterations = 0
        self._propagate()

    # -- small helpers --------------------------------------------------------------------------------------------
    def _now(self) -> float:
        return self.t

    def log(self, t: float, text: str) -> None:
        self.log_lines.append((t, text))

    def at(self, t: float, fn: Callable[[], None], what: str = "") -> None:
        """Run ``fn()`` at virtual time ``t`` (a scripted world change: a door, a button, a fault)."""
        self._script_seq += 1
        heapq.heappush(self._script, (float(t), self._script_seq, fn, what))

    def fault(self, kind: str | FaultKind, at_s: float, duration_s: float | None = None, target=None) -> None:
        """Schedule a fault (a ``safety.FaultKind`` or a name from ``SIM_FAULTS``), optionally ending later."""
        self.at(at_s, lambda: self.inject(kind, target, True), f"start {kind}")
        if duration_s is not None:
            self.at(at_s + duration_s, lambda: self.inject(kind, target, False), f"end {kind}")

    def bed_ready_wire(self) -> bool:
        if self.wire_fault == "low":
            return False
        if self.wire_fault == "high":
            return True
        if getattr(self.motion, "series_bed_ready", False):  # stock Klipper: the switches are in the wire itself
            return (self.motion.bed_ready_output() or self.force_bed_ready) and self.motion.series_closed()
        return self.motion.bed_ready_pin() or self.force_bed_ready

    def mm(self, st: SimStepper) -> float:
        spm = self.spm_build if st is self.build else self.spm_feed if st is self.feed else self.spm_rec
        return st.phys / spm

    def true_temps(self) -> dict[str, float]:
        self._rig_to(self.t)
        return self.rig.true_temps()

    def _adc_raw(self, name: str) -> int:
        s = self.rig.sensors[name]
        raw = s.read_raw()
        if self.temp_offset:
            th = s.thermistor
            raw = int(th.adc_from_temp(float(th.temp_from_adc(raw)) + self.temp_offset))
        return raw

    def _on_adc(self, name: str, t: float) -> None:
        first = next(iter(self.rig.plants))
        if name == first:
            duties = {n: self._duty(n) for n in self.rig.plants}
            self.thermal_log.append((t, self.rig.true_temps(), duties))

    def _duty(self, name: str) -> float:
        return self.motion.duty(name) if self.heater_power else 0.0

    def _rig_to(self, t: float) -> None:
        """Step the heat plants to t at the duties in force (what ThermalRig.step does, without reading sensors).
        Called before a duty changes, a sensor is read or a true temperature is used, so lazy stepping is exact."""
        dt = t - self._rig_t
        if dt > 1e-9:
            rig = self.rig
            for name, plant in rig.plants.items():
                plant.step(dt, self._duty(name))
            for name, sensor in rig.sensors.items():
                sensor.step(dt, rig.plants[rig.wiring[name]].temp)
            rig.time += dt
            self._rig_t = t

    def _chain_to(self, t: float) -> None:
        dt = t - self.chain.t
        if dt > 1e-12:
            before = self.chain.signals
            after = self.chain.step(dt)
            if (before.latched, before.supply_on, before.contacts_closed) != (
                after.latched,
                after.supply_on,
                after.contacts_closed,
            ):
                self._world_changed = True
                self._chain_busy_until = t + 0.05

    # -- the safety-check log on light ----------------------------------------------------------------------------
    def _check_light(self, t0: float, t1: float, ticks: int, forced: bool = False) -> None:
        if forced:
            self.forced_light_s += ticks / self.scan.clock.hz
        else:
            self.light_s += ticks / self.scan.clock.hz
        why = []
        c = self.chain
        if not c.door_closed:
            why.append("door open")
        if c.estop_pressed:
            why.append("e-stop pressed")
        if not c.signals.latched:
            why.append("chain not latched")
        if not self.bed_ready_wire():
            why.append("bed-ready low")
        if not self.lower_door_closed:
            why.append("lower door open")
        m0 = self.motion.clock.ticks(t0)  # the motion board hasn't been run past t0 yet: busy = moves during the chunk
        for st in self.recoater:
            if st.busy or not st.pressed() or (st.last_step is not None and st.last_step >= m0):
                why.append(f"{st.name} not parked or moving")
        for st in (self.build, self.feed):
            if st.busy or (st.last_step is not None and st.last_step >= m0):
                why.append(f"{st.name} moving")
        if self.temp_targets:
            temps = self.true_temps()
            for name, temp in temps.items():
                target = self.temp_targets.get(self.heater_group[name], 0.0)
                if target > 0 and abs(temp - target) > self.temp_window_c:
                    why.append(f"{name} at {temp:.1f} C, target {target:g} C")
        gap = self.powder.gap_mm3(self.mm(self.build))
        if gap > self.powder.tol * self.powder.area:
            why.append(f"layer short by {gap / self.powder.area:.4f} mm")
        if forced:
            why.append("firmware forced the laser on")
        if why:
            self.violations.append((t0, f"{ticks} ticks of light: " + "; ".join(why)))

    # -- faults -----------------------------------------------------------------------------------------------------
    def inject(self, kind, target, active: bool) -> None:
        """``safety.FaultTarget``: start (active) or end one fault. Takes FaultKind or a SIM_FAULTS name."""
        self._chain_to(self.t)
        self._world_changed = True
        self.log(self.t, f"{'start' if active else 'end'} {getattr(kind, 'value', kind)} {target or ''}".rstrip())
        c, K = self.chain, FaultKind
        side = {"left": 0, "right": 1}
        if kind is K.DOOR_OPEN:
            (c.open_door if active else c.close_door)()
        elif kind is K.ESTOP:
            (c.press_estop if active else c.release_estop)()
            self.motor_power = self.heater_power = not active
            for st in self.motion.steppers.values():
                st.powered = not active
                st.changed()
        elif kind is K.KEY_OFF:
            c.set_key(not active)
        elif kind is K.REMOTE_UNPLUGGED:
            c.set_remote(not active)
        elif kind is K.SAFETY_POWER_LOSS:
            c.set_power(not active)
        elif kind is K.LOWER_DOOR_OPEN:
            self.lower_door_closed = not active
        elif kind is K.DOOR_SWITCH_STUCK_CLOSED:
            c.set_switch_fault(target, "stuck_closed" if active else None)
        elif kind is K.DOOR_SWITCH_STUCK_OPEN:
            c.set_switch_fault(target, "stuck_open" if active else None)
        elif kind is K.RELAY_WELDED:
            c.set_relay_fault(target, "welded" if active else None)
        elif kind is K.RELAY_COIL_OPEN:
            c.set_relay_fault(target, "coil_open" if active else None)
        elif kind is K.SENSE_STUCK_HIGH:
            c.set_sense_fault(target, "stuck_high" if active else None)
        elif kind is K.SENSE_STUCK_LOW:
            c.set_sense_fault(target, "stuck_low" if active else None)
        elif kind is K.BED_READY_GLITCH_LOW:
            self.wire_fault = "low" if active else None
        elif kind is K.BED_READY_STUCK_HIGH:
            self.wire_fault = "high" if active else None
        elif kind is K.PARK_SWITCH_STUCK:
            st = self.recoater[min(side[target], len(self.recoater) - 1)]
            st.stuck_pressed = active
            st.changed()
        elif kind is K.TEMP_EXCURSION:
            self.temp_offset = 25.0 if active else 0.0
        elif kind is K.MOTION_LINK_LOST:
            self.m_down.down = self.m_up.down = active
        elif kind is K.SCAN_LINK_LOST:
            self.s_down.down = self.s_up.down = active
        elif kind is K.HOST_FROZEN:
            self.frozen = active
        elif kind is K.SCAN_FIRMWARE_STUCK_ON:
            self.scan.stuck_on = active
        elif kind is K.MOTION_FIRMWARE_BED_READY_ON:
            self.force_bed_ready = active
        elif kind is K.HOST_SKIPS_SUPERVISOR:
            if self._service is not None:
                self._service.skip_supervisor = active
        elif kind == "heater_runaway":
            self.rig.sensors[target].attached = not active
        elif kind == "heater_stuck_on":
            self.rig.plants[target].stuck_on = active
        elif kind == "recoater_stall":
            if active:
                st = self.recoater[min(side.get(target, 0), len(self.recoater) - 1)]
                st.skip += round(self.world.stall_mm * self.spm_rec)
                st.changed()
        elif kind in ("scan_tx_lost", "scan_rx_lost", "motion_tx_lost", "motion_rx_lost"):
            pipe = {"scan_tx_lost": self.s_down, "scan_rx_lost": self.s_up,
                    "motion_tx_lost": self.m_down, "motion_rx_lost": self.m_up}[kind]  # fmt: skip
            pipe.down = active
        else:
            raise ValueError(f"unknown fault {kind!r}")

    # -- the event loop ---------------------------------------------------------------------------------------------
    def _next_time(self, until: float | None) -> float:
        cands = [
            self.m_down.next_time(),
            self.m_up.next_time(),
            self.s_down.next_time(),
            self.s_up.next_time(),
            self.operator.next_time(),
        ]
        if self._service is not None and not self.frozen:
            cands.append(self._host_wake)
        c = self.motion.next_event_clock()
        if c is not None:
            cands.append(self.motion.clock.time(c))
        s = self.scan.next_event_tick()
        if s is not None:
            cands.append(self.scan.clock.time(s))
        if self.t < self._chain_busy_until:
            cands.append(self.t + 0.001)
        if self._script:
            cands.append(self._script[0][0])
        if self.injector is not None:
            for inj in self.injector.injections:
                for at in (inj.at_s, inj.end_s):
                    if at is not None and at > self.t + 1e-9:
                        cands.append(at)
        for link in (self.motion.link, self.scan.link):
            if link.in_flight or link.queued:
                cands.append(self.t + 0.005)
        t = min(cands)
        if until is not None:
            t = min(t, until)
        return max(t, self.t)

    def _advance(self, t: float) -> None:
        # the laser board first: its ticks before t ran with the inputs set at the last event, and the light check
        # for them must see the world as it was then, before the motion board's events at t change it
        self.scan.advance(self.scan.clock.ticks(t))
        self.motion.advance(self.motion.clock.ticks(t))
        if self.t < self._chain_busy_until:
            self._chain_to(t)
        self.t = t
        # discrete events at t
        if self.injector is not None and self.injector.apply(t, self):
            self._world_changed = True
        while self._script and self._script[0][0] <= t + 1e-12:
            self._chain_to(t)  # a scripted change may touch the chain: its clock must be current
            _, _, fn, what = heapq.heappop(self._script)
            fn()
            self._world_changed = True
        self.operator.act(self, self._service, t)
        for data in self.m_down.due(t):
            self.motion.receive(data, t)
        for data in self.s_down.due(t):
            self.scan.receive(data, t)
        for data in self.m_up.due(t):
            self.motion_serial.deliver(data)
            self._host_wake = min(self._host_wake, t)
        for data in self.s_up.due(t):
            self.scan_port.deliver(data)
            self._host_wake = min(self._host_wake, t)
        self._propagate()
        self.motion.link.poll(t)
        self.scan.link.poll(t)

    def _propagate(self) -> None:
        """Outputs to the world and back: permit to the chain, the chain and bed-ready to both boards."""
        c = self.chain
        if c.permit != self.motion.permit_pin():
            c.set_permit(self.motion.permit_pin())
            self._world_changed = True
        changed = self._world_changed
        if changed:
            self._world_changed = False
            self._chain_to(self.t)
            before = c.signals
            c.step(1e-7)
            after = c.signals
            if (before.latched, before.contacts_closed) != (after.latched, after.contacts_closed):
                self._chain_busy_until = self.t + 0.05
            elif after.series_closed != before.series_closed:
                self._chain_busy_until = self.t + 0.05
        sig = c.signals
        if sig.door_a_closed != sig.door_b_closed:  # the door monitor's discrepancy timer needs time steps
            self._chain_busy_until = max(self._chain_busy_until, self.t + 0.5)
        self.gate.lamp(self.t, sig.supply_on)
        wire = self.bed_ready_wire()
        self.scan.set_inputs(sig.sense_scan, wire)
        self.scan.light_ok = (
            self.gate.emitted(
                supply_on=sig.supply_on, sense_line=sig.latched, bed_ready_line=wire, enable_pin=True, pwm_permille=1000
            )
            > 0
        )
        # the recoater's strokes, for the powder account
        pressed = self.recoater[0].pressed()
        if pressed != self._park_pressed:
            self._park_pressed = pressed
            st = self.recoater[0]
            if not pressed:
                self.powder.in_stroke = True
                st.extent = [st.phys, st.phys]
            elif self.powder.in_stroke:
                self.powder.in_stroke = False
                s = self.powder.stroke(self.t, st.extent[1] / self.spm_rec, self.mm(self.feed), self.mm(self.build))
                if s.short:
                    self.log(self.t, f"short recoat {s.number}: {s.needed_mm3 - s.deposited_mm3:.1f} mm3 missing")
        if changed:
            self.motion._sample_inputs()

    def run(self, service=None, *, until: float | None = None, stop: Callable[[], bool] | None = None,
            max_iterations: int = 20_000_000) -> Simulator:  # fmt: skip
        """Advance virtual time event by event, polling ``service`` whenever it asks or data reaches it."""
        if service is not None and service is not self._service:
            self._service = service
            self._host_wake = self.t
        stuck_t, stuck = None, 0
        for _ in range(max_iterations):
            t = self._next_time(until)
            if t == stuck_t:
                stuck += 1
                if stuck > 50_000:
                    raise RuntimeError(f"simulation stuck at t={t:.6f} s")
            else:
                stuck_t, stuck = t, 0
            self._advance(t)
            self.iterations += 1
            if self._service is not None and not self.frozen and self._host_wake <= self.t + 1e-12:
                wake = self._service.poll(self.t)
                self._host_wake = max(float(wake), self.t + 1e-6)
            if stop is not None and stop():
                break
            if until is not None and self.t >= until:
                break
        return self

    # -- summaries ------------------------------------------------------------------------------------------------
    def link_stats(self) -> dict[str, dict[str, int]]:
        return {
            p.name: {"writes": p.writes, "dropped": p.dropped, "corrupted": p.corrupted, "lost": p.lost}
            for p in (self.m_down, self.m_up, self.s_down, self.s_up)
        }


# ---------------------------------------------------------------------------------------------------------------------
# A small synthetic job, and one call to print it in the sim


def demo_job(
    *,
    base: int = 5,
    scanned: int = 6,
    cover: int = 3,
    runs: int = 3,
    seed: int = 0,
    laser_on: bool = True,
    layer_mm: float = 0.1,
    reach_mm: float = 12.0,
    speed_mm_s: tuple[float, float] = (1500.0, 2500.0),
    power_w: tuple[float, float] = (2.0, 8.0),
    piston_c: float = 0.0,
    walls_c: float = 0.0,
    spread_wait_s: float = 1.0,
    cool_rate: float = 1.0,
    open_temp: float = 50.0,
    machine=None,
):
    """A small made-up job (no slicer): ``base`` powder layers, ``scanned`` layers with ``runs`` short runs each
    (random polylines within ``reach_mm`` of the plate centre), then ``cover`` powder layers. Returns
    ``(PrintJob, MachineProfile)``; the profile's process carries the temperatures and timings."""
    import copy

    from ..job.build import PrintJob, Recoat, Run, Scan
    from ..job.profile import builtin_profile

    machine = copy.deepcopy(machine) if machine is not None else builtin_profile()
    p = machine.process
    p.base_layers, p.cover_layers = base, cover
    p.piston_temp, p.wall_temp, p.lamp_temp = piston_c, walls_c, 0.0
    p.soak_minutes, p.spread_wait, p.cool_rate, p.open_temp = 0.0, spread_wait_s, cool_rate, open_temp
    machine.validate()
    rng = np.random.default_rng(seed)
    bs, fs = machine.layer_steps(layer_mm)
    down, up = machine.build.full_step * bs, machine.feed.full_step * fs
    recoats, number = [], 0
    for n in range(1, base + scanned + cover + 1):
        i, scan = n - base, None
        if 1 <= i <= scanned:
            number += 1
            layer_runs, length = [], 0.0
            for _ in range(runs):
                pts = rng.uniform(-reach_mm, reach_mm, (int(rng.integers(2, 6)), 2))
                v = float(rng.uniform(*speed_mm_s))
                layer_runs.append(Run(pts, float(rng.uniform(*power_w)), v, 2500.0))
                length += float(np.hypot(*np.diff(pts, axis=0).T).sum()) / v
            scan = Scan(number, i * layer_mm, layer_runs, length)
        recoats.append(Recoat(n, n * down, n * up, scan))
    return PrintJob(f"demo{seed:04d}", "Tenth Slicer demo", down, up, laser_on, recoats), machine


def run_print(
    path,
    machine=None,
    *,
    config=None,
    seed: int = 0,
    world: WorldConfig | None = None,
    injector=None,
    operator: Operator | None = None,
    setup: Callable[[Simulator, object], None] | None = None,
    until: float | None = None,
):
    """Load ``path`` into a ``PrintService`` on a fresh ``Simulator`` and run it to the end (or ``until``).

    ``machine`` is the simulated printer's profile (default: the one inside the job). ``setup(sim, service)`` runs
    before the start, for scripted faults. Returns ``(sim, service)``; if the job was refused, nothing ran.
    """
    from .bundle import Bundle
    from .service import PrintService

    if machine is None:
        with Bundle.open(path) as b:
            machine = b.machine
            temps = dict(b.process["temps"])
    else:
        temps = None
    sim = Simulator(machine, seed=seed, world=world, injector=injector, operator=operator)
    service = PrintService(machine, sim.motion_port, sim.scan_port, config)
    if not service.load(path):
        return sim, service
    sim.temp_targets = temps if temps is not None else dict(service.bundle.process["temps"])
    if setup is not None:
        setup(sim, service)
    service.start()
    sim.run(service, stop=lambda: service.finished, until=until)
    return sim, service
