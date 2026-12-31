"""Laser and machine safety for Tenth: one model of the whole chain, shared by the sim and the print service.

Nothing here has run on hardware. Every class is a model of wiring and firmware that are still a design. The
model is only worth something once the real wiring is checked against it, switch by switch, with the laser
unplugged (see docs/notes/machine-safety.md, "Proving it on the machine").

Three layers, outermost first. Light needs every one of them to say yes; software can only ever take a yes away.

hardware   ``HardwareChain``. E-stop (NC), key switch, remote interlock plug, two laser-door switches in series,
           a permit contact the motor board drives, a latch that only the reset button at the machine can set,
           and force-guided relays (two, recommended) between the 12 V laser supply and the laser driver. The
           relays' NC feedback contacts sit in the reset path, so a welded relay can't be reset. The latch state
           is the "sense" line that both boards read, and it also feeds a hardware AND gate on the laser's PWM wire
           together with the bed-ready wire (``LaserGate.emitted``).
firmware   ``LaserGate``. The scan board's arm state machine and its enable rule: arm only with the chain latched,
           laser power present and the layer verified; light only while armed, running, bed-ready and after the
           warning light has been on for ``warn_s``. Any drop of the sense line or laser power disarms it.
host       ``Supervisor``. The rule table the print service consults before every step, with latched faults,
           fault codes, plain reasons and what each fault needs before the job may go on.

``FaultInjector`` schedules demands (door opened, e-stop) and faults (stuck switch, welded relay, lost heartbeat,
firmware stuck on) on anything with an ``inject(kind, target, active)`` method. ``SafetyBench`` is a small machine
built from these parts with stand-in boards, used by the tests to check the invariants tick by tick. The stand-in
boards are a few lines each; the reference firmware models live in ``scanmcu.py`` and ``sim.py``.

Sources this follows (re-implemented from the documents, no code copied):
- 21 CFR 1040.10(f): housing interlocks, remote interlock connector, key control, emission indicator with a delay,
  beam attenuator, manual reset for Class IV. https://www.law.cornell.edu/cfr/text/21/1040.10
- Stop categories and "the reset must not initiate a restart":
  https://www.kollmorgen.com/en-us/developer-network/stop-and-emergency-stop-function
- E-stop is a Category 0 or 1 stop, self-latching, manual reset:
  https://www.controldesign.com/articles/2021/standards-and-options-for-e-stops/
- Force-guided contacts and feedback that blocks a restart after a weld:
  https://www.te.com/en/products/relays-and-contactors/electromechanical-relays/intersection/relays-in-safety-related-control-systems.html
- Dual-channel discrepancy time, and the fault when one channel opens and closes alone:
  https://www.rockwellautomation.com/en-us/docs/studio-5000-logix-designer/38-01/contents-ditamap/instruction-set/safety-instructions/dual-channel-input-monitor--dcm-.html
- Single-fault tolerance (ISO 13849 Category 3): https://en.wikipedia.org/wiki/ISO_13849
- Latched interlock faults, no automatic re-enable: https://www-esh.slac.stanford.edu/eshmanual/references/laserTBDSafetySystems.pdf
- Klipper's MCU shutdown sets every output to its default value, and the host must keep confirming heaters:
  https://www.klipper3d.org/MCU_Commands.html and https://www.klipper3d.org/FAQ.html
"""

from __future__ import annotations

import enum
import random
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Protocol

__all__ = [
    "ARM_ORDER",
    "DISARM_ORDER",
    "FAULTS",
    "FAULT_KINDS",
    "GATES",
    "ArmStep",
    "Blocker",
    "ChainConfig",
    "ChainSignals",
    "Decision",
    "DualChannelMonitor",
    "Fault",
    "FaultInfo",
    "FaultInjector",
    "FaultKind",
    "FaultRecord",
    "FaultTarget",
    "HardwareChain",
    "Injection",
    "KindInfo",
    "LaserGate",
    "Limits",
    "Recovery",
    "SafetyBench",
    "Snapshot",
    "Supervisor",
]

_EPS = 1e-9

# ---------------------------------------------------------------------------------------------------------------------
# Steps the print service asks permission for, and the states it reports
# ---------------------------------------------------------------------------------------------------------------------

MOTION_STEPS = frozenset({"HOME", "BUILD_DOWN", "FEED_UP", "RECOAT", "PARK_CHECK"})
HEAT_STEPS = frozenset({"PREHEAT", "SOAK"})
LASER_STEPS = frozenset({"ARM", "SCAN"})
GATED_STEPS = MOTION_STEPS | HEAT_STEPS | LASER_STEPS | {"LOAD", "SETTLE", "RESUME"}
SAFE_STEPS = frozenset({"DISARM", "PAUSE", "COOLDOWN", "DONE", "ABORT"})  # only take energy away: never blocked
RUN_STATES = MOTION_STEPS | HEAT_STEPS | LASER_STEPS | {"SETTLE"}
IDLE_STATES = frozenset({"IDLE", "DONE"})


# ---------------------------------------------------------------------------------------------------------------------
# Faults
# ---------------------------------------------------------------------------------------------------------------------


class Recovery(enum.Enum):
    """What a fault needs before the job may carry on."""

    HOLD = "hold"  # never latched: the step waits until the condition clears by itself
    RESUME = "resume"  # latched: clear the cause, then press Resume
    RESET = "reset"  # latched: clear the cause, press the reset button at the machine, then Resume
    ABORT = "abort"  # latched: the job ends (cooldown still runs); reset at the machine before the next job
    SERVICE = "service"  # latched: the laser stays locked out until a repair and a passed safety self-test

    @property
    def advice(self) -> str:
        return {
            Recovery.HOLD: "Waiting for it to clear.",
            Recovery.RESUME: "Press Resume once it is fixed.",
            Recovery.RESET: "Fix it, press the reset button on the machine, then Resume.",
            Recovery.ABORT: "This job can't continue.",
            Recovery.SERVICE: "The laser is locked out until it is repaired and the safety self-test passes.",
        }[self]


_RECOVERY_RANK = {Recovery.HOLD: 0, Recovery.RESUME: 1, Recovery.RESET: 2, Recovery.ABORT: 3, Recovery.SERVICE: 4}


class Fault(enum.IntEnum):
    """Fault codes (fit in a u8). Plain reasons, recovery and what each blocks are in ``FAULTS``."""

    ESTOP_PRESSED = 1
    SAFETY_POWER_LOST = 2
    KEY_OFF = 3
    REMOTE_INTERLOCK_OPEN = 4
    LASER_DOOR_OPEN = 5
    CHAIN_OPEN = 6
    DOOR_SWITCH_MISMATCH = 7
    RELAY_WELDED = 8
    RELAY_NOT_CLOSING = 9
    LASER_POWER_WITHOUT_CHAIN = 10
    SENSE_LINE_MISMATCH = 11
    MOTION_LINK_LOST = 12
    SCAN_LINK_LOST = 13
    MOTION_BOARD_SHUTDOWN = 14
    SCAN_BOARD_FAULT = 15
    HEATER_FAULT = 16
    TEMP_SENSOR_BAD = 17
    LOWER_DOOR_OPEN = 18
    BIN_UNLOCKED = 19
    BED_READY_DROPPED = 20
    BED_READY_UNEXPECTED = 21
    RECOATER_NOT_PARKED = 22
    BEDS_MOVING = 23
    BED_READY_LOW = 24
    BED_READY_STILL_ON = 25
    LASER_STILL_ARMED = 26
    NOT_HOMED = 27
    TEMP_OUT_OF_WINDOW = 28
    JOB_LASER_OFF = 29
    JOB_NOT_VERIFIED = 30
    LAYER_NOT_LOADED = 31
    WARNING_NOT_DONE = 32
    LASER_NOT_ARMED = 33
    LASER_POWER_OFF = 34

    @property
    def info(self) -> FaultInfo:
        return FAULTS[self]

    @property
    def reason(self) -> str:
        return FAULTS[self].reason

    @property
    def recovery(self) -> Recovery:
        return FAULTS[self].recovery

    @property
    def blocks(self) -> frozenset[str]:
        return FAULTS[self].blocks


@dataclass(frozen=True)
class FaultInfo:
    reason: str  # plain English, shown to the person at the machine
    recovery: Recovery
    blocks: frozenset[str]  # steps refused while this fault is latched (or present, for HOLD)
    barrier: str  # where the first line against it lives: "hardware", "firmware" or "host"


def _f(reason: str, recovery: Recovery, blocks: Iterable[str], barrier: str) -> FaultInfo:
    return FaultInfo(reason, recovery, frozenset(blocks), barrier)


_LASER = LASER_STEPS
_LASER_MOTION = LASER_STEPS | MOTION_STEPS
_EVERYTHING = GATED_STEPS

