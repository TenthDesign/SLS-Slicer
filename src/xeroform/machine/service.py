"""The print service: the one program on the Raspberry Pi that runs a Tenth print from one ``.tenthjob`` file.

SIMULATED ONLY. This has only ever driven the simulated printer in ``sim.py``. No board, motor, heater or laser has
been connected to it, and none of its timing has been measured on a Pi.

What it does
------------
One input: a job file. ``load(path)`` opens it with ``bundle.Bundle.open`` (every SHA-256 and CRC checked) and runs
``Bundle.check_against`` with this printer's own profile; a damaged file or a job sliced for another printer is
refused before anything is sent to a board. ``start()`` then runs the print as one procedure:

1. connect: fresh links to both boards, a firmware check where the port can report one, clock sync, board config
   (steppers, heaters, thermistor windows, outputs, ``scan_config``), every input read once, permit on;
2. home: both beds down to their sensors and each recoater side to its own switch, all at once;
3. take up the screw slack the way each bed moves while printing (``motion.prepare_beds``);
4. preheat and soak by ``thermal.RampPlan`` with ``thermal.HeaterGroup`` (skipped for an unheated job);
5. for every powder layer: stream the next scanned layer's segments to the laser board while this layer's beds and
   recoater move (the board holds one layer, so loading overlaps the recoat: that is the double buffer), build bed
   down and feed bed up (``motion.job_layer_targets``, whole microsteps), recoater out and back, park confirmed by
   both switches and both motor positions; then for a scanned layer: bed-ready on, ``spread_wait``, temperatures
   in window, chain latched and the warning light lit long enough, arm, ``layer_start``, wait for ``layer_state``
   DONE, disarm, bed-ready off;
6. cool down to ``open_temp`` at ``cool_rate``, heaters off, permit off, DONE.

``safety.Supervisor.check`` runs before every step and ``Supervisor.observe`` on every poll. What a latched fault
needs decides what happens (``safety.Recovery``): HOLD waits, RESUME and RESET pause until Resume is pressed (and,
for RESET, the reset button at the machine), ABORT and SERVICE end the job with the laser off and a cooldown (or,
when the heaters can't be trusted or reached, heaters off and a passive cool). ``pause()``, ``resume()`` and
``cancel()`` are the operator's buttons. A layer interrupted mid-scan resumes from the next jump after where it
stopped (the laser board's own rule), so no part of it is marked twice; after the board aborted a layer, the rest is
sent as a new load behind a slow ``galvo.plan_park`` move.

What runs where
---------------
The service plans everything; the boards only replay timed primitives. Moves are planned ``move_lead_s`` ahead in
the motion board's clock (estimated by ``ClockSync`` from ``get_clock`` round trips), heater duties are refreshed
well inside the board's ``max_duration``, and heartbeats keep both boards' watchdogs fed. The service never blocks
and never sleeps: call ``poll(now)`` whenever data arrives or the time it returned comes. Any transport with the
``Port`` interface works (a USB serial port on the Pi, or ``sim.SimPort``); ``run_realtime`` is a minimal loop for
real ports.

Two kinds of motion board, one service: a board that speaks ``commands.MOTION`` itself (the sim's Tenth reference
firmware, through a byte ``Port``), or a board running stock Klipper firmware through
``klipper_mcu.KlipperMotionPort``, which takes whole MOTION messages (``MessagePort``) and translates them. The
service sends the same messages either way; ``boardmap.BoardMap`` is the one oid/pin table both use, and
``boardmap.motion_config_messages`` the one config list. A message port is waited for at connect until it says it
is ready (stock Klipper needs its dictionary read, its config sent and its clock fitted first).

Gaps in the board message lists this code works around (open items, not fixed here):
- No ``identify_response``: the firmware check uses the port's optional ``firmware_sha256`` attribute instead.
- No digital-input message: every sensed input is reported as ``endstop_state`` (see ``BoardMap``), and
  ``endstop_home`` with ``sample_count`` 0 is read as "report this pin now". On stock Klipper the adapter turns
  that into commands the firmware answers: ``endstop_query_state`` for a homing switch, and for the safety inputs
  the state from Klipper's ``buttons`` reports (re-asked with ``buttons_query`` when it isn't known).
- The laser board can't report its own sense inputs, so ``Snapshot.chain_latched_scan`` is taken from the motor
  board's reading and SENSE_LINE_MISMATCH can't be seen by this service.
- ``config_digital_out`` has no ``max_duration``, so the permit output relies on the board's heartbeat watchdog.
- ``scanmcu.ScanController`` doesn't wait for the warning light (``safety.LaserGate`` does); the service waits for
  it instead, from the laser-supply input.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

import numpy as np

from .boardmap import INPUT_NAMES, BoardMap, MotionShutdown, motion_config_messages
from .bundle import Bundle, BundleError
from .commands import MOTION, MOTION_HZ, MOTION_SHA256, SCAN, SCAN_SHA256, SCAN_TICK_HZ, LayerState, SegKind
from .galvo import (
    MAX_STEP_PER_TICK,
    Delays,
    GalvoCalibration,
    ScanConfig,
    ScanError,
    Segment,
    layer_messages,
    layer_seconds,
    plan_layer,
    plan_park,
)
from .motion import MotionError, axes_from_profile, homing_messages, job_layer_targets, plan_layer_beds, prepare_beds
from .protocol import Link, ProtocolError
from .safety import Decision, Fault, Limits, Recovery, Snapshot, Supervisor
from .scanmcu import FAULT_WATCHDOG, HARD_FAULTS
from .thermal import HeaterGroup, RampPlan, ThermalError

__all__ = [
    "INPUT_NAMES",
    "SIM_GAINS",
    "BoardMap",
    "ClockSync",
    "LayerRecord",
    "MessagePort",
    "MotionShutdown",
    "Port",
    "PrintService",
    "Progress",
    "ServiceConfig",
    "ServiceEvent",
]

MASK32 = 0xFFFFFFFF
INF = math.inf
DONE = int(LayerState.DONE)
RUNNING = int(LayerState.RUNNING)
PAUSED = int(LayerState.PAUSED)
LOADED = int(LayerState.LOADED)
LOADING = int(LayerState.LOADING)
ABORTED = int(LayerState.ABORTED)
EMPTY = int(LayerState.EMPTY)
JUMP = int(SegKind.JUMP)
FINAL_STATES = ("DONE", "FAULT", "CANCELLED")

# Gains the relay autotune (thermal.autotune_model) finds on thermal.GUESSED_PLANTS, as used in the thermal tests.
# Guesses: the real heaters must be autotuned before a print.
SIM_GAINS = {"piston": (13.5, 0.20, 225.0), "walls": (21.0, 0.42, 265.0), "lamps": (9.7, 0.70, 34.0)}


class Port(Protocol):
    """A byte pipe to one board. ``read`` returns what has arrived (b"" if nothing) and never blocks.

    Optional: ``firmware_sha256`` (str or None), the hash of the message dictionary the board's firmware was built
    from, if the transport can report it out of band.
    """

    def write(self, data: bytes) -> None: ...

    def read(self) -> bytes: ...


class MessagePort(Protocol):
    """A port that takes whole MOTION messages instead of bytes, and translates them for a board that doesn't speak
    ``commands.MOTION`` itself (``klipper_mcu.KlipperMotionPort`` for stock Klipper firmware).

    ``send_message(name, fields)`` hands one message over; ``poll(now)`` runs the port's own timers and returns the
    messages that came back, as the board would have sent them; ``next_time()`` says when it next needs a poll.
    ``ready`` is False until the board is set up (the service waits for it at connect), ``error`` holds a plain
    reason once the port can't go on, and ``host_reset()`` is called when the service starts a new connection.
    """

    ready: bool
    error: str | None

    def send_message(self, name: str, fields: dict) -> None: ...

    def poll(self, now: float) -> list[tuple[str, dict]]: ...

    def next_time(self) -> float: ...

    def host_reset(self) -> None: ...


class ClockSync:
    """Estimates one board's tick counter from ``get_clock`` round trips: a least-squares line through the
    midpoints of the fastest recent round trips (Klipper's clocksync does a decaying regression; this is simpler,
    https://www.klipper3d.org/Code_Overview.html). Board clocks arrive as u32 and are widened to 64 bits near the
    estimate, valid while no message is more than 2**31 ticks from it. Host time is in seconds."""

    def __init__(self, hz: int, window: int = 24):
        self.hz = int(hz)
        self.window = window
        self.reset()

    def reset(self) -> None:
        self.samples: deque[tuple[float, int, float]] = deque(maxlen=self.window)
        self._pending: deque[float] = deque()
        self.base_t = 0.0
        self.base_clock = 0
        self.freq = float(self.hz)
        self.synced = False

    def sent(self, t: float) -> None:
        self._pending.append(t)

    def widen(self, c32: int, t: float) -> int:
        if not self.synced:
            return int(c32)
        ref = self.clock(t)
        d = (int(c32) - ref) & MASK32
        return ref + (d - (1 << 32) if d & 0x80000000 else d)

    def reply(self, c32: int, t: float) -> None:
        sent = self._pending.popleft() if self._pending else t
        clock = self.widen(c32, t)
        self.samples.append(((sent + t) / 2.0, clock, t - sent))
        self._fit()

    def _fit(self) -> None:
        s = list(self.samples)
        best = min(r for _, _, r in s)
        good = [(t, c) for t, c, r in s if r <= 2.0 * best + 2e-4]
        t0, c0 = good[-1]
        if len(good) >= 3 and good[-1][0] - good[0][0] > 0.5:
            ts = np.array([t for t, _ in good]) - t0
            cs = np.array([c - c0 for _, c in good], dtype=float)
            slope, icpt = np.polyfit(ts, cs, 1)
            if abs(slope / self.hz - 1.0) < 1e-3:  # within 1000 ppm of nominal, else keep the last estimate
                self.freq = float(slope)
            self.base_t, self.base_clock = t0, c0 + int(round(icpt))
        else:
            self.base_t, self.base_clock = t0, c0
        self.synced = True

    def clock(self, t: float) -> int:
        return self.base_clock + int(round((t - self.base_t) * self.freq))

    def time(self, clock: int) -> float:
        return self.base_t + (clock - self.base_clock) / self.freq


@dataclass
class ServiceConfig:
    """Host-side choices. None of these numbers has been tuned on a machine."""

    allow_laser: bool = False  # the laser is armed only when this AND the job's laser_on are true
    move_lead_s: float = 0.5  # moves start this far ahead of "now" on the board (retransmits need the slack)
    output_lead_s: float = 0.15  # set_digital_out and set_pwm
    scan_lead_s: float = 0.05
    motion_heartbeat_s: float = 0.25  # the sim board shuts down after 1 s without one
    scan_heartbeat_s: float = 0.05  # while armed, scanning or paused (the board's watchdog is 0.25 s)
    scan_idle_s: float = 0.2
    clock_sync_s: float = 1.0
    home_speed_beds: float | None = None  # mm/s; None = the profile's bed speed
    home_speed_recoater: float = 40.0
    park_timeout_s: float = 2.0
    bed_ready_timeout_s: float = 1.0
    reply_timeout_s: float = 2.0
    scan_margin_s: float = 2.0
    temp_wait_timeout_s: float = 3600.0
    preheat_rate: float = 2.0  # C a minute; 0 = straight to the targets
    preheat_step: float = 5.0
    smooth_cooldown: bool = True  # targets fall linearly at cool_rate (Klipper steps 1 C at a time)
    hold_band_c: float = 8.0  # the warm-up plan waits while a heater lags its target by more than this
    heater_window_c: float = 2.0
    heater_settle_s: float = 30.0
    passive_cool_timeout_s: float = 6 * 3600.0
    gains: dict[str, tuple[float, float, float]] | None = None  # by heater name; None = SIM_GAINS by group
    calibration: GalvoCalibration | None = None
    scan: ScanConfig = field(default_factory=ScanConfig)
    warn_s: float = 2.0
    limits: Limits | None = None
    board_map: BoardMap | None = None
    max_reloads: int = 3
    connect_timeout_s: float = 30.0  # a MessagePort (stock Klipper) may need this long to come up
    input_grace_s: float = 0.1  # after the laser board stops a layer by itself, wait this long for the input reports


@dataclass(frozen=True)
class ServiceEvent:
    t: float
    state: str
    layer: int
    message: str
    level: str = "info"  # "info", "warning", "fault"


@dataclass
class LayerRecord:
    number: int
    scan: int | None
    t_start: float
    t_end: float | None = None
    t_scan_start: float | None = None
    t_scan_end: float | None = None
    attempts: int = 0
    segments: int = 0
    planned_scan_s: float = 0.0


@dataclass(frozen=True)
class Progress:
    state: str
    layer: int
    layers: int
    scanned: int
    scans: int
    elapsed_s: float
    eta_s: float | None
    percent: float

    def text(self) -> str:
        eta = "" if self.eta_s is None else f", about {hms(self.eta_s)} left"
        return (
            f"Tenth Slicer print: layer {self.layer} of {self.layers} (scan {self.scanned} of {self.scans}), "
            f"{self.state}, {self.percent:.0f} %{eta}"
        )


def hms(s: float) -> str:
    s = max(0, int(round(s)))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


class _JobAbort(Exception):
    def __init__(self, reason: str, passive: bool = False):
        super().__init__(reason)
        self.reason, self.passive = reason, passive


class _PortClock:
    """``ClockSync``'s interface for a ``MessagePort`` that keeps its own estimate of the board's clock
    (``clock_at(t)`` / ``time_at(clock)``, as ``KlipperMotionPort`` does from its ``get_clock`` round trips). The
    service then plans in exactly the numbers the port schedules with: a second estimate fitted to in-process
    answers would lag by half a poll interval, enough to put a heater change before a refresh the port already
    sent. ``get_clock`` answers still count as samples, so connect waits for the port as for any board."""

    def __init__(self, port):
        self.port = port
        self.reset()

    def reset(self) -> None:
        self.samples: list[tuple[float, int]] = []
        self.synced = False

    def sent(self, t: float) -> None:
        return None

    def reply(self, c32: int, t: float) -> None:
        self.samples.append((t, int(c32)))
        self.synced = True

    def clock(self, t: float) -> int:
        return int(self.port.clock_at(t))

    def time(self, clock: int) -> float:
        return float(self.port.time_at(int(clock)))

    def widen(self, c32: int, t: float) -> int:
        ref = self.clock(t)
        d = (int(c32) - ref) & MASK32
        return ref + (d - (1 << 32) if d & 0x80000000 else d)


class _PortLink:
    """The ``Link`` stand-in for a ``MessagePort``: each message is checked against the dictionary (as ``Link.send``
    would encode it), then handed to the port whole. The port does its own framing, resending and timing."""

    def __init__(self, dictionary, port: MessagePort):
        self.dictionary, self.port = dictionary, port

    @property
    def in_flight(self) -> int:
        return int(getattr(self.port, "in_flight", 0))

    @property
    def queued(self) -> int:
        return int(getattr(self.port, "queued", 0))

    def send(self, name: str, **values) -> None:
        self.dictionary.encode(name, **values)  # range and field checks, exactly as on a byte link
        self.port.send_message(name, dict(values))

    def flush(self, now_s: float | None = None) -> int:
        return 0

    def poll(self, now_s: float | None = None) -> None:
        return None

    def reset(self) -> None:
        reset = getattr(self.port, "host_reset", None)
        if reset is not None:
            reset()


class _Board:
    def __init__(self, name: str, dictionary, port, hz: int):
        self.name, self.port, self.hz = name, port, hz
        self.direct = hasattr(port, "send_message")  # a MessagePort: whole messages, no bytes
        self.link = _PortLink(dictionary, port) if self.direct else Link(dictionary, port.write)
        self.sync = _PortClock(port) if self.direct and hasattr(port, "clock_at") else ClockSync(hz)
        self.heard: float | None = None
        self.next_sync = 0.0
        self.next_hb = 0.0
        self.events_seen = 0  # a MessagePort's own log lines (``port.events``) already copied to the service's

    def clock(self, t: float) -> int:
        return self.sync.clock(t)


class PrintService:
    """Runs one job at a time on one printer. See the module docstring. Simulated only."""

    def __init__(
        self,
        machine,
        motion_port: Port,
        scan_port: Port,
        config: ServiceConfig | None = None,
        *,
        on_event: Callable[[ServiceEvent], None] | None = None,
    ):
        machine.validate()
        self.machine = machine
        self.cfg = config or ServiceConfig()
        self.map = self.cfg.board_map or BoardMap.for_profile(machine)
        self.on_event = on_event
        self.motion = _Board("motor board", MOTION, motion_port, MOTION_HZ)
        # a port may need outputs scheduled further ahead (stock Klipper: a late one shuts the board down, and its
        # board->host replies are never resent, so a command can sit in a retransmit for a few hundred ms)
        self.output_lead_s = max(self.cfg.output_lead_s, float(getattr(motion_port, "output_lead_s", 0.0)))
        self.scan = _Board("laser board", SCAN, scan_port, SCAN_TICK_HZ)
        self.sup = Supervisor(self.cfg.limits)
        self.events: list[ServiceEvent] = []
        self.state = "IDLE"
        self.now = 0.0
        self.bundle: Bundle | None = None
        self.skip_supervisor = False  # only ever set by a fault injection in the sim
        self._reset_job()

    # ================================================================================================ job setup ==
    def _reset_job(self) -> None:
        self.layers: list[LayerRecord] = []
        self.layer = 0
        self.finished = False
        self.outcome: str | None = None
        self.outcome_reason = ""
        self.connected = False
        self.laser_enabled = False
        self.targets = []
        self.ramp: RampPlan | None = None
        self.group: HeaterGroup | None = None
        self.heated = False
        self.axes = None
        self.home_count: dict[int, int] = {}
        self.inputs: dict[int, int] = {}
        self._input_seq: dict[int, int] = {}
        self.positions: dict[int, int] = {}
        self._pos_seq: dict[int, int] = {}
        self._homing: dict[int, tuple[int, int] | None] = {}
        self._homing_start: dict[int, int] = {}
        self.readings: dict[str, tuple[float, float]] = {}
        self._fresh: set[str] = set()
        self._pwm_sent: dict[str, int] = {}
        self.motion_shutdown: MotionShutdown | int | None = None
        self.moves_done_clock = -1
        self._planned_last_step = -1
        self._planned_end = -1
        self._deferred: deque[tuple[int, list[tuple[str, dict]]]] = deque()
        self._bed_ready_sched: list[tuple[int, int]] = []
        self._supply_since: float | None = None
        self.scan_state: tuple[int, int, int] | None = None
        self._scan_seq = 0
        self.scan_watchdog = False
        self.scan_fault = 0
        self.refusals: list[tuple[float, int]] = []
        self._armed = False
        self._park_confirmed = False
        self._current_scan = 0
        self._plans: dict[int, list[Segment]] = {}
        self._load_map: tuple[int, int] = (0, 0)  # (prefix segments, first full-plan segment) of the latest load
        self._streamed: int | None = None
        self.loads: list[tuple[int, int, int]] = []  # (layer, prefix segments, first full-plan segment) per load
        self._proc = None
        self._wake = 0.0
        self._pause_wanted: str | None = None
        self._resume_wanted = False
        self._cancel_wanted = False
        self._aborting = False
        self._waiting_for = ""
        self._t_start: float | None = None
        self.fault_log = []  # every safety.FaultRecord the Supervisor latched during this job, in order
        self._heater_fault_told = False

    @property
    def current_scan(self) -> int:
        """The scanned-layer number being worked on (0 before the first)."""
        return self._current_scan

    def _event(self, message: str, level: str = "info") -> None:
        ev = ServiceEvent(self.now, self.state, self.layer, message, level)
        self.events.append(ev)
        if self.on_event is not None:
            self.on_event(ev)

    def _set_state(self, state: str, message: str | None = None) -> None:
        if state != self.state:
            self.state = state
            self._event(message or f"now {state}")
        elif message:
            self._event(message)

    def load(self, path, *, expected_sha256: str | None = None) -> bool:
        """Open and check a job file. Refused (False, with the reason in ``events``) before anything moves."""
        if self.state not in ("IDLE", "LOADED") + FINAL_STATES:
            self._event(f"Can't load a job while {self.state}.", "warning")
            return False
        self.close()
        self._reset_job()
        self.state = "IDLE"
        try:
            b = Bundle.open(path, expected_sha256=expected_sha256)
        except BundleError as e:
            self._event(f"Job refused: {e}", "fault")
            return False
        problems = b.check_against(self.machine)
        targets = []
        try:
            targets = job_layer_targets(self.machine, b.recoats)
        except MotionError as e:
            problems.append(str(e))
        group = ramp = None
        try:
            gains = self.cfg.gains or {h.name: SIM_GAINS[h.group] for h in self.machine.heaters}
            group = HeaterGroup.from_profile(
                self.machine,
                gains,
                windows={g: self.cfg.heater_window_c for g in ("piston", "walls", "lamps")},
                settle_s=self.cfg.heater_settle_s,
            )
            ramp = RampPlan.from_process(
                b.process,
                preheat_rate=self.cfg.preheat_rate,
                preheat_step=self.cfg.preheat_step,
                smooth_cooldown=self.cfg.smooth_cooldown,
            )
            group.set_targets(ramp.targets)  # refuses targets these heaters can't reach
            group.set_targets({g: 0.0 for g in ramp.targets})
        except ThermalError as e:
            problems.append(str(e))
        if problems:
            b.close()
            self._event("Job refused: " + " ".join(problems), "fault")
            return False
        self.bundle, self.targets, self.group, self.ramp = b, targets, group, ramp
        self.heated = any(v > 0 for v in ramp.targets.values())
        self.laser_enabled = bool(b.laser_on and self.cfg.allow_laser)
        m = self.map
        self.axes = axes_from_profile(self.machine, oids=(m.build_stepper, m.feed_stepper, *m.recoater_steppers, 255))
        self.cal = self.cfg.calibration or GalvoCalibration(field_mm=self.machine.laser.field)
        self.delays = Delays.from_laser(self.machine.laser)
        laser = "on (simulated)" if self.laser_enabled else "off"
        self._set_state(
            "LOADED",
            f"Loaded {b.name!r}: {b.powder_layers} powder layers, {b.laser_layers} scanned, laser {laser}.",
        )
        return True

    def start(self) -> None:
        if self.state != "LOADED" or self.bundle is None:
            self._event("Nothing to start: load a job first.", "warning")
            return
        self._t_start = self.now
        self._proc = self._run_job()
        self._wake = self.now

    def pause(self) -> None:
        if not self.finished and self._proc is not None and not self._aborting:
            self._pause_wanted = self._pause_wanted or "paused by the operator"

    def resume(self) -> None:
        if self.state == "PAUSED":
            self._resume_wanted = True

    def cancel(self) -> None:
        if not self.finished and self._proc is not None:
            self._cancel_wanted = True

    def close(self) -> None:
        if self.bundle is not None:
            self.bundle.close()
            self.bundle = None

    # ================================================================================================= polling ==
    def poll(self, now: float) -> float:
        """Handle what has arrived, keep the boards fed, run the procedure. Returns when to poll next (seconds)."""
        self.now = float(now)
        got = self._pump()
        if self.connected:
            self._housekeeping()
        if self._proc is None and not self.connected:
            return self.now + 1.0
        due = got or self.now >= self._wake - 1e-9
        if self.connected and due:
            g = self.group
            if g is not None and g.fault is not None and not self._heater_fault_told:
                self._heater_fault_told = True
                self._event(f"Heater fault ({g.fault.kind}): {g.fault}", "fault")
            for rec in self.sup.observe(self.snapshot(), self._sup_state()):
                self.fault_log.append(rec)
                self._event(f"Fault: {rec.reason}", "fault")
            self._react()
        if self._proc is not None and due:
            self._wake = self._drive()
        return self._next_wake()

    def run_realtime(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        until: Callable[[], bool] | None = None,
    ) -> None:
        """A minimal blocking loop for real ports: poll, then sleep at most 5 ms. Never run on a Pi yet."""
        while not (until() if until else self.finished):
            wake = self.poll(clock())
            sleep(min(0.005, max(0.0, wake - clock())))

    def _next_wake(self) -> float:
        cands = [self._wake if self._proc is not None else INF]
        for b in (self.motion, self.scan):
            if b.direct:
                cands.append(float(b.port.next_time()))
        if self.connected:
            for b in (self.motion, self.scan):
                cands += [b.next_hb, b.next_sync]
                if b.link.in_flight or b.link.queued:
                    cands.append(self.now + 0.005)
            if self._deferred:
                cands.append(self.now + 0.01)
        return max(min(cands), self.now + 1e-4)

    def _pump(self) -> bool:
        got = False
        for b, handler in ((self.motion, self._on_motion), (self.scan, self._on_scan)):
            if b.direct:  # a MessagePort: it reads its own board and hands back whole messages
                for name, p in b.port.poll(self.now):
                    got = True
                    b.heard = self.now
                    handler(name, p)
                evs = getattr(b.port, "events", None)  # what the port saw that no message carries (why a homing
                if evs is not None and len(evs) > b.events_seen:  # stopped, a refused command): tell the operator
                    for line in evs[b.events_seen :]:
                        self._event(f"{b.name.capitalize()}: {line}")
                    b.events_seen = len(evs)
                continue
            data = b.port.read()
            if data:
                try:
                    msgs = b.link.receive(data, self.now)
                except ProtocolError as e:
                    msgs = []
                    b.link.reset()
                    self._event(f"The {b.name} sent a message that could not be read ({e}).", "fault")
                for name, p in msgs:
                    got = True
                    b.heard = self.now
                    handler(name, p)
            b.link.poll(self.now)
        return got

    # -- messages from the boards ---------------------------------------------------------------------------------
    def _on_motion(self, name: str, p: dict) -> None:
        sync = self.motion.sync
        if name == "clock":
            sync.reply(p["clock"], self.now)
        elif name == "endstop_state":
            oid, v = p["oid"], p["triggered"]
            clk = sync.widen(p["clock"], self.now)
            if oid in self._homing and self._homing[oid] is None and clk >= self._homing_start.get(oid, -1):
                self._homing[oid] = (v, clk)
            self.inputs[oid] = v
            self._input_seq[oid] = self._input_seq.get(oid, 0) + 1
            if oid == self.map.input_oid("laser_supply"):
                self._supply_since = sync.time(clk) if v else None
        elif name == "analog_in_state":
            self._on_reading(p["oid"], p["value"])
        elif name == "stepper_position":
            self.positions[p["oid"]] = p["pos"]
            self._pos_seq[p["oid"]] = self._pos_seq.get(p["oid"], 0) + 1
        elif name == "shutdown":
            try:
                self.motion_shutdown = MotionShutdown(p["reason"])
                why = self.motion_shutdown.reason
            except ValueError:
                self.motion_shutdown = p["reason"]
                why = f"reason {p['reason']}"
            self._event(f"The motor board shut down: {why}.", "fault")
        elif name == "moves_done":
            self.moves_done_clock = max(self.moves_done_clock, sync.widen(p["clock"], self.now))

    def _on_scan(self, name: str, p: dict) -> None:
        if name == "clock":
            self.scan.sync.reply(p["clock"], self.now)
        elif name == "layer_state":
            self.scan_state = (p["layer"], p["state"], p["done"])
            self._scan_seq += 1
        elif name == "fault":
            code = p["code"]
            if code == FAULT_WATCHDOG:
                self.scan_watchdog = True
                self._event("The laser board's heartbeat watchdog tripped: it turned the laser off.", "fault")
            elif code in HARD_FAULTS:
                self.scan_fault = code
                self._event(f"The laser board stopped with fault {code}.", "fault")
            else:
                self.refusals.append((self.now, code))
                self._event(f"The laser board refused a command (code {code}).", "warning")

    def _on_reading(self, oid: int, raw: int) -> None:
        if self.group is None:
            return
        name = next((n for n, _, a in self.map.heaters if a == oid), None)
        ch = next((c for c in self.group.channels if c.name == name), None)
        if ch is None:
            return
        self.readings[name] = (float(ch.sensor.temp_from_adc(raw)), self.now)
        self._fresh.add(name)
        if self._fresh >= {c.name for c in self.group.channels}:
            self._fresh.clear()
            self._update_heat()

    def _update_heat(self) -> None:
        g = self.group
        duties = g.update(self.now, {n: t for n, (t, _) in self.readings.items()})
        if self.motion_shutdown is not None or not self.connected:
            return
        clock = self.motion.clock(self.now) + round(self.output_lead_s * MOTION_HZ)
        for ch in g.channels:
            value = ch.pwm_value(duties.get(ch.name, 0.0))
            if value or self._pwm_sent.get(ch.name, 0):
                oid = next(p for n, p, _ in self.map.heaters if n == ch.name)
                self.motion.link.send("set_pwm", oid=oid, clock=clock & MASK32, value=value)
                self._pwm_sent[ch.name] = value

    # -- keeping the boards fed -----------------------------------------------------------------------------------
    def _housekeeping(self) -> None:
        now = self.now
        m, s = self.motion, self.scan
        if now >= m.next_hb:
            m.link.send("heartbeat", clock=m.clock(now) & MASK32)
            m.next_hb = now + self.cfg.motion_heartbeat_s
        if now >= m.next_sync:
            m.sync.sent(now)
            m.link.send("get_clock")
            m.next_sync = now + self.cfg.clock_sync_s
        if now >= s.next_hb:
            busy = self._armed or (self.scan_state is not None and self.scan_state[1] in (RUNNING, PAUSED))
            s.link.send("heartbeat", clock=s.clock(now) & MASK32)
            s.sync.sent(now)
            s.link.send("get_clock")
            s.next_hb = s.next_sync = now + (self.cfg.scan_heartbeat_s if busy else self.cfg.scan_idle_s)
        while self._deferred and m.clock(now) > self._deferred[0][0] + round(0.002 * MOTION_HZ):
            for name, p in self._deferred.popleft()[1]:
                m.link.send(name, **p)
        for b in (m, s):
            b.link.flush(now)

    # -- what the host knows --------------------------------------------------------------------------------------
    def _inp(self, name: str) -> bool:
        return bool(self.inputs.get(self.map.input_oid(name), 0))

    def _sup_state(self) -> str:
        return {"HOMING": "HOME", "CONNECT": "IDLE", "LOADED": "IDLE"}.get(self.state, self.state)

    def _bed_ready_commanded(self) -> bool:
        clock = self.motion.clock(self.now)
        value = 0
        for c, v in self._bed_ready_sched:
            if c <= clock:
                value = v
        return bool(value)

    def beds_idle(self) -> bool:
        """Every planned step reported done by the board, and the board's clock past the last planned move."""
        return self.moves_done_clock >= self._planned_last_step and self.motion.clock(self.now) >= self._planned_end

    def snapshot(self) -> Snapshot:
        """The Supervisor's view, built only from what the boards reported."""
        now = self.now
        temps = []
        if self.group is not None:
            for c in self.group.channels:
                r = self.readings.get(c.name)
                reading = r[0] if r is not None and now - r[1] <= 2.0 else None
                temps.append((c.name, reading, self.group.targets[c.group]))
        park = tuple(bool(self.inputs.get(e, 0)) for e in self.map.park_endstops)
        park = (park * 2)[:2]
        ax = self.axes
        homed = ax is not None and all(s.homed for s in ax.steppers)
        st = self.scan_state
        latched = self._inp("chain")
        return Snapshot(
            now=now,
            estop_ok=self._inp("estop"),
            safety_power_ok=self._inp("safety_power"),
            key_on=self._inp("key"),
            remote_interlock_ok=self._inp("remote"),
            door_a_closed=self._inp("door_a"),
            door_b_closed=self._inp("door_b"),
            chain_latched=latched,
            chain_latched_scan=latched,  # the laser board can't report its own input (see the module docstring)
            laser_supply_on=self._inp("laser_supply"),
            relay_released=(self._inp("relay_k1"), self._inp("relay_k2")),
            lower_door_closed=self._inp("lower_door"),
            levers_up=self._inp("levers"),
            motion_heard_s=self.motion.heard,
            scan_heard_s=self.scan.heard,
            motion_shutdown=self.motion_shutdown is not None,
            scan_fault=self.scan_fault,
            scan_watchdog_tripped=self.scan_watchdog,
            homed=homed,
            beds_idle=self.beds_idle(),
            recoater_park=park,
            recoater_at_park=self._park_confirmed and homed and ax.recoater.position_mm == 0.0,
            bed_ready=self._inp("bed_ready_sense"),
            bed_ready_commanded=self._bed_ready_commanded(),
            temps=tuple(temps),
            heater_fault=self.group is not None and self.group.fault is not None,
            layer_loaded=st is not None and st[0] == self._current_scan and st[1] in (LOADED, PAUSED, RUNNING),
            gate_armed=self._armed,
            warning_done=self._supply_since is not None and now - self._supply_since >= self.cfg.warn_s,
            scan_running=st is not None and st[1] == RUNNING,
            job_verified=self.bundle is not None,
            laser_on=self.laser_enabled,
        )

    def _check(self, step: str) -> Decision:
        if self.skip_supervisor:
            return Decision(step)
        return self.sup.check(step, self.snapshot())

    def _react(self) -> None:
        if self._aborting or self._proc is None:
            return
        if self._cancel_wanted:
            self._begin_abort("Cancelled by the operator.", outcome="CANCELLED")
            return
        if self.skip_supervisor:
            return
        latched = self.sup.latched
        hard = [r for f, r in latched.items() if f.recovery in (Recovery.ABORT, Recovery.SERVICE)]
        if hard:
            cold = (Fault.HEATER_FAULT, Fault.TEMP_SENSOR_BAD, Fault.ESTOP_PRESSED, Fault.MOTION_LINK_LOST,
                    Fault.MOTION_BOARD_SHUTDOWN)  # fmt: skip
            self._begin_abort(" ".join(r.reason for r in hard), passive=any(r.fault in cold for r in hard))
            return
        step = self._sup_state()
        blocking = [r for f, r in latched.items() if step in f.blocks]
        if blocking and self.state != "PAUSED":
            self._pause_wanted = self._pause_wanted or " ".join(r.reason for r in blocking)

    # =========================================================================================== the procedure ==
    def _drive(self) -> float:
        for _ in range(200):
            if self._proc is None:
                return INF
            try:
                w = next(self._proc)
            except StopIteration:
                self._proc = None
                return INF
            except _JobAbort as e:
                self._proc = None
                self._begin_abort(e.reason, passive=e.passive)
                continue
            w = self.now + 0.05 if w is None else float(w)
            if w > self.now + 1e-9:
                return w
        return self.now + 0.001

    def _begin_abort(self, reason: str, *, passive: bool = False, outcome: str = "FAULT") -> None:
        if self._aborting:
            return
        self._aborting = True
        if self._proc is not None:
            self._proc.close()
        self._event(("Stopping: " if outcome == "FAULT" else "") + reason, "fault" if outcome == "FAULT" else "info")
        self.outcome_reason = reason
        self._proc = self._abort_proc(outcome, passive)
        self._wake = self.now

    def _wait(self, cond: Callable[[], bool], timeout_s: float | None = None, period: float = 0.05):
        t0 = self.now
        while not cond():
            if timeout_s is not None and self.now - t0 > timeout_s:
                return False
            yield self.now + period
        return True

    def _note_wait(self, why: str) -> None:
        if why != self._waiting_for:
            self._waiting_for = why
            if why:
                self._event(f"Waiting: {why}")

    def _gate(self, step: str):
        """Wait until the Supervisor allows ``step``. HOLD blockers wait; a latched blocker pauses the job.
        Returns True if it paused on the way (the pause drops bed-ready and disarms; the caller must redo that)."""
        paused = False
        while True:
            if self._pause_wanted:
                yield from self._paused(step)
                paused = True
                continue
            d = self._check(step)
            if d.ok:
                self._note_wait("")
                return paused
            if any(b.latched for b in d.blockers):
                self._pause_wanted = " ".join(d.reasons)
                continue
            self._note_wait(" ".join(d.reasons))
            yield self.now + 0.1

    def _paused(self, step: str):
        reason = self._pause_wanted or "paused"
        before = self.state
        self._set_state("PAUSED", f"Paused ({step}): {reason}")
        if self.scan_state is not None and self.scan_state[1] == RUNNING:
            # Still scanning (an operator's pause): drop bed-ready so the board pauses itself at a tick, by its own
            # resume rule, then disarm. Disarming first would let it run on with the laser off and lose those marks.
            self._bed_ready(False)
            yield from self._wait(lambda: self.scan_state[1] != RUNNING, 1.0, 0.01)
        self._disarm()
        self._bed_ready(False)
        self._resume_wanted = False
        while True:
            yield self.now + 0.1
            if not self._resume_wanted:
                continue
            self._resume_wanted = False
            if self.scan_watchdog and self.scan.heard is not None and self.now - self.scan.heard < 0.5:
                self._scan_config()  # clears the board's latched watchdog fault
                self.scan_watchdog = False
            d = self.sup.resume(self.snapshot())
            if d.ok:
                break
            self._event("Can't resume yet: " + " ".join(d.reasons), "warning")
        self._pause_wanted = None
        # back to a step that doesn't scan: the laser steps are only entered again through their own gates
        self._set_state("SETTLE" if before in ("ARM", "SCAN") else before, "Resumed.")

    def _scan_config(self) -> None:
        name, p = self.cfg.scan.message()
        self.scan.link.send(name, **dict(p, max_power=p["max_power"] if self.laser_enabled else 0))

    def _run_job(self):
        yield from self._connect()
        yield from self._home_all()
        yield from self._take_up_slack()
        yield from self._warm_up()
        first = next((r.scan for r in self.bundle.recoats if r.scan), None)
        if first:
            self._stream(first)
        for i, step in enumerate(self.bundle.recoats):
            yield from self._layer(i, step)
        yield from self._cooldown()
        self._finish("DONE", "The print is done.")

    # -- connect --------------------------------------------------------------------------------------------------
    def _connect(self):
        self._set_state("CONNECT", "Connecting to the boards.")
        for b, want in ((self.motion, MOTION_SHA256), (self.scan, SCAN_SHA256)):
            got = getattr(b.port, "firmware_sha256", None)
            if got is not None and got != want:
                raise _JobAbort(
                    f"The {b.name}'s firmware was built from a different message list. Update it with this "
                    "Tenth Slicer before printing.",
                    passive=True,
                )
        for b in (self.motion, self.scan):
            if b.direct:
                b.link.reset()  # a MessagePort starts its own session (host_reset)
            else:
                b.link.restart(self.now)  # SYNC handshake: the board may still hold the last job's link sequence
        if not all(getattr(b.port, "ready", True) for b in (self.motion, self.scan)):
            self._note_wait("the motor board's firmware setup (dictionary, configuration, clock)")
        ok = yield from self._wait(self._ports_ready, self.cfg.connect_timeout_s)
        self._note_wait("")
        if not ok:
            names = [b.name for b in (self.motion, self.scan) if not getattr(b.port, "ready", True)]
            raise _JobAbort(f"The {' and '.join(names)} did not finish setting up.", passive=True)
        for b in (self.motion, self.scan):
            b.sync.reset()
            b.link.send("identify")
            for _ in range(3):
                b.sync.sent(self.now)
                b.link.send("get_clock")
            b.link.flush(self.now)
        ok = yield from self._wait(
            lambda: len(self.motion.sync.samples) >= 3 and len(self.scan.sync.samples) >= 3, self.cfg.reply_timeout_s
        )
        if not ok:
            names = [b.name for b in (self.motion, self.scan) if len(b.sync.samples) < 3]
            raise _JobAbort(f"The {' and '.join(names)} did not answer.", passive=True)
        m = self.map
        send = self.motion.link.send
        # the one config list (boardmap.motion_config_messages): steppers, bed-ready, permit, stepper enables (all
        # off), heaters with their max_duration and thermistor windows; a heater with no sensor is held off
        for name, p in motion_config_messages(self.machine, m, {c.name: c for c in self.group.channels}):
            send(name, **p)
        self._scan_config()
        for oid in m.all_inputs:
            send("endstop_home", oid=oid, stepper_oid=0, clock=0, sample_ticks=1, sample_count=0, pin_value=1)
        want = {c.name for c in self.group.channels}
        ok = yield from self._wait(
            lambda: all(o in self.inputs for o in m.all_inputs) and want <= set(self.readings),
            self.cfg.reply_timeout_s,
        )
        if not ok:
            raise _JobAbort("The motor board did not report all of its inputs and temperatures.", passive=True)
        self.motion.heard = self.scan.heard = self.now
        self.connected = True
        self.motion.next_hb = self.scan.next_hb = self.now
        self._send_out(m.permit_out, 1)
        self._event("Both boards answered. Shut the doors and press the reset button on the machine.")

    def _ports_ready(self) -> bool:
        """Both ports set up (a byte port always is). A port that reports an error ends the job with its reason."""
        for b in (self.motion, self.scan):
            err = getattr(b.port, "error", None)
            if err:
                raise _JobAbort(f"The {b.name} can't be used: {err}", passive=True)
        return all(getattr(b.port, "ready", True) for b in (self.motion, self.scan))

    def _enable_motors(self, on: bool) -> None:
        """Stepper driver enables (their pins are active low on the Octopus; the board map handles that)."""
        if self.connected and self.motion_shutdown is None:
            for oid in self.map.enable_outs:
                self._send_out(oid, 1 if on else 0)

    def _send_out(self, oid: int, value: int) -> int:
        clock = self.motion.clock(self.now) + round(self.output_lead_s * MOTION_HZ)
        self.motion.link.send("set_digital_out", oid=oid, clock=clock & MASK32, value=value)
        if oid == self.map.bed_ready_out:
            self._bed_ready_sched = (self._bed_ready_sched + [(clock, value)])[-4:]
        return clock

    # -- motion helpers -------------------------------------------------------------------------------------------
    def _start_clock(self) -> int:
        return self.motion.clock(self.now) + round(self.cfg.move_lead_s * MOTION_HZ)

    def _send_plans(self, plans, homing: dict | None = None) -> None:
        for plan in plans:
            if not plan.steps:
                continue
            if homing is not None and plan.oid in homing:
                msgs = homing_messages(plan, homing[plan.oid], MOTION_HZ)
            else:
                msgs = plan.messages()
                if plan.last_step_clock is not None:
                    self._planned_last_step = max(self._planned_last_step, plan.last_step_clock)
                self._planned_end = max(self._planned_end, plan.end_clock)
            if plan.send_after is not None or self._deferred:
                self._deferred.append((plan.send_after or -1, msgs))
            else:
                for name, p in msgs:
                    self.motion.link.send(name, **p)

    def _wait_moves(self, timeout_s: float):
        ok = yield from self._wait(self.beds_idle, timeout_s, period=0.1)
        if not ok:
            raise _JobAbort("The motors did not finish their moves in time.", passive=True)

    def _query(self, inputs=(), steppers=()):
        """Ask for input pins and stepper positions; wait for every answer."""
        before_i = {o: self._input_seq.get(o, 0) for o in inputs}
        before_p = {o: self._pos_seq.get(o, 0) for o in steppers}
        for o in inputs:
            self.motion.link.send("endstop_home", oid=o, stepper_oid=0, clock=0, sample_ticks=1, sample_count=0,
                                  pin_value=1)  # fmt: skip
        for o in steppers:
            self.motion.link.send("query_stepper", oid=o)
        ok = yield from self._wait(
            lambda: (
                all(self._input_seq.get(o, 0) > n for o, n in before_i.items())
                and all(self._pos_seq.get(o, 0) > n for o, n in before_p.items())
            ),
            self.cfg.reply_timeout_s,
            period=0.02,
        )
        if not ok:
            raise _JobAbort("The motor board did not answer a query.", passive=True)

    def _home(self, drives: list[tuple[object, int, float]], what: str):
        """Home each (stepper, endstop oid, speed) at once; each is 0 mm where its switch stopped it."""
        start = self._start_clock()
        plans, by_oid = [], {}
        for st, endstop, v in drives:
            plans.append(st.home_plan(start, MOTION_HZ, v=v))
            by_oid[st.oid] = endstop
            self._homing[endstop] = None
            self._homing_start[endstop] = start
        self._send_plans(plans, homing=by_oid)
        timeout = max(p.duration for p in plans) + self.cfg.move_lead_s + 2.0
        ok = yield from self._wait(lambda: all(self._homing[e] is not None for _, e, _ in drives), timeout, 0.1)
        results = {e: self._homing.pop(e, None) for _, e, _ in drives}
        missed = [st.name for st, e, _ in drives if not results[e] or results[e][0] != 1]
        if not ok or missed:
            raise _JobAbort(f"Homing failed: {', '.join(missed) or what} never reached its switch.", passive=True)
        for st, e, _ in drives:
            st.set_position_mm(0.0, clock=results[e][1])
        self._planned_end = max(self._planned_end, max(results[e][1] for _, e, _ in drives))
        yield from self._query(steppers=[st.oid for st, _, _ in drives])
        for st, _, _ in drives:
            self.home_count[st.oid] = self.positions[st.oid]

    def _home_all(self):
        yield from self._gate("HOME")
        self._set_state("HOMING", "Homing both beds and the recoater.")
        self._enable_motors(True)  # before the first step: the moves start move_lead_s after this
        ax, m, cfg = self.axes, self.map, self.cfg
        vb = cfg.home_speed_beds or self.machine.build.speed
        drives = [(ax.build, m.build_endstop, vb), (ax.feed, m.feed_endstop, min(vb, self.machine.feed.speed))]
        drives += [(s, e, cfg.home_speed_recoater) for s, e in zip(ax.recoater.sides, m.park_endstops)]
        yield from self._home(drives, "an axis")
        self._park_confirmed = True
        self._event("Homed.")

    def _home_recoater(self):
        yield from self._gate("HOME")
        self._set_state("HOMING", "Homing the recoater again.")
        ax, m = self.axes, self.map
        drives = [(s, e, self.cfg.home_speed_recoater) for s, e in zip(ax.recoater.sides, m.park_endstops)]
        yield from self._home(drives, "the recoater")

    def _take_up_slack(self):
        yield from self._gate("BUILD_DOWN")
        yield from self._gate("FEED_UP")
        self._set_state("BUILD_DOWN", "Taking up the screw slack.")
        moves = prepare_beds(self.axes, self.machine, self._start_clock(), MOTION_HZ)
        self._send_plans(moves.plans)
        yield from self._wait_moves(sum(p.duration for p in moves.plans) + 5.0)

    # -- heat -----------------------------------------------------------------------------------------------------
    def _lagging(self) -> bool:
        g = self.group
        for c in g.channels:
            r = self.readings.get(c.name)
            if g.targets[c.group] > 0 and (r is None or r[0] < g.targets[c.group] - self.cfg.hold_band_c):
                return True
        return False

    def _warm_up(self):
        if not self.heated:
            return
        ramp, g = self.ramp, self.group
        yield from self._gate("PREHEAT")
        self._set_state("PREHEAT", "Warming up.")
        plan_t, last = 0.0, self.now
        while plan_t < ramp.warmup_s:
            if plan_t >= ramp.preheat_s and self.state == "PREHEAT":
                yield from self._gate("SOAK")
                self._set_state("SOAK", "Soaking.")
            g.set_targets(ramp.warmup_targets(plan_t))
            yield self.now + 0.5
            dt, last = self.now - last, self.now
            if not self._lagging():
                plan_t += dt
        g.set_targets(ramp.targets)
        if self.state != "SOAK":
            yield from self._gate("SOAK")
            self._set_state("SOAK", "Holding until every heater is steady.")
        ok = yield from self._wait(lambda: g.in_window(ramp.targets), self.cfg.temp_wait_timeout_s, 0.5)
        if not ok:
            raise _JobAbort("The bed never settled at its temperatures.")
        self._event("Temperatures are steady.")

    def _cooldown(self):
        self._set_state("COOLDOWN", "Cooling down.")
        self._disarm()
        if self.heated:
            ramp, t0 = self.ramp, self.now
            while not ramp.cooldown_done(self.now - t0):
                self.group.set_targets(ramp.cooldown_targets(self.now - t0))
                yield self.now + 1.0
            # hold at open_temp until every heater has caught up with the ramp, then off
            self.group.set_targets(ramp.cooldown_targets(ramp.cooldown_s))
            yield from self._wait(lambda: self._hottest() <= ramp.open_temp + 0.5, 1800.0, 1.0)
        self._heat_off()

    def _hottest(self) -> float:
        fresh = [r[0] for r in self.readings.values() if self.now - r[1] < 10.0]
        return max(fresh) if fresh else -math.inf

    def _heat_off(self) -> None:
        if self.group is not None:
            self.group.set_targets({g: 0.0 for g in self.group.targets})

    # -- one layer ------------------------------------------------------------------------------------------------
    def _layer(self, i: int, step):
        rec = LayerRecord(step.number, step.scan, self.now)
        self.layers.append(rec)
        self.layer = step.number
        if step.scan:
            self._current_scan = step.scan
            if self._streamed != step.scan:
                self._stream(step.scan)
        yield from self._gate("BUILD_DOWN")
        yield from self._gate("FEED_UP")
        self._set_state("BUILD_DOWN")
        moves = plan_layer_beds(self.axes, self.targets[i], self._start_clock(), MOTION_HZ, sequential=True)
        self._send_plans(moves.plans)
        build_end = moves.plans[0].end_clock
        yield from self._wait(lambda: self.motion.clock(self.now) >= build_end, 30.0, 0.05)
        self._set_state("FEED_UP")
        yield from self._wait_moves(sum(p.duration for p in moves.plans) + 5.0)
        yield from self._gate("RECOAT")
        self._set_state("RECOAT")
        r = self.machine.recoater
        self._park_confirmed = False
        sweep = self.axes.recoater.sweep(self._start_clock(), MOTION_HZ, r.travel, r.sweep_speed, r.return_speed)
        self._send_plans(sweep.out + sweep.back)
        yield from self._wait_moves(sweep.out[0].duration + sweep.back[0].duration + 5.0)
        yield from self._park_check()
        if step.scan:
            yield from self._scan_layer(rec, step.scan)
        rec.t_end = self.now

    def _park_check(self):
        while True:
            yield from self._gate("PARK_CHECK")
            self._set_state("PARK_CHECK")
            t0 = self.now
            rec = self.axes.recoater
            while True:
                yield from self._query(self.map.park_endstops, [s.oid for s in rec.sides])
                switches = all(self.inputs.get(e, 0) for e in self.map.park_endstops)
                motors = (
                    rec.squared
                    and rec.position_mm == 0.0
                    and all(self.positions[s.oid] == self.home_count[s.oid] + s.position_steps for s in rec.sides)
                )
                if switches and motors:
                    self._park_confirmed = True
                    return
                if self.now - t0 > self.cfg.park_timeout_s:
                    break
                yield self.now + 0.2
            sides = [s.name for s, e in zip(rec.sides, self.map.park_endstops) if not self.inputs.get(e, 0)]
            self._pause_wanted = Fault.RECOATER_NOT_PARKED.reason + (
                f" ({', '.join(sides)} switch not pressed)" if sides else ""
            )
            yield from self._paused("PARK_CHECK")
            yield from self._home_recoater()

    def _bed_ready(self, on: bool) -> None:
        if not self.connected or self.motion_shutdown is not None:
            return
        last = self._bed_ready_sched[-1][1] if self._bed_ready_sched else 0
        if on or last:
            self._send_out(self.map.bed_ready_out, 1 if on else 0)

    def _disarm(self) -> None:
        if self._armed:
            self.scan.link.send("disarm")
            self._armed = False

    # -- the laser board ------------------------------------------------------------------------------------------
    def _stream(self, layer: int, prefix: list[Segment] | None = None, first: int = 0) -> None:
        """Send one layer (or the rest of one, from full-plan segment ``first``, behind ``prefix``) to the board."""
        if layer not in self._plans:
            try:
                scan_layer = self.bundle.read_layer(layer)
                self._plans[layer] = plan_layer(
                    scan_layer, self.cal, self.delays, SCAN_TICK_HZ, self.machine.laser.max_power,
                    laser_on=self.laser_enabled, dwell_limit_ticks=self.cfg.scan.dwell_limit_ticks,
                    dwell_move=self.cfg.scan.dwell_move,
                )  # fmt: skip
            except (BundleError, ScanError) as e:
                raise _JobAbort(f"Laser layer {layer} can't be planned: {e}") from e
        segs = list(self._plans[layer][first:])
        if prefix:  # the first jump now starts from the park point: give it time for the longer move
            j, last = segs[0], prefix[-1]
            need = math.ceil(max(abs(j.x - last.x), abs(j.y - last.y)) / MAX_STEP_PER_TICK)
            segs = list(prefix) + [replace(j, ticks=max(j.ticks, need, 1))] + segs[1:]
        self._load_map = (len(prefix or ()), first)
        self.loads.append((layer, len(prefix or ()), first))
        self._streamed = layer
        for name, p in layer_messages(layer, segs):
            self.scan.link.send(name, **p)

    def _resume_point(self, done: int) -> int:
        """Full-plan segment to go on from after the loaded layer was interrupted at loaded segment ``done``."""
        full = self._plans[self._current_scan]
        prefix, first = self._load_map
        j = first + max(0, done - prefix)
        while j < len(full) and full[j].kind != JUMP:
            j += 1
        return j

    def _layer_ready(self, layer: int) -> str:
        st = self.scan_state
        if st is None or st[0] != layer:
            return "wait"
        if st[1] in (LOADED, PAUSED):
            return "ok"
        return "refused" if st[1] == EMPTY else "wait"

    def _chain_ready(self) -> bool:
        if not self._inp("chain"):
            return False
        if not self.laser_enabled:
            return True
        return (
            self._inp("laser_supply")
            and self._supply_since is not None
            and (self.now - self._supply_since >= self.cfg.warn_s)
        )

    def _scan_layer(self, rec: LayerRecord, layer: int):
        segs = self._plans[layer]
        rec.segments, rec.planned_scan_s = len(segs), layer_seconds(segs)
        first_try, reloads = True, 0
        while True:
            rec.attempts += 1
            yield from self._gate("SETTLE")
            self._set_state("SETTLE")
            self._bed_ready(True)
            ok = yield from self._wait(lambda: self._inp("bed_ready_sense"), self.cfg.bed_ready_timeout_s, 0.02)
            if not ok:
                self._pause_wanted = Fault.BED_READY_LOW.reason
                yield from self._paused("SETTLE")
                continue
            t_settle = self.now + (float(self.bundle.process["spread_wait"]) if first_try else 0.2)
            first_try = False
            yield from self._wait(lambda t=t_settle: self.now >= t, None, 0.1)
            if self.heated:
                ok = yield from self._wait(
                    lambda: self.group.in_window(self.ramp.targets) or self._pause_wanted, self.cfg.temp_wait_timeout_s
                )
                if not ok:
                    raise _JobAbort("The bed temperatures did not come back into their window.")
            if not self._chain_ready():
                self._note_wait("the laser chain: shut the doors and press the reset button on the machine")
            yield from self._wait(lambda: self._chain_ready() or self._pause_wanted, None, 0.1)
            self._note_wait("")
            while not self._pause_wanted:  # the layer must be on the board and verified
                state = self._layer_ready(layer)
                if state == "ok":
                    break
                if state == "refused":
                    reloads += 1
                    if reloads > self.cfg.max_reloads:
                        raise _JobAbort(f"The laser board keeps refusing layer {layer}.")
                    self._event(f"Sending layer {layer} again.", "warning")
                    self._restream(layer)
                yield self.now + 0.05
            if not self._pause_wanted:
                if self.laser_enabled:
                    if (yield from self._gate("ARM")):
                        continue  # paused: bed-ready went off, so start the layer's checks again from SETTLE
                    self._set_state("ARM")
                    self.scan.link.send("arm", layer=layer)
                    self._armed = True
                if (yield from self._gate("SCAN" if self.laser_enabled else "SETTLE")):
                    continue
                self._set_state("SCAN")
                rec.t_scan_start = rec.t_scan_start or self.now
                seq = self._scan_seq
                start = self.scan.clock(self.now) + round(self.cfg.scan_lead_s * SCAN_TICK_HZ)
                self.scan.link.send("layer_start", layer=layer, clock=start & MASK32)
                prefix, first = self._load_map
                t_end = self.now + layer_seconds(segs[first:]) + 0.2 * prefix + self.cfg.scan_margin_s
                outcome, started = None, False
                while outcome is None:
                    st, fresh = self.scan_state, self._scan_seq > seq
                    if fresh and st[0] == layer and st[1] == RUNNING:
                        started = True
                    if fresh and st[0] == layer and st[1] == DONE:
                        outcome = "done"
                    elif self._pause_wanted:
                        outcome = "pause"
                    elif fresh and (st[1] in (PAUSED, ABORTED) or (not started and st[1] == LOADED)):
                        outcome = "interrupted"
                    elif self.now > t_end:
                        raise _JobAbort(f"Laser layer {layer} did not finish in time.")
                    else:
                        yield self.now + 0.05
                if outcome == "done":
                    break
                if not self._pause_wanted:
                    # the laser board sees its interlock and bed-ready wires at once; the motor board's report of
                    # the same cause (a door, the chain, the bed-ready line) can come a few ms later (stock Klipper
                    # debounces its inputs over two 2 ms samples). Give it input_grace_s so the Supervisor, still
                    # in SCAN, can latch the real fault; the light is already off, so the wait changes nothing.
                    yield from self._wait(lambda: bool(self._pause_wanted), self.cfg.input_grace_s, 0.005)
                if not self._pause_wanted:
                    self._pause_wanted = {
                        PAUSED: "The laser board paused the layer: its interlock or bed-ready input dropped.",
                        ABORTED: "The laser board aborted the layer.",
                    }.get(self.scan_state[1], "The laser board did not start the layer: an input was off.")
            yield from self._paused("SCAN")
            st = self.scan_state
            if st is not None and st[0] == layer and st[1] == DONE:
                break
            if st is not None and st[0] == layer and st[1] in (ABORTED, EMPTY):
                if not self._restream(layer):
                    break
        self._set_state("LAYER_DONE")
        self._disarm()
        self._bed_ready(False)
        rec.t_scan_end = self.now
        ok = yield from self._wait(lambda: not self._inp("bed_ready_sense"), self.cfg.bed_ready_timeout_s, 0.02)
        if not ok:
            self._event("The bed-ready wire is still on after the layer.", "warning")
        nxt = next((r.scan for r in self.bundle.recoats if r.scan and r.scan > layer), None)
        if nxt:
            self._stream(nxt)

    def _restream(self, layer: int) -> bool:
        """Send the layer again: whole if nothing of it ran, else the rest behind a park move. False: nothing left."""
        st = self.scan_state
        done = st[2] if st is not None and st[0] == layer else 0
        if self._load_map == (0, 0) and done == 0:
            self._stream(layer)
            return True
        first = self._resume_point(done)
        if first >= len(self._plans[layer]):
            return False
        self._stream(layer, plan_park(self.cal, self.delays, SCAN_TICK_HZ), first)
        return True

    # -- stopping -------------------------------------------------------------------------------------------------
    def _abort_proc(self, outcome: str, passive: bool):
        self._set_state("COOLDOWN" if outcome == "CANCELLED" else "FAULT")
        if self.connected:
            self.scan.link.send("abort")
            self._armed = False
            self._bed_ready(False)
            if self.motion_shutdown is None:
                self._send_out(self.map.permit_out, 0)
        heat_ok = self.connected and self.motion_shutdown is None and self.group is not None
        if passive or not self.heated or not heat_ok:
            if self.group is not None:
                self.group.shutdown(self.outcome_reason or "stopped")
                self._send_heat_off()
            if self.axes is not None and (self.motion_shutdown is not None or not self._inp("estop")):
                for s in self.axes.steppers:
                    s.lose_position()
            if self.heated and self.connected:
                self._set_state("COOLDOWN", "Heaters off. Waiting for the bed to cool by itself.")
                bad = self.group.fault
                if bad is not None and bad.heater != "all":
                    self._event(
                        f"{bad.heater}'s own reading can't be trusted, so this wait doesn't cover it: keep the "
                        "build shut in longer before opening it.",
                        "warning",
                    )
                open_t = float(self.bundle.process["open_temp"])
                yield from self._wait(lambda: self._hottest() <= open_t, self.cfg.passive_cool_timeout_s, 1.0)
        else:
            self._set_state("COOLDOWN", "Laser off. Cooling down slowly.")
            g = self.group
            ramp = RampPlan(
                targets=dict(g.targets),
                cool_rate=float(self.bundle.process["cool_rate"]),
                open_temp=float(self.bundle.process["open_temp"]),
                smooth_cooldown=self.cfg.smooth_cooldown,
            )
            t0 = self.now
            while not ramp.cooldown_done(self.now - t0) and g.fault is None:
                g.set_targets(ramp.cooldown_targets(self.now - t0))
                yield self.now + 1.0
            if g.fault is None:
                g.set_targets(ramp.cooldown_targets(ramp.cooldown_s))
                yield from self._wait(lambda: self._hottest() <= ramp.open_temp + 0.5, 1800.0, 1.0)
        self._finish(outcome, self.outcome_reason)

    def _send_heat_off(self) -> None:
        if not self.connected or self.motion_shutdown is not None:
            return
        clock = self.motion.clock(self.now) + round(self.output_lead_s * MOTION_HZ)
        for name, oid, _ in self.map.heaters:
            self.motion.link.send("set_pwm", oid=oid, clock=clock & MASK32, value=0)
            self._pwm_sent[name] = 0

    def _finish(self, outcome: str, message: str) -> None:
        self._heat_off()
        if self.connected and self.motion_shutdown is None:
            self._send_out(self.map.permit_out, 0)
            self._enable_motors(False)
        self.outcome = outcome
        if outcome != "DONE" and not self.outcome_reason:
            self.outcome_reason = message
        self.finished = True
        self._set_state(outcome, message)
        self._proc = None

    # ================================================================================================ progress ==
    def progress(self) -> Progress:
        """Layer N of M, scans done, and a rough time left (average layer so far, plus the cooldown)."""
        b = self.bundle
        layers = b.powder_layers if b else 0
        scans = b.laser_layers if b else 0
        done = [r for r in self.layers if r.t_end is not None]
        scanned = sum(1 for r in done if r.scan)
        elapsed = self.now - self._t_start if self._t_start is not None else 0.0
        eta = None
        if self.finished:
            eta = 0.0
        elif b is not None:
            per = sum(r.t_end - r.t_start for r in done) / len(done) if done else float(b.process["spread_wait"]) + 15.0
            eta = (layers - len(done)) * per + (self.ramp.cooldown_s if self.heated else 0.0)
        pct = 100.0 if self.state == "DONE" else (100.0 * len(done) / layers if layers else 0.0)
        return Progress(self.state, self.layer, layers, scanned, scans, elapsed, eta, pct)