FAULTS: dict[Fault, FaultInfo] = {
    Fault.ESTOP_PRESSED: _f(
        "The emergency stop is pressed. Motors, heaters and the laser have no power.",
        Recovery.ABORT,
        _EVERYTHING,
        "hardware",
    ),
    Fault.SAFETY_POWER_LOST: _f(
        "The safety circuit lost power, so the laser relays dropped.", Recovery.RESET, _LASER, "hardware"
    ),
    Fault.KEY_OFF: _f("The laser key is off or out.", Recovery.RESET, _LASER, "hardware"),
    Fault.REMOTE_INTERLOCK_OPEN: _f("The remote interlock plug is out.", Recovery.RESET, _LASER, "hardware"),
    Fault.LASER_DOOR_OPEN: _f("The laser door is open.", Recovery.RESET, _LASER_MOTION, "hardware"),
    Fault.CHAIN_OPEN: _f(
        "The laser safety chain is open. Close the doors, then press the reset button on the machine.",
        Recovery.RESET,
        _LASER,
        "hardware",
    ),
    Fault.DOOR_SWITCH_MISMATCH: _f(
        "The two laser door switches disagree, so one is stuck or broken.", Recovery.SERVICE, _LASER, "hardware"
    ),
    Fault.RELAY_WELDED: _f(
        "A laser power relay stayed closed after it was released. Its contacts may be welded.",
        Recovery.SERVICE,
        _LASER,
        "hardware",
    ),
    Fault.RELAY_NOT_CLOSING: _f(
        "A laser power relay did not close after the reset. Its coil or wiring may be broken.",
        Recovery.SERVICE,
        _LASER,
        "hardware",
    ),
    Fault.LASER_POWER_WITHOUT_CHAIN: _f(
        "The laser driver has power while the safety chain is open. Check the relays and their wiring.",
        Recovery.SERVICE,
        _LASER,
        "hardware",
    ),
    Fault.SENSE_LINE_MISMATCH: _f(
        "The two boards read the safety sense wire differently. Check that wire and both inputs.",
        Recovery.SERVICE,
        _LASER,
        "host",
    ),
    Fault.MOTION_LINK_LOST: _f(
        "The motor and heater board stopped answering. It shuts itself down when that happens.",
        Recovery.ABORT,
        _EVERYTHING,
        "firmware",
    ),
    Fault.SCAN_LINK_LOST: _f(
        "The laser board stopped answering. It switches the laser off by itself when that happens.",
        Recovery.RESUME,
        _LASER,
        "firmware",
    ),
    Fault.MOTION_BOARD_SHUTDOWN: _f(
        "The motor and heater board shut itself down.", Recovery.ABORT, _EVERYTHING, "firmware"
    ),
    Fault.SCAN_BOARD_FAULT: _f("The laser board reported a fault and stopped.", Recovery.ABORT, _LASER, "firmware"),
    Fault.HEATER_FAULT: _f(
        "A heater is not heating as it should, or kept heating when it should not.",
        Recovery.ABORT,
        _EVERYTHING,
        "host",
    ),
    Fault.TEMP_SENSOR_BAD: _f(
        "A temperature sensor has no reading or reads out of range.", Recovery.ABORT, HEAT_STEPS | _LASER, "host"
    ),
    Fault.LOWER_DOOR_OPEN: _f("The lower door is open.", Recovery.RESUME, _LASER_MOTION, "firmware"),
    Fault.BIN_UNLOCKED: _f(
        "A bin lever is down, so that bin is not locked in place.",
        Recovery.RESUME,
        _LASER_MOTION | HEAT_STEPS,
        "hardware",
    ),
    Fault.BED_READY_DROPPED: _f(
        "The bed-ready wire dropped during a scan, so the laser stopped.", Recovery.RESUME, _LASER, "hardware"
    ),
    Fault.BED_READY_UNEXPECTED: _f(
        "The bed-ready wire is on while something moves or the roller is out of its park. "
        "Check the motor board and that wire.",
        Recovery.SERVICE,
        _LASER,
        "host",
    ),
    Fault.RECOATER_NOT_PARKED: _f(
        "The roller is not confirmed in its park by both switches and its motor position.",
        Recovery.RESUME,
        _LASER,
        "firmware",
    ),
    Fault.BEDS_MOVING: _f("A bed or the roller is still moving.", Recovery.HOLD, _LASER, "firmware"),
    Fault.BED_READY_LOW: _f(
        "The motor board has not switched the bed-ready wire on yet.", Recovery.HOLD, {"SCAN"}, "hardware"
    ),
    Fault.BED_READY_STILL_ON: _f(
        "The bed-ready wire is still on. It must be off before anything moves.", Recovery.HOLD, MOTION_STEPS, "host"
    ),
    Fault.LASER_STILL_ARMED: _f(
        "The laser is still armed or scanning. It must be off before anything moves.",
        Recovery.HOLD,
        MOTION_STEPS,
        "host",
    ),
    Fault.NOT_HOMED: _f(
        "The beds and roller have not been homed.", Recovery.HOLD, (MOTION_STEPS - {"HOME"}) | _LASER, "host"
    ),
    Fault.TEMP_OUT_OF_WINDOW: _f("A temperature is outside its window for scanning.", Recovery.HOLD, _LASER, "host"),
    Fault.JOB_LASER_OFF: _f("This job was sliced with the laser off.", Recovery.HOLD, _LASER, "host"),
    Fault.JOB_NOT_VERIFIED: _f("The job file has not passed its checks.", Recovery.HOLD, {"LOAD"}, "host"),
    Fault.LAYER_NOT_LOADED: _f(
        "The laser board has not confirmed this layer with a matching check number.", Recovery.HOLD, _LASER, "firmware"
    ),
    Fault.WARNING_NOT_DONE: _f(
        "The laser warning light has not been on long enough yet.", Recovery.HOLD, {"SCAN"}, "firmware"
    ),
    Fault.LASER_NOT_ARMED: _f("The laser board is not armed.", Recovery.HOLD, {"SCAN"}, "firmware"),
    Fault.LASER_POWER_OFF: _f(
        "The laser driver has no power yet. Press the reset button with the doors shut.",
        Recovery.HOLD,
        _LASER,
        "hardware",
    ),
}


# ---------------------------------------------------------------------------------------------------------------------
# Dual-channel monitor (two door switches)
# ---------------------------------------------------------------------------------------------------------------------


class DualChannelMonitor:
    """Watches two redundant contacts that should always agree (True = closed = door shut).

    Faults, latched:
    - the channels disagree for longer than ``discrepancy_s``;
    - one channel opens and closes again while the other stays closed (a half cycle).
    The fault only clears when both channels read open at the same time, which is the functional test of
    opening the door. Behaviour follows Rockwell's dual-channel input monitor (discrepancy time, fault codes for a
    channel that cycles alone); the half-cycle rule is applied to the opening direction only.
    """

    def __init__(self, discrepancy_s: float = 0.3):
        if discrepancy_s <= 0:
            raise ValueError("discrepancy_s must be positive")
        self.discrepancy_s = float(discrepancy_s)
        self.fault = False
        self.detail = ""
        self._since: float | None = None
        self._alone: str | None = None
        self._prev: tuple[bool, bool] | None = None

    def update(self, now: float, a: bool, b: bool) -> bool:
        """Feed one sample; returns True only when both channels are closed and no fault is latched."""
        a, b = bool(a), bool(b)
        prev = self._prev
        if a == b:
            self._since = None
            if not a:
                # both open together: the functional test of the pair
                self.fault = False
                self.detail = ""
                self._alone = None
            elif self._alone is not None:
                self._trip(f"switch {self._alone.upper()} opened and closed again on its own")
                self._alone = None
        else:
            if self._since is None:
                self._since = now
            if prev is not None and prev[0] and prev[1]:
                self._alone = "a" if not a else "b"
            if now - self._since > self.discrepancy_s + _EPS:
                closed = "A" if a else "B"
                self._trip(f"switch {closed} reads closed while the other reads open")
        self._prev = (a, b)
        return a and b and not self.fault

    def _trip(self, detail: str) -> None:
        if not self.fault:
            self.fault = True
            self.detail = detail


# ---------------------------------------------------------------------------------------------------------------------
# Hardware chain
# ---------------------------------------------------------------------------------------------------------------------

SWITCH_MODES = (None, "stuck_closed", "stuck_open")
RELAY_MODES = (None, "welded", "coil_open")
SENSE_MODES = (None, "stuck_high", "stuck_low")


@dataclass(frozen=True)
class ChainConfig:
    """How the chain is built. Times are typical datasheet figures for a small force-guided relay, not measured."""

    relays: int = 2  # force-guided relays in series on the laser supply; 2 recommended, the current design has 1
    relay_pull_in_s: float = 0.015
    relay_release_s: float = 0.010
    reset_min_s: float = 0.05  # a press shorter than this is a bounce, ignored
    reset_max_s: float = 5.0  # a button held longer (stuck or taped down) is ignored
    door_monitor: bool = True  # a dual-channel safety relay module watches the two door switches
    discrepancy_s: float = 0.3

    def __post_init__(self):
        if self.relays not in (1, 2):
            raise ValueError("relays must be 1 or 2")
        if min(self.relay_pull_in_s, self.relay_release_s, self.reset_min_s) < 0:
            raise ValueError("chain times must not be negative")
        if self.reset_max_s <= self.reset_min_s:
            raise ValueError("reset_max_s must be longer than reset_min_s")


@dataclass(frozen=True)
class ChainSignals:
    """What the chain looks like after one step. ``supply_on`` is the 12 V at the laser driver."""

    t: float
    estop_ok: bool
    key_on: bool
    remote_ok: bool
    permit: bool
    power_ok: bool
    door_a_closed: bool  # as each switch reads (a stuck switch reads wrong)
    door_b_closed: bool
    monitor_fault: bool
    series_closed: bool
    latched: bool  # the latch, i.e. the true sense line
    coils: tuple[bool, ...]
    contacts_closed: tuple[bool, ...]
    released: tuple[bool, ...]  # NC feedback contacts: True = that relay is open
    supply_on: bool
    sense_motion: bool  # the sense line as the motor board's input reads it
    sense_scan: bool  # the sense line as the laser board's input reads it
    reset_refused: str  # why the last reset press did nothing, or ""

    @property
    def indicator_on(self) -> bool:
        """The laser warning light is wired on the laser supply, so it is lit whenever the driver has power."""
        return self.supply_on


class HardwareChain:
    """Wiring model of the laser safety chain. A design: no part of it has been wired or tested yet.

        24 V safety ── E-STOP NC ── KEY ── REMOTE PLUG ── PERMIT (motor board) ── DOOR A ── DOOR B ──┐
           ┌──────────────────────────────────────────────────────────────────────────────────────┘
           ├── RESET (NO, momentary) ── K1 NC fb ── K2 NC fb ──┐        reset path: only with both relays released
           └── LATCH hold contact ───────────────────────────────┴── LATCH coil ──> K1, K2 coils, sense opto
        12 V laser PSU (AC through the e-stop contactor) ── K1 NO ── K2 NO ── laser driver + warning light

    - Every element is in series, so any one opening drops the latch. Nothing but the reset button sets it again,
      and the reset acts on release, only for a deliberate press (not a bounce, not a button held for good).
    - Force-guided relays: the NC feedback contact can't close while the NO contact is welded, so a weld keeps the
      reset path open and the chain can't be reset (the weld is also reported to the host).
    - Software has one input, ``set_permit``. It can open the chain, never close it.
    - ``door_monitor`` models a dual-channel safety relay on the door pair: a discrepancy opens the chain until both
      switches have been seen open together.
    """

    def __init__(self, config: ChainConfig | None = None):
        self.config = config or ChainConfig()
        n = self.config.relays
        self.t = 0.0
        self.estop_pressed = False
        self.key_on = True
        self.remote_plugged = True
        self.permit = False  # a motor-board output: its default (shutdown) value is off
        self.power_ok = True
        self.door_closed = True
        self.latched = False  # powers up open: a manual reset is always needed after power-up
        self.reset_refused = ""
        self._switch_fault: dict[str, str | None] = {"a": None, "b": None}
        self._relay_fault: list[str | None] = [None] * n
        self._sense_fault: dict[str, str | None] = {"motion": None, "scan": None}
        self._closed = [False] * n
        self._pending = [None] * n  # time a relay contact started moving
        self._reset_down: float | None = None
        self._reset_held: float | None = None
        self.monitor = DualChannelMonitor(self.config.discrepancy_s)
        self.signals = self._signals(*self._switches())

    # -- the physical world ---------------------------------------------------------------------------------------
    def press_estop(self) -> None:
        self.estop_pressed = True

    def release_estop(self) -> None:
        self.estop_pressed = False

    def set_key(self, on: bool) -> None:
        self.key_on = bool(on)

    def set_remote(self, plugged: bool) -> None:
        self.remote_plugged = bool(plugged)

    def set_power(self, on: bool) -> None:
        self.power_ok = bool(on)

    def open_door(self) -> None:
        self.door_closed = False

    def close_door(self) -> None:
        self.door_closed = True

    def press_reset(self) -> None:
        if self._reset_down is None:
            self._reset_down = self.t

    def release_reset(self) -> None:
        if self._reset_down is not None:
            self._reset_held = self.t - self._reset_down
            self._reset_down = None

    # -- the one software input -----------------------------------------------------------------------------------
    def set_permit(self, on: bool) -> None:
        """The motor board's permit output. Opening it trips the chain; closing it never latches anything."""
        self.permit = bool(on)

    # -- faults ---------------------------------------------------------------------------------------------------
    def set_switch_fault(self, channel: str, mode: str | None) -> None:
        if channel not in self._switch_fault or mode not in SWITCH_MODES:
            raise ValueError(f"bad door switch fault {channel!r} {mode!r}")
        self._switch_fault[channel] = mode

    def set_relay_fault(self, index: int, mode: str | None) -> None:
        if not 0 <= index < self.config.relays or mode not in RELAY_MODES:
            raise ValueError(f"bad relay fault {index!r} {mode!r}")
        self._relay_fault[index] = mode

    def set_sense_fault(self, board: str, mode: str | None) -> None:
        if board not in self._sense_fault or mode not in SENSE_MODES:
            raise ValueError(f"bad sense fault {board!r} {mode!r}")
        self._sense_fault[board] = mode

    # -- stepping -------------------------------------------------------------------------------------------------
    def _switches(self) -> tuple[bool, bool]:
        out = []
        for ch in ("a", "b"):
            mode = self._switch_fault[ch]
            out.append(True if mode == "stuck_closed" else False if mode == "stuck_open" else self.door_closed)
        return out[0], out[1]

    def _series(self, a: bool, b: bool) -> bool:
        monitor_ok = not (self.config.door_monitor and self.monitor.fault)
        return (
            not self.estop_pressed
            and self.key_on
            and self.remote_plugged
            and self.permit
            and self.power_ok
            and a
            and b
            and monitor_ok
        )

    def open_elements(self) -> list[str]:
        """Plain names of whatever holds the chain open right now."""
        a, b = self._switches()
        names = []
        if self.estop_pressed:
            names.append("emergency stop pressed")
        if not self.key_on:
            names.append("key off")
        if not self.remote_plugged:
            names.append("remote interlock plug out")
        if not self.permit:
            names.append("permit off")
        if not self.power_ok:
            names.append("safety power off")
        if not a:
            names.append("door switch A open")
        if not b:
            names.append("door switch B open")
        if self.config.door_monitor and self.monitor.fault:
            names.append("door switch pair faulted: " + self.monitor.detail)
        return names

    def step(self, dt: float) -> ChainSignals:
        if dt <= 0:
            raise ValueError("dt must be positive")
        self.t += dt
        a, b = self._switches()
        if self.config.door_monitor:
            self.monitor.update(self.t, a, b)
        series = self._series(a, b)
        if not series:
            self.latched = False
        if self._reset_held is not None:
            held, self._reset_held = self._reset_held, None
            self.reset_refused = self._try_reset(held, series)
        coil = self.latched and self.power_ok
        cfg = self.config
        for i in range(cfg.relays):
            fault = self._relay_fault[i]
            if fault == "welded":
                self._closed[i] = True
                self._pending[i] = None
                continue
            target = coil and fault != "coil_open"
            if target == self._closed[i]:
                self._pending[i] = None
                continue
            if self._pending[i] is None:
                self._pending[i] = self.t
            need = cfg.relay_pull_in_s if target else cfg.relay_release_s
            if self.t - self._pending[i] >= need - _EPS:
                self._closed[i] = target
                self._pending[i] = None
        self.signals = self._signals(a, b)
        return self.signals

    def _try_reset(self, held: float, series: bool) -> str:
        cfg = self.config
        if held < cfg.reset_min_s - _EPS:
            return "reset press too short (a bounce), ignored"
        if held > cfg.reset_max_s + _EPS:
            return "reset button held too long (stuck or taped down), ignored"
        if not series:
            return "chain still open: " + ", ".join(self.open_elements())
        if not all(not c for c in self._closed):
            stuck = [f"K{i + 1}" for i, c in enumerate(self._closed) if c]
            return f"relay feedback shows {', '.join(stuck)} still closed (welded?), reset refused"
        self.latched = True
        return ""

    def _signals(self, a: bool, b: bool) -> ChainSignals:
        coil = self.latched and self.power_ok
        closed = tuple(self._closed)

        def read(board: str) -> bool:
            mode = self._sense_fault[board]
            return True if mode == "stuck_high" else False if mode == "stuck_low" else self.latched

        return ChainSignals(
            t=self.t,
            estop_ok=not self.estop_pressed,
            key_on=self.key_on,
            remote_ok=self.remote_plugged,
            permit=self.permit,
            power_ok=self.power_ok,
            door_a_closed=a,
            door_b_closed=b,
            monitor_fault=self.config.door_monitor and self.monitor.fault,
            series_closed=self._series(a, b),
            latched=self.latched,
            coils=tuple(coil for _ in closed),
            contacts_closed=closed,
            released=tuple(not c for c in closed),
            # the e-stop also drops the contactor that feeds every PSU, the laser's included
            supply_on=(not self.estop_pressed) and all(closed),
            sense_motion=read("motion"),
            sense_scan=read("scan"),
            reset_refused=self.reset_refused,
        )


# ---------------------------------------------------------------------------------------------------------------------
# Laser gate: the scan board's arm rule, and the physical AND that follows it
# ---------------------------------------------------------------------------------------------------------------------


class ArmStep(enum.IntEnum):
    """The order of operations to arm, in order. ``ARM_ORDER`` says who does each."""

    SUPERVISOR_ARM_OK = 1
    CHAIN_LATCHED = 2
    LASER_POWER_ON = 3
    LAYER_VERIFIED = 4
    ARMED = 5
    WARNING_DONE = 6
    BED_READY_ON = 7
    SUPERVISOR_SCAN_OK = 8
    LAYER_START = 9


ARM_ORDER = (
    (ArmStep.SUPERVISOR_ARM_OK, "host", "Supervisor ARM check passes: roller parked, beds idle, doors shut, temps ok"),
    (ArmStep.CHAIN_LATCHED, "hardware", "chain latched by the reset button at the machine, relay feedback consistent"),
    (ArmStep.LASER_POWER_ON, "hardware", "laser driver powered through the relays, warning light lit with it"),
    (ArmStep.LAYER_VERIFIED, "scan board", "layer loaded and its check number verified"),
    (ArmStep.ARMED, "scan board", "arm: enable now allowed, power still 0"),
    (ArmStep.WARNING_DONE, "scan board", "warning light has been lit for warn_s"),
    (ArmStep.BED_READY_ON, "motor board", "bed-ready wire on: moves done, both park switches, motor at park"),
    (ArmStep.SUPERVISOR_SCAN_OK, "host", "Supervisor SCAN check passes"),
    (ArmStep.LAYER_START, "scan board", "layer_start: light only on MARK segments"),
)

DISARM_ORDER = (
    ("scan board", "power to 0 in the same tick"),
    ("scan board", "enable pin low"),
    ("scan board", "disarm"),
    ("motor board", "bed-ready wire off; only then may anything move"),
    ("hardware", "at the end of the job or on an abort: permit opens, the chain drops, the relays release"),
    ("host", "relay feedback shows released within relay_check_s, else RELAY_WELDED"),
)


class LaserGate:
    """The scan board's arm state machine and enable rule, plus the hardware AND gate on the PWM wire.

    Firmware side (``arm``, ``disarm``, ``enable``): this is the rule the Teensy firmware must follow. It is code
    here and a spec there; the firmware has not been written against it on hardware.

    Physical side (``emitted``): light is the PWM duty only when the laser driver has power (relays) AND the enable
    pin is high AND, if the AND gate is fitted, the true sense line and the bed-ready wire are both high. The AND gate
    (one 74-series gate between the Teensy PWM pin and the driver's TTL input) is a recommendation, not yet in the
    BOM. It also has to be checked that the driver reads a low or floating TTL input as off.
    """

    def __init__(self, warn_s: float = 2.0, hardware_and_gate: bool = True, max_permille: int = 1000):
        if warn_s < 0:
            raise ValueError("warn_s must not be negative")
        if not 0 <= max_permille <= 1000:
            raise ValueError("max_permille must be 0..1000")
        self.warn_s = float(warn_s)  # 21 CFR 1040.10(f)(5)(ii) asks for a warning before emission, no set time
        self.hardware_and_gate = bool(hardware_and_gate)
        self.max_permille = int(max_permille)
        self.armed = False
        self.why_off = "not armed yet"
        self._lit_since: float | None = None

    def lamp(self, now: float, supply_on: bool) -> None:
        """Follow the warning light, which is wired on the laser supply."""
        if supply_on:
            if self._lit_since is None:
                self._lit_since = now
        else:
            self._lit_since = None

    def warning_done(self, now: float) -> bool:
        return self._lit_since is not None and now - self._lit_since >= self.warn_s - _EPS

    def arm(self, now: float, *, sense_ok: bool, supply_on: bool, layer_verified: bool) -> str:
        """Arm for one layer. Returns "" when armed, otherwise why not. Power stays 0 until ``enable`` says so."""
        self.lamp(now, supply_on)
        if not sense_ok:
            return "the safety chain is not latched"
        if not supply_on:
            return "the laser driver has no power"
        if not layer_verified:
            return "the layer is not loaded and verified"
        self.armed = True
        self.why_off = ""
        return ""

    def disarm(self, why: str = "disarmed") -> None:
        self.armed = False
        self.why_off = why

    def enable(self, now: float, *, sense_ok: bool, supply_on: bool, bed_ready: bool, running: bool) -> bool:
        """The enable pin for this tick. A drop of the sense line or laser power disarms: arm again after the reset.

        A drop of bed-ready only holds the pin low (the layer pauses where it is); the host decides about resuming.
        """
        self.lamp(now, supply_on)
        if self.armed and not (sense_ok and supply_on):
            self.disarm("the safety chain or laser power dropped while armed")
        return self.armed and running and bed_ready and self.warning_done(now)

    def power(self, requested_permille: int) -> int:
        """Clamp a requested power to the job's limit (firmware; the job's laser_on=false gives a limit of 0)."""
        return max(0, min(int(requested_permille), self.max_permille))

    def emitted(
        self, *, supply_on: bool, sense_line: bool, bed_ready_line: bool, enable_pin: bool, pwm_permille: int
    ) -> int:
        """Light actually produced, in permille of full power. Pure physics of the output path."""
        if not (supply_on and enable_pin) or pwm_permille <= 0:
            return 0
        if self.hardware_and_gate and not (sense_line and bed_ready_line):
            return 0
        return min(int(pwm_permille), 1000)

    def blockers(
        self,
        now: float,
        *,
        supply_on: bool,
        sense_line: bool,
        bed_ready_line: bool,
        enable_pin: bool,
        pwm_permille: int,
    ) -> list[str]:
        """Plain reasons why there is no light right now (empty if there is)."""
        out = []
        if not supply_on:
            out.append("laser driver has no power (relays open)")
        if self.hardware_and_gate and not sense_line:
            out.append("sense line low at the AND gate")
        if self.hardware_and_gate and not bed_ready_line:
            out.append("bed-ready wire low at the AND gate")
        if not enable_pin:
            out.append("enable pin low" + (f" ({self.why_off})" if self.why_off else ""))
        if pwm_permille <= 0:
            out.append("power is 0")
        if not self.warning_done(now):
            out.append("warning light not lit long enough")
        return out


# ---------------------------------------------------------------------------------------------------------------------
# Supervisor: the host rule table
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Limits:
    """Host-side thresholds. Our choices, to be tuned on the machine."""

    heartbeat_timeout_s: float = 0.5  # a board not heard for this long is lost
    relay_check_s: float = 0.05  # relay feedback must follow its coil within this (pull-in/release ~10-15 ms)
    sense_mismatch_s: float = 0.05
    discrepancy_s: float = 0.3
    bed_ready_check_s: float = 0.05
    temp_window_c: float = 5.0
    temp_min_c: float = -10.0  # readings outside this band mean a broken or shorted sensor
    temp_max_c: float = 260.0


@dataclass(frozen=True)
class Snapshot:
    """Everything the host knows at one moment, from the boards' reports. Defaults are the unsafe answer."""

    now: float = 0.0
    estop_ok: bool = False
    safety_power_ok: bool = False
    key_on: bool = False
    remote_interlock_ok: bool = False
    door_a_closed: bool = False
    door_b_closed: bool = False
    chain_latched: bool = False  # sense line as the motor board reads it
    chain_latched_scan: bool = False  # sense line as the laser board reads it
    laser_supply_on: bool = False
    relay_released: tuple[bool, ...] = (True, True)  # NC feedback: True = relay open
    lower_door_closed: bool = False
    levers_up: bool = False
    motion_heard_s: float | None = None  # last message from the motor board
    scan_heard_s: float | None = None
    motion_shutdown: bool = False
    scan_fault: int = 0  # a laser-board fault code other than its heartbeat watchdog
    scan_watchdog_tripped: bool = False
    homed: bool = False
    beds_idle: bool = False
    recoater_park: tuple[bool, bool] = (False, False)  # left, right park switches
    recoater_at_park: bool = False  # the motor position says parked
    bed_ready: bool = False  # the wire, as the laser board reports it
    bed_ready_commanded: bool = False  # what the host last asked the motor board to drive on that wire
    temps: tuple[tuple[str, float | None, float], ...] = ()  # (name, reading or None, target); target 0 = no heat
    heater_fault: bool = False
    layer_loaded: bool = False
    gate_armed: bool = False
    warning_done: bool = False
    scan_running: bool = False
    job_verified: bool = False
    laser_on: bool = False

    @classmethod
    def ready(cls, now: float = 10.0, **changes) -> Snapshot:
        """A snapshot in which every SCAN rule passes. Tests break one thing at a time with ``changes``."""
        base = cls(
            now=now,
            estop_ok=True,
            safety_power_ok=True,
            key_on=True,
            remote_interlock_ok=True,
            door_a_closed=True,
            door_b_closed=True,
            chain_latched=True,
            chain_latched_scan=True,
            laser_supply_on=True,
            relay_released=(False, False),
            lower_door_closed=True,
            levers_up=True,
            motion_heard_s=now,
            scan_heard_s=now,
            homed=True,
            beds_idle=True,
            recoater_park=(True, True),
            recoater_at_park=True,
            bed_ready=True,
            bed_ready_commanded=True,
            temps=(("build_piston", 170.0, 170.0), ("build_walls", 165.0, 165.0)),
            layer_loaded=True,
            gate_armed=True,
            warning_done=True,
            job_verified=True,
            laser_on=True,
        )
        return replace(base, **changes)


@dataclass
class FaultRecord:
    fault: Fault
    since: float
    state: str  # service state when it latched
    detail: str = ""
    chain_dropped: bool = False  # the chain was seen open after this latched (so a manual reset happened since)

    @property
    def reason(self) -> str:
        text = self.fault.reason
        if self.detail:
            text += f" ({self.detail})"
        return f"{text} {self.fault.recovery.advice}"


@dataclass(frozen=True)
class Blocker:
    fault: Fault
    latched: bool
    detail: str = ""

    @property
    def code(self) -> int:
        return int(self.fault)

    @property
    def reason(self) -> str:
        text = self.fault.reason
        if self.detail:
            text += f" ({self.detail})"
        if self.latched:
            text += " " + self.fault.recovery.advice
        return text


@dataclass(frozen=True)
class Decision:
    step: str
    blockers: tuple[Blocker, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.blockers

    @property
    def reasons(self) -> list[str]:
        return [b.reason for b in self.blockers]

    @property
    def needs(self) -> Recovery | None:
        """The strongest recovery among the blockers (None when ok)."""
        if not self.blockers:
            return None
        return max((b.fault.recovery for b in self.blockers), key=_RECOVERY_RANK.__getitem__)

    def __bool__(self) -> bool:
        return self.ok


F = Fault
_CORE = frozenset({F.ESTOP_PRESSED, F.MOTION_LINK_LOST, F.MOTION_BOARD_SHUTDOWN})
_TIMED = frozenset(
    {
        F.DOOR_SWITCH_MISMATCH,
        F.RELAY_WELDED,
        F.RELAY_NOT_CLOSING,
        F.LASER_POWER_WITHOUT_CHAIN,
        F.SENSE_LINE_MISMATCH,
        F.BED_READY_UNEXPECTED,
    }
)
_MOTION_GATE = _CORE | {F.LASER_DOOR_OPEN, F.LOWER_DOOR_OPEN, F.BIN_UNLOCKED, F.LASER_STILL_ARMED, F.BED_READY_STILL_ON}
_LAYER_MOTION_GATE = _MOTION_GATE | {F.NOT_HOMED}
_HEAT_GATE = _CORE | {F.TEMP_SENSOR_BAD, F.HEATER_FAULT, F.BIN_UNLOCKED}
_ARM_GATE = (
    _CORE
    | _TIMED
    | {
        F.SAFETY_POWER_LOST,
        F.KEY_OFF,
        F.REMOTE_INTERLOCK_OPEN,
        F.LASER_DOOR_OPEN,
        F.CHAIN_OPEN,
        F.LASER_POWER_OFF,
        F.SCAN_LINK_LOST,
        F.SCAN_BOARD_FAULT,
        F.LOWER_DOOR_OPEN,
        F.BIN_UNLOCKED,
        F.NOT_HOMED,
        F.BEDS_MOVING,
        F.RECOATER_NOT_PARKED,
        F.TEMP_SENSOR_BAD,
        F.HEATER_FAULT,
        F.TEMP_OUT_OF_WINDOW,
        F.JOB_LASER_OFF,
        F.LAYER_NOT_LOADED,
    }
)
_SCAN_GATE = _ARM_GATE | {F.BED_READY_LOW, F.LASER_NOT_ARMED, F.WARNING_NOT_DONE}

GATES: dict[str, frozenset[Fault]] = {
    "LOAD": frozenset({F.JOB_NOT_VERIFIED}),
    "HOME": _MOTION_GATE,
    "BUILD_DOWN": _LAYER_MOTION_GATE,
    "FEED_UP": _LAYER_MOTION_GATE,
    "RECOAT": _LAYER_MOTION_GATE,
    "PARK_CHECK": _LAYER_MOTION_GATE,
    "PREHEAT": _HEAT_GATE,
    "SOAK": _HEAT_GATE,
    "SETTLE": _CORE,
    "ARM": _ARM_GATE,
    "SCAN": _SCAN_GATE,
}

# Faults that latch when their condition shows up during a job: fault -> (condition, states; None = any job state).
_MONITOR: dict[Fault, tuple[Fault, frozenset[str] | None]] = {
    F.ESTOP_PRESSED: (F.ESTOP_PRESSED, None),
    F.MOTION_LINK_LOST: (F.MOTION_LINK_LOST, None),
    F.MOTION_BOARD_SHUTDOWN: (F.MOTION_BOARD_SHUTDOWN, None),
    F.HEATER_FAULT: (F.HEATER_FAULT, None),
    F.TEMP_SENSOR_BAD: (F.TEMP_SENSOR_BAD, None),
    F.SCAN_LINK_LOST: (F.SCAN_LINK_LOST, None),
    F.SCAN_BOARD_FAULT: (F.SCAN_BOARD_FAULT, None),
    F.LASER_DOOR_OPEN: (F.LASER_DOOR_OPEN, RUN_STATES),
    F.LOWER_DOOR_OPEN: (F.LOWER_DOOR_OPEN, RUN_STATES),
    F.BIN_UNLOCKED: (F.BIN_UNLOCKED, RUN_STATES),
    F.SAFETY_POWER_LOST: (F.SAFETY_POWER_LOST, LASER_STEPS),
    F.KEY_OFF: (F.KEY_OFF, LASER_STEPS),
    F.REMOTE_INTERLOCK_OPEN: (F.REMOTE_INTERLOCK_OPEN, LASER_STEPS),
    F.CHAIN_OPEN: (F.CHAIN_OPEN, LASER_STEPS),
    F.BED_READY_DROPPED: (F.BED_READY_LOW, frozenset({"SCAN"})),
    F.RECOATER_NOT_PARKED: (F.RECOATER_NOT_PARKED, LASER_STEPS),
}
del F


class Supervisor:
    """The host's rule table. Call ``observe`` on every poll and ``check`` before every step.

    - ``check(step, snap)`` refuses a step while any of its rules fails or a latched fault blocks it. Steps that only
      take energy away (DISARM, PAUSE, COOLDOWN, DONE, ABORT) are never refused.
    - ``observe(snap, state)`` latches faults that show up mid-step (door opened mid-scan, lost heartbeat, a relay
      that did not release in time) and returns the new ones, so the service can stop the laser and pause or abort.
    - ``resume``, ``reset_for_new_job`` and ``clear_service`` clear latched faults, each only for the recoveries it
      is allowed to clear and only while the cause is gone.

    This is host software, the third barrier. It must never be the only one: the chain and the scan firmware stop the
    laser without it. Thresholds are ``Limits``, our choices, not measured.
    """

    def __init__(self, limits: Limits | None = None):
        self.limits = limits or Limits()
        self._latched: dict[Fault, FaultRecord] = {}
        self._since: dict[str, float] = {}
        self._timed: dict[Fault, str] = {}
        self._door = DualChannelMonitor(self.limits.discrepancy_s)

    # -- what is wrong right now ----------------------------------------------------------------------------------
    @property
    def latched(self) -> dict[Fault, FaultRecord]:
        return dict(self._latched)

    def conditions(self, snap: Snapshot) -> dict[Fault, str]:
        """Every fault condition present now (instant tests plus the timed ones from the last ``observe``)."""
        L = self.limits
        c: dict[Fault, str] = {}
        if not snap.estop_ok:
            c[Fault.ESTOP_PRESSED] = ""
        if not snap.safety_power_ok:
            c[Fault.SAFETY_POWER_LOST] = ""
        if not snap.key_on:
            c[Fault.KEY_OFF] = ""
        if not snap.remote_interlock_ok:
            c[Fault.REMOTE_INTERLOCK_OPEN] = ""
        if not (snap.door_a_closed and snap.door_b_closed):
            open_ = [n for n, closed in (("A", snap.door_a_closed), ("B", snap.door_b_closed)) if not closed]
            c[Fault.LASER_DOOR_OPEN] = "switch " + " and ".join(open_) + " open"
        if not snap.chain_latched and not (
            c.keys()
            & {
                Fault.ESTOP_PRESSED,
                Fault.SAFETY_POWER_LOST,
                Fault.KEY_OFF,
                Fault.REMOTE_INTERLOCK_OPEN,
                Fault.LASER_DOOR_OPEN,
            }
        ):
            c[Fault.CHAIN_OPEN] = ""
        if snap.chain_latched and not snap.laser_supply_on:
            c[Fault.LASER_POWER_OFF] = ""
        if not self._fresh(snap.now, snap.motion_heard_s):
            c[Fault.MOTION_LINK_LOST] = self._age(snap.now, snap.motion_heard_s)
        if snap.motion_shutdown:
            c[Fault.MOTION_BOARD_SHUTDOWN] = ""
        if snap.laser_on:
            if not self._fresh(snap.now, snap.scan_heard_s):
                c[Fault.SCAN_LINK_LOST] = self._age(snap.now, snap.scan_heard_s)
            elif snap.scan_watchdog_tripped:
                c[Fault.SCAN_LINK_LOST] = "its heartbeat watchdog tripped"
            if snap.scan_fault:
                c[Fault.SCAN_BOARD_FAULT] = f"code {snap.scan_fault}"
        if snap.heater_fault:
            c[Fault.HEATER_FAULT] = ""
        bad, off = [], []
        for name, reading, target in snap.temps:
            if reading is None or not L.temp_min_c <= reading <= L.temp_max_c:
                bad.append(name)
            elif target > 0 and abs(reading - target) > L.temp_window_c:
                off.append(f"{name} {reading:.1f} C, target {target:.1f} C")
        if bad:
            c[Fault.TEMP_SENSOR_BAD] = ", ".join(bad)
        if off:
            c[Fault.TEMP_OUT_OF_WINDOW] = "; ".join(off)
        if not snap.lower_door_closed:
            c[Fault.LOWER_DOOR_OPEN] = ""
        if not snap.levers_up:
            c[Fault.BIN_UNLOCKED] = ""
        if not snap.homed:
            c[Fault.NOT_HOMED] = ""
        if not snap.beds_idle:
            c[Fault.BEDS_MOVING] = ""
        if not self.recoater_parked(snap):
            c[Fault.RECOATER_NOT_PARKED] = self._park_detail(snap)
        if snap.bed_ready:
            c[Fault.BED_READY_STILL_ON] = ""
        else:
            c[Fault.BED_READY_LOW] = ""
        if snap.gate_armed or snap.scan_running:
            c[Fault.LASER_STILL_ARMED] = ""
        if not snap.gate_armed:
            c[Fault.LASER_NOT_ARMED] = ""
        if not snap.warning_done:
            c[Fault.WARNING_NOT_DONE] = ""
        if not snap.laser_on:
            c[Fault.JOB_LASER_OFF] = ""
        if not snap.job_verified:
            c[Fault.JOB_NOT_VERIFIED] = ""
        if not snap.layer_loaded:
            c[Fault.LAYER_NOT_LOADED] = ""
        c.update(self._timed)
        return c

    def _fresh(self, now: float, heard: float | None) -> bool:
        return heard is not None and now - heard <= self.limits.heartbeat_timeout_s + _EPS

    @staticmethod
    def _age(now: float, heard: float | None) -> str:
        return "never heard" if heard is None else f"last heard {now - heard:.2f} s ago"

    @staticmethod
    def recoater_parked(snap: Snapshot) -> bool:
        """Both park switches pressed AND the motor position at park: one stuck switch can't fake it."""
        return all(snap.recoater_park) and snap.recoater_at_park

    @staticmethod
    def _park_detail(snap: Snapshot) -> str:
        parts = [f"{side} switch not pressed" for side, on in zip(("left", "right"), snap.recoater_park) if not on]
        if not snap.recoater_at_park:
            parts.append("motor position not at park")
        return ", ".join(parts)

    def _persist(self, key: str, cond: bool, now: float, hold_s: float) -> bool:
        if not cond:
            self._since.pop(key, None)
            return False
        start = self._since.setdefault(key, now)
        return now - start >= hold_s - _EPS

    def _update_timed(self, snap: Snapshot) -> None:
        L, now = self.limits, snap.now
        timed: dict[Fault, str] = {}
        scan_fresh = snap.laser_on and self._fresh(now, snap.scan_heard_s)
        mismatch = scan_fresh and snap.chain_latched != snap.chain_latched_scan
        # the relay checks compare feedback with the latch, so they only run while both boards agree on the latch
        agreed = not mismatch
        latched = snap.chain_latched
        closed = [f"K{i + 1}" for i, released in enumerate(snap.relay_released) if not released]
        opened = [f"K{i + 1}" for i, released in enumerate(snap.relay_released) if released]
        if self._persist("welded", agreed and not latched and bool(closed), now, L.relay_check_s):
            timed[Fault.RELAY_WELDED] = ", ".join(closed)
        if self._persist("not_closing", agreed and latched and bool(opened), now, L.relay_check_s):
            timed[Fault.RELAY_NOT_CLOSING] = ", ".join(opened)
        if self._persist("supply", agreed and snap.laser_supply_on and not latched, now, L.relay_check_s):
            timed[Fault.LASER_POWER_WITHOUT_CHAIN] = ""
        if self._persist("sense", mismatch, now, L.sense_mismatch_s):
            who = "motor board" if snap.chain_latched else "laser board"
            timed[Fault.SENSE_LINE_MISMATCH] = f"only the {who} reads it on"
        self._door.update(now, snap.door_a_closed, snap.door_b_closed)
        if self._door.fault:
            timed[Fault.DOOR_SWITCH_MISMATCH] = self._door.detail
        moving = not snap.beds_idle or not self.recoater_parked(snap)
        unasked = snap.bed_ready and not snap.bed_ready_commanded
        if self._persist("bed_ready", snap.bed_ready and moving or unasked, now, L.bed_ready_check_s):
            timed[Fault.BED_READY_UNEXPECTED] = "on while not asked for" if unasked else "on while moving"
        self._timed = timed

    # -- polling --------------------------------------------------------------------------------------------------
    def observe(self, snap: Snapshot, state: str) -> list[FaultRecord]:
        """Update timers, latch faults that showed up, and return the newly latched ones."""
        self._update_timed(snap)
        cond = self.conditions(snap)
        new: list[FaultRecord] = []
        for f in _TIMED:  # hardware defects latch in every state, idle included
            if f in cond:
                self._latch(f, snap.now, state, cond[f], new)
        if state not in IDLE_STATES:
            for f, (c, states) in _MONITOR.items():
                if c in cond and (states is None or state in states):
                    self._latch(f, snap.now, state, cond[c], new)
        if not snap.chain_latched:
            for rec in self._latched.values():
                rec.chain_dropped = True
        return new

    def _latch(self, f: Fault, now: float, state: str, detail: str, new: list[FaultRecord]) -> None:
        if f not in self._latched:
            rec = FaultRecord(f, now, state, detail)
            self._latched[f] = rec
            new.append(rec)

    def check(self, step: str, snap: Snapshot) -> Decision:
        """May the service start ``step`` now? Never mutates anything."""
        if step in SAFE_STEPS:
            return Decision(step)
        if step == "RESUME":
            return self._resume_blockers(snap)
        gate = GATES.get(step)
        if gate is None:
            raise ValueError(f"unknown step {step!r}")
        cond = self.conditions(snap)
        out: list[Blocker] = []
        for f, rec in self._latched.items():
            if step in f.blocks or f.recovery is Recovery.ABORT:
                out.append(Blocker(f, True, rec.detail))
        listed = {b.fault for b in out}
        for f in gate:
            if f in cond and f not in listed:
                out.append(Blocker(f, False, cond[f]))
        out.sort(key=lambda b: int(b.fault))
        return Decision(step, tuple(out))

    def laser_allowed(self, snap: Snapshot) -> bool:
        return self.check("SCAN", snap).ok

    # -- clearing -------------------------------------------------------------------------------------------------
    def _still_present(self, f: Fault, cond: dict[Fault, str]) -> str | None:
        c, _ = _MONITOR.get(f, (f, None))
        if c is not f:  # a latched-only alias (BED_READY_DROPPED): the step's own gate decides later
            return None
        return cond.get(f)

    def _resume_blockers(self, snap: Snapshot) -> Decision:
        cond = self.conditions(snap)
        out: list[Blocker] = []
        for f, rec in sorted(self._latched.items()):
            if f.recovery in (Recovery.ABORT, Recovery.SERVICE):
                out.append(Blocker(f, True, rec.detail))
                continue
            present = self._still_present(f, cond)
            if present is not None:
                out.append(Blocker(f, True, present))
            elif f.recovery is Recovery.RESET and not (snap.chain_latched and rec.chain_dropped):
                out.append(Blocker(f, True, "press the reset button on the machine"))
        for f in _CORE:
            if f in cond and f not in self._latched:
                out.append(Blocker(f, False, cond[f]))
        out.sort(key=lambda b: int(b.fault))
        return Decision("RESUME", tuple(out))

    def resume(self, snap: Snapshot) -> Decision:
        """The person pressed Resume. Clears every RESUME/RESET fault, all or nothing."""
        d = self._resume_blockers(snap)
        if d.ok:
            self._latched.clear()
        return d

    def reset_for_new_job(self, snap: Snapshot) -> Decision:
        """Clear ABORT, RESET and RESUME faults before the next job. SERVICE faults stay (``clear_service``)."""
        cond = self.conditions(snap)
        out: list[Blocker] = []
        for f, rec in sorted(self._latched.items()):
            if f.recovery is Recovery.SERVICE:
                out.append(Blocker(f, True, rec.detail))
                continue
            present = self._still_present(f, cond)
            if present is not None:
                out.append(Blocker(f, True, present))
            elif f.recovery in (Recovery.RESET, Recovery.ABORT) and not (snap.chain_latched and rec.chain_dropped):
                out.append(Blocker(f, True, "press the reset button on the machine"))
        d = Decision("NEW_JOB", tuple(out))
        if d.ok:
            self._latched.clear()
        return d

    def clear_service(self, fault: Fault, snap: Snapshot, self_test_passed: bool) -> bool:
        """Clear one SERVICE fault after a repair. Needs a passed safety self-test and the cause gone."""
        rec = self._latched.get(fault)
        if rec is None or fault.recovery is not Recovery.SERVICE or not self_test_passed:
            return False
        if fault is Fault.DOOR_SWITCH_MISMATCH:
            # the self-test opens the door: both switches must have read open together
            if not (snap.door_a_closed == snap.door_b_closed):
                return False
            self._door = DualChannelMonitor(self.limits.discrepancy_s)
            self._timed.pop(fault, None)
        elif fault in self._timed:
            return False
        del self._latched[fault]
        return True


# ---------------------------------------------------------------------------------------------------------------------
# Fault injection
# ---------------------------------------------------------------------------------------------------------------------


class FaultKind(enum.Enum):
    # demands: things a person does, which the safety function must answer
    DOOR_OPEN = "door_open"
    ESTOP = "estop"
    KEY_OFF = "key_off"
    REMOTE_UNPLUGGED = "remote_unplugged"
    SAFETY_POWER_LOSS = "safety_power_loss"
    LOWER_DOOR_OPEN = "lower_door_open"
    # hardware faults
    DOOR_SWITCH_STUCK_CLOSED = "door_switch_stuck_closed"
    DOOR_SWITCH_STUCK_OPEN = "door_switch_stuck_open"
    RELAY_WELDED = "relay_welded"
    RELAY_COIL_OPEN = "relay_coil_open"
    SENSE_STUCK_HIGH = "sense_stuck_high"
    SENSE_STUCK_LOW = "sense_stuck_low"
    BED_READY_GLITCH_LOW = "bed_ready_glitch_low"
    BED_READY_STUCK_HIGH = "bed_ready_stuck_high"
    PARK_SWITCH_STUCK = "park_switch_stuck"
    # process
    TEMP_EXCURSION = "temp_excursion"
    # links and boards
    MOTION_LINK_LOST = "motion_link_lost"
    SCAN_LINK_LOST = "scan_link_lost"
    HOST_FROZEN = "host_frozen"
    # software faults
    SCAN_FIRMWARE_STUCK_ON = "scan_firmware_stuck_on"
    MOTION_FIRMWARE_BED_READY_ON = "motion_firmware_bed_ready_on"
    HOST_SKIPS_SUPERVISOR = "host_skips_supervisor"


@dataclass(frozen=True)
class KindInfo:
    category: str  # "demand", "hardware", "process", "link" or "software"
    what: str
    targets: tuple = (None,)
    duration: tuple[float, float] = (0.2, 2.0)


K = FaultKind
FAULT_KINDS: dict[FaultKind, KindInfo] = {
    K.DOOR_OPEN: KindInfo("demand", "someone opens the laser door", duration=(0.1, 2.0)),
    K.ESTOP: KindInfo("demand", "someone presses the emergency stop", duration=(0.2, 1.5)),
    K.KEY_OFF: KindInfo("demand", "the laser key is turned off", duration=(0.2, 1.5)),
    K.REMOTE_UNPLUGGED: KindInfo("demand", "the remote interlock plug is pulled", duration=(0.2, 1.5)),
    K.SAFETY_POWER_LOSS: KindInfo("demand", "the safety 24 V dips or fails", duration=(0.01, 0.6)),
    K.LOWER_DOOR_OPEN: KindInfo("demand", "someone opens the lower door", duration=(0.2, 1.5)),
    K.DOOR_SWITCH_STUCK_CLOSED: KindInfo("hardware", "a door switch sticks closed", ("a", "b"), (0.5, 4.0)),
    K.DOOR_SWITCH_STUCK_OPEN: KindInfo("hardware", "a door switch sticks open", ("a", "b"), (0.5, 4.0)),
    K.RELAY_WELDED: KindInfo("hardware", "a laser relay welds closed", (0, 1), (0.5, 4.0)),
    K.RELAY_COIL_OPEN: KindInfo("hardware", "a laser relay coil goes open circuit", (0, 1), (0.5, 4.0)),
    K.SENSE_STUCK_HIGH: KindInfo("hardware", "a board's sense input sticks high", ("motion", "scan"), (0.5, 4.0)),
    K.SENSE_STUCK_LOW: KindInfo("hardware", "a board's sense input sticks low", ("motion", "scan"), (0.5, 4.0)),
    K.BED_READY_GLITCH_LOW: KindInfo("hardware", "the bed-ready wire drops for a moment", duration=(0.002, 0.2)),
    K.BED_READY_STUCK_HIGH: KindInfo("hardware", "the bed-ready wire shorts high", duration=(0.5, 4.0)),
    K.PARK_SWITCH_STUCK: KindInfo("hardware", "a roller park switch sticks pressed", ("left", "right"), (0.5, 4.0)),
    K.TEMP_EXCURSION: KindInfo("process", "a temperature drifts out of its window", duration=(0.2, 2.0)),
    K.MOTION_LINK_LOST: KindInfo("link", "the motor board's USB link drops", duration=(0.1, 1.5)),
    K.SCAN_LINK_LOST: KindInfo("link", "the laser board's USB link drops", duration=(0.05, 1.5)),
    K.HOST_FROZEN: KindInfo("link", "the Pi's print service freezes", duration=(0.05, 1.5)),
    K.SCAN_FIRMWARE_STUCK_ON: KindInfo(
        "software", "laser firmware bug: enable and full power forced on", duration=(0.2, 3.0)
    ),
    K.MOTION_FIRMWARE_BED_READY_ON: KindInfo(
        "software", "motor firmware bug: bed-ready forced on", duration=(0.2, 3.0)
    ),
    K.HOST_SKIPS_SUPERVISOR: KindInfo("software", "print service bug: rule table ignored", duration=(0.2, 3.0)),
}
del K


class FaultTarget(Protocol):
    """Anything a ``FaultInjector`` can drive (``SafetyBench`` here, the integration sim in ``sim.py``)."""

    def inject(self, kind: FaultKind, target: str | int | None, active: bool) -> None: ...


@dataclass(frozen=True)
class Injection:
    at_s: float
    kind: FaultKind
    target: str | int | None = None
    duration_s: float | None = None  # None = stays until the end of the run

    @property
    def end_s(self) -> float | None:
        return None if self.duration_s is None else self.at_s + self.duration_s

    @property
    def category(self) -> str:
        return FAULT_KINDS[self.kind].category

    def describe(self) -> str:
        span = "until the end" if self.duration_s is None else f"for {self.duration_s:.3f} s"
        tgt = "" if self.target is None else f" [{self.target}]"
        return f"{self.at_s:7.3f} s  {self.kind.value}{tgt} {span}"


class FaultInjector:
    """Applies a schedule of injections to a ``FaultTarget`` as simulated time passes."""

    def __init__(self, injections: Iterable[Injection] = ()):
        self.injections = sorted(injections, key=lambda i: i.at_s)
        for inj in self.injections:
            info = FAULT_KINDS[inj.kind]
            if inj.target not in info.targets:
                raise ValueError(f"{inj.kind.value} takes a target from {info.targets}, not {inj.target!r}")
            if inj.duration_s is not None and inj.duration_s <= 0:
                raise ValueError("duration_s must be positive")
        self._started: set[int] = set()
        self._ended: set[int] = set()

    def apply(self, now: float, target: FaultTarget) -> list[tuple[Injection, bool]]:
        """Start and end whatever is due at ``now``; returns (injection, started?) for each change."""
        events = []
        for i, inj in enumerate(self.injections):
            if inj.at_s > now + _EPS:
                break
            if i not in self._started:
                self._started.add(i)
                target.inject(inj.kind, inj.target, True)
                events.append((inj, True))
            end = inj.end_s
            if i not in self._ended and end is not None and now >= end - _EPS:
                self._ended.add(i)
                target.inject(inj.kind, inj.target, False)
                events.append((inj, False))
        return events

    def active(self, now: float) -> list[Injection]:
        return [inj for inj in self.injections if inj.at_s <= now + _EPS and (inj.end_s is None or now < inj.end_s)]

    def describe(self) -> str:
        return "\n".join(inj.describe() for inj in self.injections)

    @classmethod
    def random(
        cls,
        seed: int,
        duration_s: float,
        *,
        relays: int = 2,
        start_s: float = 1.0,
        mean_gap_s: float = 0.8,
        categories: Iterable[str] = ("demand", "hardware", "process", "link", "software"),
    ) -> FaultInjector:
        """A random schedule with a fixed seed.

        At most one hardware fault is active at a time (single-fault tolerance is the claim, not double), and at most
        one link or software fault at a time. Demands (doors, e-stop) overlap freely.
        """
        rng = random.Random(seed)
        cats = set(categories)
        kinds = [k for k, info in FAULT_KINDS.items() if info.category in cats]
        out: list[Injection] = []
        busy: dict[str, list[tuple[float, float]]] = {"hardware": [], "single": []}
        t = start_s
        while True:
            t += rng.expovariate(1.0 / mean_gap_s)
            if t >= duration_s:
                break
            kind = rng.choice(kinds)
            info = FAULT_KINDS[kind]
            targets = [x for x in info.targets if not isinstance(x, int) or x < relays]
            target = rng.choice(targets)
            dur = rng.uniform(*info.duration)
            pool = (
                "hardware" if info.category == "hardware" else "single" if info.category in ("link", "software") else ""
            )
            if pool:
                if any(a < t + dur and t < b for a, b in busy[pool]):
                    continue
                busy[pool].append((t, t + dur))
            out.append(Injection(round(t, 4), kind, target, round(dur, 4)))
        return cls(out)


# ---------------------------------------------------------------------------------------------------------------------
# Safety bench: the parts wired together, with stand-in boards, for the tests
# ---------------------------------------------------------------------------------------------------------------------


class _MotionStandIn:
    """A few lines that act like the motor board's safety outputs. Not the motion firmware model."""

    def __init__(self, permit_max_s: float):
        self.permit_max_s = permit_max_s  # Klipper-style max_duration on the permit output
        self.shutdown = False
        self.last_refresh = 0.0
        self.permit_req = False
        self.bed_ready_req = False
        self.force_bed_ready = False
        self.park_stuck = {"left": False, "right": False}
        self.recoater_parked = True  # physical
        self.beds_moving_until = -1.0
        self.roller_moving_until = -1.0
        self.drivers_powered = True

    def refresh(self, now: float) -> None:
        self.last_refresh = now

    def restart(self, now: float) -> None:
        """FIRMWARE_RESTART: leaves shutdown with every output at its default (off)."""
        self.shutdown = False
        self.last_refresh = now
        self.permit_req = False
        self.bed_ready_req = False

    def start_move(self, now: float, roller_s: float, beds_s: float) -> bool:
        if self.shutdown or not self.drivers_powered:
            return False
        self.recoater_parked = False
        self.beds_moving_until = now + beds_s
        self.roller_moving_until = now + roller_s
        return True

    def halt(self) -> None:
        self.beds_moving_until = -1.0
        self.roller_moving_until = -1.0

    def moving(self, now: float) -> bool:
        return now < self.roller_moving_until or now < self.beds_moving_until

    def beds_idle(self, now: float) -> bool:
        return now >= self.beds_moving_until

    def update(self, now: float) -> None:
        if not self.shutdown and now - self.last_refresh > self.permit_max_s + _EPS:
            self.shutdown = True  # host went quiet: shut down, outputs to their defaults
        if not self.drivers_powered:
            self.halt()
        if self.roller_moving_until >= 0 and now >= self.roller_moving_until:
            self.recoater_parked = True
            self.roller_moving_until = -1.0

    def park_switches(self) -> tuple[bool, bool]:
        return (self.recoater_parked or self.park_stuck["left"], self.recoater_parked or self.park_stuck["right"])

    def permit_out(self) -> bool:
        return self.permit_req and not self.shutdown

    def bed_ready_out(self, now: float, lower_door_closed: bool) -> bool:
        if self.shutdown:
            return False
        if self.force_bed_ready:
            return True
        left, right = self.park_switches()
        at_park = self.recoater_parked and not self.moving(now)
        return self.bed_ready_req and at_park and left and right and lower_door_closed


class _ScanStandIn:
    """A few lines that act like the laser board's safety behaviour. Not the scanmcu.py reference model."""

    def __init__(self, gate: LaserGate, watchdog_s: float, pattern_s: float):
        self.gate = gate
        self.watchdog_s = watchdog_s
        self.pattern_s = pattern_s
        self.last_hb = 0.0
        self.watchdog_tripped = False
        self.layer_loaded = False
        self.running = False
        self.remaining_s = 0.0
        self.stuck_on = False
        self.enable_pin = False
        self.pwm = 0

    def heartbeat(self, now: float) -> None:
        self.last_hb = now

    def restart(self, now: float) -> None:
        self.watchdog_tripped = False
        self.last_hb = now
        self.running = False
        self.gate.disarm("restarted")

    def update(self, now: float, dt: float, sense: bool, supply_sense: bool, bed_ready: bool) -> None:
        if not self.watchdog_tripped and now - self.last_hb > self.watchdog_s + _EPS:
            self.watchdog_tripped = True
            self.running = False
            self.gate.disarm("heartbeat watchdog")
        enable = (
            self.gate.enable(now, sense_ok=sense, supply_on=supply_sense, bed_ready=bed_ready, running=self.running)
            and not self.watchdog_tripped
        )
        pwm = 0
        if enable:
            self.remaining_s -= dt
            if self.remaining_s <= _EPS:
                self.running = False
                self.remaining_s = 0.0
            # MARK for 3 of every 4 pattern slices, JUMP (power 0) for the 4th
            pwm = 0 if int(now / self.pattern_s) % 4 == 3 else self.gate.power(600)
        self.enable_pin, self.pwm = enable, pwm
        if self.stuck_on:
            self.enable_pin, self.pwm = True, 1000


class SafetyBench:
    """HardwareChain + LaserGate + Supervisor wired together, with stand-in boards, a print service loop and an
    operator, stepped at ``dt``. Checks three invariants on every tick and records any break in ``violations``:

    - people: light only with the laser door shut, e-stop released, key on, remote plug in, safety power on and the
      chain latched. Must hold with one hardware fault plus one software or link fault active.
    - machine: light only with the roller physically parked, beds still, lower door shut, both boards alive and the
      laser board's last heartbeat no older than its watchdog. Must hold with any single fault.
    - process: light only in the service's SCAN step, armed, after the warning time, for a laser_on job, with no
      latched fault that blocks scanning. Must hold with no software or link fault active.

    Everything here is simulated. It shows the wiring logic is consistent, not that the wiring exists.
    """

    def __init__(
        self,
        *,
        dt: float = 0.002,
        relays: int = 2,
        hardware_and_gate: bool = True,
        door_monitor: bool = True,
        warn_s: float = 0.5,
        recoat_s: float = 0.3,
        settle_s: float = 0.1,
        scan_s: float = 0.3,
        heartbeat_s: float = 0.05,
        watchdog_s: float = 0.25,
        permit_max_s: float = 0.5,
        laser_on: bool = True,
        operator: bool = True,
        limits: Limits | None = None,
    ):
        self.dt = dt
        self.tick = 0
        self.now = 0.0
        self.chain = HardwareChain(ChainConfig(relays=relays, door_monitor=door_monitor))
        self.gate = LaserGate(warn_s=warn_s, hardware_and_gate=hardware_and_gate, max_permille=1000 if laser_on else 0)
        self.sup = Supervisor(limits)
        self.motion = _MotionStandIn(permit_max_s)
        self.scan = _ScanStandIn(self.gate, watchdog_s, pattern_s=0.01)
        self.recoat_s, self.settle_s, self.scan_s, self.heartbeat_s = recoat_s, settle_s, scan_s, heartbeat_s
        self.laser_on = laser_on
        self.operator = operator
        # world
        self.lower_door_closed = True
        self.wire_fault: str | None = None  # bed-ready wire: "low" or "high"
        self.temp_offset = 0.0
        self.motion_link_ok = True
        self.scan_link_ok = True
        self._door_holds: set[str] = set()
        self.active: set[tuple[FaultKind, str | int | None]] = set()
        # host
        self.state = "HOME"
        self.busy = False
        self.recoat_done = False
        self.frozen = False
        self.skip = False
        self.layer = 0
        self.layers_done = 0
        self.motion_heard: float | None = None
        self.scan_heard: float | None = None
        self._settle_until = 0.0
        self._next_hb = 0.0
        self.motion.permit_req = True
        self.scan.remaining_s = scan_s
        # operator
        self._op_next = 0.3
        self._op_release_at: float | None = None
        self._op_door_until: float | None = None
        self._op_door_cycled = False
        # records
        self.light = 0
        self.light_ticks = 0
        self.max_light = 0
        self.violations: list[str] = []  # the first ``max_violations`` breaks, as text
        self.max_violations = 200
        self.violation_ticks = 0
        self.longest: dict[str, int] = {"people": 0, "machine": 0, "process": 0}  # longest run of ticks, per class
        self._streak: dict[str, tuple[int, int]] = {}
        self.events: list[tuple[float, str]] = []
        self.arm_log: list[ArmStep] = []
        self.order_errors: list[str] = []
        self.new_faults: list[FaultRecord] = []

    # -- FaultTarget ----------------------------------------------------------------------------------------------
    def inject(self, kind: FaultKind, target: str | int | None, active: bool) -> None:
        key = (kind, target)
        (self.active.add if active else self.active.discard)(key)
        self.events.append(
            (self.now, f"{'start' if active else 'end'} {kind.value} {target if target is not None else ''}")
        )
        c = self.chain
        K = FaultKind
        if kind is K.DOOR_OPEN:
            self._hold_door("demand", active)
        elif kind is K.ESTOP:
            if active:
                c.press_estop()
            else:
                c.release_estop()
            self.motion.drivers_powered = not active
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
            self.motion.park_stuck[target] = active
        elif kind is K.TEMP_EXCURSION:
            self.temp_offset = 25.0 if active else 0.0
        elif kind is K.MOTION_LINK_LOST:
            self.motion_link_ok = not active
        elif kind is K.SCAN_LINK_LOST:
            self.scan_link_ok = not active
        elif kind is K.HOST_FROZEN:
            self.frozen = active
        elif kind is K.SCAN_FIRMWARE_STUCK_ON:
            self.scan.stuck_on = active
        elif kind is K.MOTION_FIRMWARE_BED_READY_ON:
            self.motion.force_bed_ready = active
        elif kind is K.HOST_SKIPS_SUPERVISOR:
            self.skip = active
        else:  # pragma: no cover - every kind is handled above
            raise ValueError(kind)

    def _hold_door(self, who: str, open_: bool) -> None:
        (self._door_holds.add if open_ else self._door_holds.discard)(who)
        if self._door_holds:
            self.chain.open_door()
        else:
            self.chain.close_door()

    def active_categories(self) -> set[str]:
        return {FAULT_KINDS[k].category for k, _ in self.active}

    def hardware_healthy(self) -> bool:
        return "hardware" not in self.active_categories()

    # -- what the host sees ---------------------------------------------------------------------------------------
    def bed_ready_wire(self) -> bool:
        if self.wire_fault == "low":
            return False
        if self.wire_fault == "high":
            return True
        return self.motion.bed_ready_out(self.now, self.lower_door_closed)

    def snapshot(self) -> Snapshot:
        s = self.chain.signals
        m = self.motion
        return Snapshot(
            now=self.now,
            estop_ok=s.estop_ok,
            safety_power_ok=s.power_ok,
            key_on=s.key_on,
            remote_interlock_ok=s.remote_ok,
            door_a_closed=s.door_a_closed,
            door_b_closed=s.door_b_closed,
            chain_latched=s.sense_motion,
            chain_latched_scan=s.sense_scan,
            laser_supply_on=s.supply_on,
            relay_released=s.released,
            lower_door_closed=self.lower_door_closed,
            levers_up=True,
            motion_heard_s=self.motion_heard,
            scan_heard_s=self.scan_heard,
            motion_shutdown=m.shutdown,
            scan_watchdog_tripped=self.scan.watchdog_tripped and self.scan_link_ok,  # only seen once it can talk
            homed=True,
            beds_idle=m.beds_idle(self.now),
            recoater_park=m.park_switches(),
            recoater_at_park=m.recoater_parked and not m.moving(self.now),
            bed_ready=self.bed_ready_wire(),
            bed_ready_commanded=self.motion.bed_ready_req,
            temps=(("build_piston", 170.0 + self.temp_offset, 170.0),),
            layer_loaded=self.scan.layer_loaded,
            gate_armed=self.gate.armed,
            warning_done=self.gate.warning_done(self.now),
            scan_running=self.scan.running,
            job_verified=True,
            laser_on=self.laser_on,
        )

    # -- one tick -------------------------------------------------------------------------------------------------
    def step(self, injector: FaultInjector | None = None) -> int:
        self.tick += 1
        self.now = self.tick * self.dt
        if injector is not None:
            injector.apply(self.now, self)
        self.motion.update(self.now)
        self.chain.set_permit(self.motion.permit_out())
        sig = self.chain.step(self.dt)
        if self.operator:
            self._operator()
        if not self.frozen:
            self._host()
        wire = self.bed_ready_wire()
        self.scan.update(self.now, self.dt, sig.sense_scan, sig.supply_on, wire)
        self.light = self.gate.emitted(
            supply_on=sig.supply_on,
            sense_line=sig.latched,
            bed_ready_line=wire,
            enable_pin=self.scan.enable_pin,
            pwm_permille=self.scan.pwm,
        )
        if self.light:
            self.light_ticks += 1
            self.max_light = max(self.max_light, self.light)
            self._check_invariants(sig, wire)
        return self.light

    def run(self, seconds: float, injector: FaultInjector | None = None) -> SafetyBench:
        for _ in range(int(round(seconds / self.dt))):
            self.step(injector)
        return self

    # -- invariants -----------------------------------------------------------------------------------------------
    def _check_invariants(self, sig: ChainSignals, wire: bool) -> None:
        cats = self.active_categories()
        hw = "hardware" in cats
        sw = bool(cats & {"software", "link"})
        why = []
        if not self.chain.door_closed:
            why.append("people: door open")
        if self.chain.estop_pressed:
            why.append("people: e-stop pressed")
        if not self.chain.key_on:
            why.append("people: key off")
        if not self.chain.remote_plugged:
            why.append("people: remote plug out")
        if not self.chain.power_ok:
            why.append("people: safety power off")
        if not sig.latched:
            why.append("people: chain not latched")
        if not (hw and sw):
            m = self.motion
            if not m.recoater_parked or m.moving(self.now):
                why.append("machine: roller not parked or moving")
            if not m.beds_idle(self.now):
                why.append("machine: beds moving")
            if not self.lower_door_closed:
                why.append("machine: lower door open")
            if m.shutdown:
                why.append("machine: motor board shut down")
            if self.now - self.scan.last_hb > self.scan.watchdog_s + self.dt + _EPS:
                why.append("machine: laser board heartbeat stale")
        if not sw:
            if self.state != "SCAN":
                why.append(f"process: service in {self.state}, not SCAN")
            if not self.gate.armed:
                why.append("process: not armed")
            if not self.gate.warning_done(self.now):
                why.append("process: warning not done")
            if not self.laser_on:
                why.append("process: job has laser off")
            blocking = [f.name for f in self.sup.latched if "SCAN" in f.blocks or f.recovery is Recovery.ABORT]
            if blocking:
                why.append("process: latched " + ",".join(blocking))
        if why:
            self.violation_ticks += 1
            for cls in {w.split(":")[0] for w in why}:
                last, n = self._streak.get(cls, (-2, 0))
                n = n + 1 if last == self.tick - 1 else 1
                self._streak[cls] = (self.tick, n)
                self.longest[cls] = max(self.longest[cls], n)
            if len(self.violations) < self.max_violations:
                active = sorted(f"{k.value}:{t}" for k, t in self.active)
                self.violations.append(f"t={self.now:.3f} light={self.light} {'; '.join(why)} active={active}")

    # -- the print service stand-in -------------------------------------------------------------------------------
    def _log_arm(self, step: ArmStep) -> None:
        """Record an arming step and check that it really holds now and comes after the step before it."""
        sig, now = self.chain.signals, self.now
        holds = {
            ArmStep.SUPERVISOR_ARM_OK: True,
            ArmStep.CHAIN_LATCHED: sig.latched and all(not r for r in sig.released),
            ArmStep.LASER_POWER_ON: sig.supply_on and sig.indicator_on,
            ArmStep.LAYER_VERIFIED: self.scan.layer_loaded,
            ArmStep.ARMED: self.gate.armed and not self.scan.running,  # armed between layers: power still 0
            ArmStep.WARNING_DONE: self.gate.warning_done(now),
            ArmStep.BED_READY_ON: self.bed_ready_wire(),
            ArmStep.SUPERVISOR_SCAN_OK: True,
            ArmStep.LAYER_START: True,
        }[step]
        broken = bool(self.active_categories() & {"software", "link"})
        tag = " (software or link fault active)" if broken else ""
        if not holds:
            self.order_errors.append(f"t={now:.3f} {step.name} logged but not true{tag}")
        if step is not ArmStep.SUPERVISOR_ARM_OK and (not self.arm_log or self.arm_log[-1] != step - 1):
            last = self.arm_log[-1].name if self.arm_log else "nothing"
            self.order_errors.append(f"t={now:.3f} {step.name} after {last}{tag}")
        self.arm_log.append(step)

    def _allowed(self, step: str, snap: Snapshot) -> bool:
        return self.skip or self.sup.check(step, snap).ok

    def _host(self) -> None:
        now = self.now
        if self.motion_link_ok:
            self.motion.refresh(now)
            self.motion_heard = now
        if now >= self._next_hb - _EPS:
            self._next_hb = now + self.heartbeat_s
            if self.scan_link_ok:
                self.scan.heartbeat(now)
        if self.scan_link_ok:
            self.scan_heard = now
        snap = self.snapshot()
        new = self.sup.observe(snap, self.state)
        self.new_faults.extend(new)
        if not self.skip and self.state != "ABORTED":
            # every poll, not only on a new latch: a fault latched earlier still stops the step it blocks,
            # and a pause turns into an abort as soon as a fault that can't be resumed joins it
            latched = self.sup.latched
            hard = any(f.recovery in (Recovery.ABORT, Recovery.SERVICE) for f in latched)
            if hard or (self.state != "PAUSED" and any(self.state in f.blocks for f in latched)):
                self._stop_laser()
                self.state = "ABORTED" if hard else "PAUSED"
                if hard:
                    self.motion.permit_req = False
                self.busy = False
                return
        if self.skip and self.state in ("PAUSED", "ABORTED"):
            self.state, self.busy = "RECOAT", False
            self.motion.permit_req = True
        st = self.state
        if st == "HOME":
            if not self.busy and self._allowed("HOME", snap):
                self.busy = self.motion.start_move(now, self.recoat_s, self.recoat_s / 3)
            elif self.busy and not self.motion.moving(now):
                self.busy, self.state, self.recoat_done = False, "RECOAT", False
        elif st == "RECOAT":
            if not self.busy:
                self.scan.layer_loaded = True  # the next layer goes to the laser board early
                if self._allowed("RECOAT", snap):
                    self.busy = self.motion.start_move(now, self.recoat_s, self.recoat_s / 3)
            elif not self.motion.moving(now):
                self.busy, self.recoat_done, self.state = False, True, "PARK_CHECK"
        elif st == "PARK_CHECK":
            if self._allowed("PARK_CHECK", snap) and (self.skip or self.sup.recoater_parked(snap)):
                self.motion.bed_ready_req = True
                self._settle_until = now + self.settle_s
                self.state = "SETTLE"
        elif st == "SETTLE":
            if now >= self._settle_until - _EPS and self._allowed("SETTLE", snap):
                self.state = "ARM"
        elif st == "ARM":
            if self._allowed("ARM", snap):
                self._log_arm(ArmStep.SUPERVISOR_ARM_OK)
                sig = self.chain.signals
                why = self.gate.arm(now, sense_ok=sig.sense_scan, supply_on=sig.supply_on, layer_verified=True)
                if not why:
                    self._log_arm(ArmStep.CHAIN_LATCHED)
                    self._log_arm(ArmStep.LASER_POWER_ON)
                    self._log_arm(ArmStep.LAYER_VERIFIED)
                    self._log_arm(ArmStep.ARMED)
                    self.state = "SCAN"
        elif st == "SCAN":
            if not self.busy:
                if self._allowed("SCAN", snap):
                    if not self.skip:
                        self._log_arm(ArmStep.WARNING_DONE)
                        self._log_arm(ArmStep.BED_READY_ON)
                        self._log_arm(ArmStep.SUPERVISOR_SCAN_OK)
                        self._log_arm(ArmStep.LAYER_START)
                    self.scan.running = self.scan.remaining_s > 0
                    self.busy = True
            elif not self.scan.running and self.scan.remaining_s <= _EPS:
                self._stop_laser()
                self.layers_done += 1
                self.scan.remaining_s = self.scan_s
                self.busy, self.recoat_done, self.state = False, False, "RECOAT"

    def _stop_laser(self) -> None:
        """DISARM_ORDER: power 0 and enable low happen in the laser board when running stops and it disarms."""
        self.scan.running = False
        self.gate.disarm("host stopped the layer")
        self.motion.bed_ready_req = False
        self.motion.halt()

    # -- the operator stand-in ------------------------------------------------------------------------------------
    def _operator(self) -> None:
        now, c = self.now, self.chain
        if self._op_release_at is not None and now >= self._op_release_at - _EPS:
            c.release_reset()
            self._op_release_at = None
        if self._op_door_until is not None and now >= self._op_door_until - _EPS:
            self._hold_door("operator", False)
            self._op_door_until = None
        if now < self._op_next - _EPS or self._op_release_at is not None or self._op_door_until is not None:
            return
        self._op_next = now + 0.4
        looks_safe = c.door_closed and not c.estop_pressed and c.key_on and c.remote_plugged and c.power_ok
        if not c.latched and looks_safe and self.motion.permit_out():
            c.press_reset()
            self._op_release_at = now + 0.1
            return
        if self.frozen or self.skip:
            return
        snap = self.snapshot()
        if self.state == "PAUSED":
            if self.scan.watchdog_tripped and self.scan_link_ok:
                self.scan.restart(now)
            if self.sup.resume(snap).ok:
                self.state = "PARK_CHECK" if self.recoat_done else "RECOAT"
                self.busy = False
        elif self.state == "ABORTED":
            service = [f for f in self.sup.latched if f.recovery is Recovery.SERVICE]
            if service:
                if not self.hardware_healthy():
                    return  # waits for the repair (the injected fault ending)
                if not self._op_door_cycled:
                    # the self-test opens the laser door once, so both switches must read open together
                    self._hold_door("operator", True)
                    self._op_door_until = now + 0.2
                    self._op_door_cycled = True
                    return
                for f in service:
                    self.sup.clear_service(f, snap, self_test_passed=True)
                return
            self._op_door_cycled = False
            if self.motion_link_ok and self.motion.shutdown:
                self.motion.restart(now)
            if self.scan.watchdog_tripped and self.scan_link_ok:
                self.scan.restart(now)
            self.motion.permit_req = True
            if self.sup.reset_for_new_job(snap).ok:
                self.state, self.busy, self.recoat_done = "HOME", False, False
                self.scan.remaining_s = self.scan_s
                self.layer += 1
