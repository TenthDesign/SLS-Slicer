"""Which object id (oid) is which pin on the motion board: the one table the print service, both simulated motion
boards and the stock-Klipper adapter use. SIMULATED ONLY: no pin here has been wired or measured.

Before this module, ``service.BoardMap`` numbered objects one way and ``klipper_mcu.layout_from_profile`` another, so
the stock-Klipper path could not run the service's messages. Now ``BoardMap.for_profile`` is the only place that
hands out oids and pins:

- MOTION oids (what the service puts in ``commands.MOTION`` messages): steppers 0-3, homing switches 10-13, the
  thirteen safety inputs 14-26 (``INPUT_NAMES`` order), heater outputs 30+, thermistors 40+, bed-ready 50,
  permit 51, stepper enables 60-63. Oids are per message kind (a stepper and a heater may share a number); the
  ranges are kept apart only to make logs easy to read.
- Pins, as Klipper config files write them (``!`` inverted, ``^`` pull-up), from ``job/boards.py`` (Klipper's own
  example config for the board) plus ``OCTOPUS_SAFETY_PINS`` below for the inputs Klipper's example doesn't name.
- ``motion_config_messages`` is the one list of MOTION config messages for a profile. The service sends it at
  connect; ``klipper_mcu.KlipperMotionPort`` builds the board's Klipper configuration from the same list.

Input polarity: every input reports 1 for "closed / pressed / OK". Homing switches read high when pressed (``^``,
as Tenth's printer.cfg had them). Safety inputs are active low with a pull-up (``^!``): a closed contact or a lit
opto pulls the pin to ground, so a broken wire reads as "open / not OK". The bed-ready sense pin reads the bed-ready
line itself, which has its own pull-down after the series switches (see docs/notes/machine-safety.md).

``MotionShutdown`` is the MOTION ``shutdown.reason`` vocabulary, shared by the Tenth reference firmware in the sim and
by the Klipper adapter (``klipper_mcu.SHUTDOWN_REASONS`` maps Klipper's own shutdown strings onto it).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from .commands import MOTION_HZ

__all__ = [
    "INPUT_NAMES",
    "OCTOPUS_SAFETY_PINS",
    "BoardMap",
    "MotionShutdown",
    "Wire",
    "motion_config_messages",
]

INPUT_NAMES = (
    "estop",
    "key",
    "remote",
    "door_a",
    "door_b",
    "chain",
    "laser_supply",
    "relay_k1",
    "relay_k2",
    "safety_power",
    "lower_door",
    "levers",
    "bed_ready_sense",
)

# Octopus V1.1 pins for the safety inputs. The DIAG4..DIAG7 inputs are job/boards.py's inputs[4..7] (Tenth's
# printer.cfg already used DIAG4 for a bin lever and DIAG6 for the lower door); the rest are free GPIO on the EXP1 and
# EXP2 headers, named in Klipper's config/generic-bigtreetech-octopus-v1.1.cfg [board_pins] aliases (EXP1_2=PE7,
# EXP1_4=PE10, EXP1_5=PE12 .. EXP1_8=PE15, EXP2_3=PB1, EXP2_4=PA4, EXP2_10=PC5). These are 3.3 V pins: every safety
# signal reaches them through an opto or a divider, never straight from the 24 V chain. Not checked on a board.
OCTOPUS_SAFETY_PINS: dict[str, str] = {
    "estop": "^!PG13",  # DIAG5
    "key": "^!PG15",  # DIAG7
    "remote": "^!PE7",  # EXP1_2
    "door_a": "^!PE10",  # EXP1_4
    "door_b": "^!PE12",  # EXP1_5
    "chain": "^!PE13",  # EXP1_6 (latch sense opto)
    "laser_supply": "^!PE14",  # EXP1_7 (12 V laser supply sense opto)
    "relay_k1": "^!PE15",  # EXP1_8 (K1 NC feedback contact)
    "relay_k2": "^!PB1",  # EXP2_3 (K2 NC feedback contact)
    "safety_power": "^!PA4",  # EXP2_4 (24 V safety supply sense opto)
    "lower_door": "^!PG14",  # DIAG6, as printer.cfg had it
    "levers": "^!PG12",  # DIAG4, both bin levers in series
    "bed_ready_sense": "PC5",  # EXP2_10: the bed-ready line after the series switches (its own pull-down)
}

OUTPUT_DEADMAN_S = 1.0  # bed-ready and permit: on Klipper, the board shuts down if not refreshed within this
HEATER_DEADMAN_S = 3.0  # thermal.MAX_HEAT_S, for a heater configured without a sensor (held off)


class MotionShutdown(IntEnum):
    """``shutdown.reason`` codes of the motion board. 1-10 are what the sim's Tenth reference firmware raises;
    11-14 and 255 come from stock Klipper's shutdown strings (``klipper_mcu.SHUTDOWN_REASONS``)."""

    HEARTBEAT_LOST = 1
    ADC_OUT_OF_RANGE = 2
    PWM_TIMEOUT = 3
    STEP_IN_PAST = 4
    RESET_WHILE_MOVING = 5
    EMERGENCY_STOP = 6
    NO_STEP_CLOCK = 7
    TIMER_TOO_CLOSE = 8
    BAD_MESSAGE = 9
    UNKNOWN_OID = 10
    OUTPUT_TIMEOUT = 11
    MAX_DURATION_EXCEEDED = 12
    MOVE_QUEUE_OVERFLOW = 13
    BAD_CONFIG = 14
    UNKNOWN = 255

    @property
    def reason(self) -> str:
        return _SHUTDOWN_TEXT[self]


_SHUTDOWN_TEXT = {
    MotionShutdown.HEARTBEAT_LOST: "it stopped hearing from the Pi",
    MotionShutdown.ADC_OUT_OF_RANGE: "a temperature reading left its safe range",
    MotionShutdown.PWM_TIMEOUT: "a heater was left on without a fresh command",
    MotionShutdown.STEP_IN_PAST: "a motor move arrived too late",
    MotionShutdown.RESET_WHILE_MOVING: "a motor clock was reset while the motor still had steps",
    MotionShutdown.EMERGENCY_STOP: "the Pi sent an emergency stop",
    MotionShutdown.NO_STEP_CLOCK: "a motor move came before its clock was set",
    MotionShutdown.TIMER_TOO_CLOSE: "a timed command arrived too late",
    MotionShutdown.BAD_MESSAGE: "it got a message it could not use",
    MotionShutdown.UNKNOWN_OID: "it got a command for a part it doesn't have",
    MotionShutdown.OUTPUT_TIMEOUT: (
        "an output's time limit ran out with no fresh command from the Pi (the Pi went quiet or fell behind)"
    ),
    MotionShutdown.MAX_DURATION_EXCEEDED: "the Pi scheduled an output change later than the output's time limit",
    MotionShutdown.MOVE_QUEUE_OVERFLOW: "the Pi sent more timed commands than the board has room for",
    MotionShutdown.BAD_CONFIG: "it could not carry out its configuration (a pin or part it doesn't have)",
    MotionShutdown.UNKNOWN: "a reason Tenth doesn't know (the board's own words are in the log)",
}


@dataclass(frozen=True)
class Wire:
    """One object on the board and its pin(s), as Klipper config files write pins."""

    kind: str  # "stepper", "endstop", "input", "heater", "thermistor", "output"
    oid: int  # MOTION oid (per kind)
    name: str
    pin: str  # the step pin for a stepper
    dir_pin: str = ""  # steppers only
    uart_pin: str = ""  # steppers only (TMC2209 single-wire UART)
    stepper_oid: int | None = None  # endstops: the stepper this switch stops when homing
    deadman_s: float = 0.0  # outputs: Klipper max_duration (0 = none)


@dataclass(frozen=True)
class BoardMap:
    """Which MOTION oid is which pin on the motion board (see the module docstring). Use ``for_profile``.

    Every sensed input, door switches and relay feedback included, is reported to the service as ``endstop_state``
    with ``triggered`` 1 meaning "closed / pressed / OK" (see ``INPUT_NAMES``), whichever firmware runs the board.
    """

    build_stepper: int = 0
    feed_stepper: int = 1
    recoater_steppers: tuple[int, ...] = (2, 3)
    build_endstop: int = 10
    feed_endstop: int = 11
    park_endstops: tuple[int, ...] = (12, 13)
    inputs: tuple[tuple[str, int], ...] = tuple((n, 14 + i) for i, n in enumerate(INPUT_NAMES))
    bed_ready_out: int = 50
    permit_out: int = 51
    enable_outs: tuple[int, ...] = (60, 61, 62, 63)  # one per stepper, in stepper order
    heaters: tuple[tuple[str, int, int | None], ...] = ()  # (heater name, pwm oid, analog-in oid or None)
    board: str = "octopus-v1.1"
    wires: tuple[Wire, ...] = ()  # every object's pins; filled by for_profile

    @classmethod
    def for_profile(cls, machine) -> BoardMap:
        """The map for a ``job.profile.MachineProfile``: oids as above, pins from ``job/boards.py``.

        Pins are only filled in for the BTT Octopus V1.1 (the only board with ``OCTOPUS_SAFETY_PINS``); for another
        board the oids are the same and ``wires`` holds only what ``job/boards.py`` names.
        """
        from ..job.boards import BOARDS

        heaters = tuple((h.name, 30 + i, (40 + i) if h.sensor else None) for i, h in enumerate(machine.heaters))
        n = machine.recoater.motors
        base = cls(recoater_steppers=(2, 3)[:n], park_endstops=(12, 13)[:n], heaters=heaters,
                   enable_outs=(60, 61, 62, 63)[: 2 + n], board=machine.board)  # fmt: skip
        b = BOARDS[machine.board]
        steppers = [base.build_stepper, base.feed_stepper, *base.recoater_steppers]
        names = ["build_bed", "feed_bed", "recoater_left", "recoater_right"][: len(steppers)]
        endstops = [base.build_endstop, base.feed_endstop, *base.park_endstops]
        wires: list[Wire] = []
        for i, (oid, name) in enumerate(zip(steppers, names)):
            mot = b.motors[i]
            wires.append(Wire("stepper", oid, name, mot.step, mot.dir, mot.uart))
            wires.append(Wire("output", base.enable_outs[i], f"{name}_enable", mot.enable))
            wires.append(Wire("endstop", endstops[i], name, "^" + b.inputs[i], stepper_oid=oid))
        if machine.board == "octopus-v1.1":
            for name, oid in base.inputs:
                wires.append(Wire("input", oid, name, OCTOPUS_SAFETY_PINS[name]))
        for (name, pwm, adc), h in zip(heaters, machine.heaters):
            wires.append(Wire("heater", pwm, name, b.heaters[h.output]))
            if adc is not None:
                wires.append(Wire("thermistor", adc, name, b.temps[h.sensor]))
        wires.append(Wire("output", base.bed_ready_out, "bed_ready", b.gpio[0], deadman_s=OUTPUT_DEADMAN_S))
        wires.append(Wire("output", base.permit_out, "permit", b.gpio[2], deadman_s=OUTPUT_DEADMAN_S))
        bare = [w.pin.lstrip("!^~") for w in wires] + [p for w in wires for p in (w.dir_pin, w.uart_pin) if p]
        dup = sorted({p for p in bare if bare.count(p) > 1})
        if dup:
            raise ValueError(f"pins used twice on the {b.name}: {', '.join(dup)}")
        return cls(**{**base.__dict__, "wires": tuple(wires)})

    def input_oid(self, name: str) -> int:
        return dict(self.inputs)[name]

    @property
    def stepper_endstops(self) -> dict[int, int]:
        """stepper oid -> its endstop oid."""
        out = {self.build_stepper: self.build_endstop, self.feed_stepper: self.feed_endstop}
        out.update(zip(self.recoater_steppers, self.park_endstops))
        return out

    @property
    def steppers(self) -> tuple[int, ...]:
        return (self.build_stepper, self.feed_stepper, *self.recoater_steppers)

    @property
    def all_inputs(self) -> tuple[int, ...]:
        return (self.build_endstop, self.feed_endstop, *self.park_endstops, *(o for _, o in self.inputs))

    def wire(self, kind: str, oid: int) -> Wire:
        for w in self.wires:
            if w.kind == kind and w.oid == oid:
                return w
        raise KeyError(f"no {kind} with oid {oid} on this board map")

    def wires_of(self, kind: str) -> tuple[Wire, ...]:
        return tuple(w for w in self.wires if w.kind == kind)


def motion_config_messages(machine, board_map: BoardMap | None = None, channels=None) -> list[tuple[str, dict]]:
    """Every MOTION config message for this profile, in the order the service sends them.

    ``channels``: the service's ``thermal.HeaterChannel`` objects by name (their windows come from the sensor and
    the heater's limits, not from the PID gains); None builds the same channels from the profile. A heater without a
    sensor gets an output that is configured and held off.
    """
    from .motion import axes_from_profile
    from .thermal import HeaterGroup

    m = board_map or BoardMap.for_profile(machine)
    axes = axes_from_profile(machine, oids=(*m.steppers, 255))
    out = list(axes.config_messages())
    out.append(("config_digital_out", {"oid": m.bed_ready_out, "value": 0}))
    out.append(("config_digital_out", {"oid": m.permit_out, "value": 0}))
    out += [("config_digital_out", {"oid": o, "value": 0}) for o in m.enable_outs]
    if channels is None:
        gains = {h.name: (1.0, 0.0, 0.0) for h in machine.heaters}
        channels = {c.name: c for c in HeaterGroup.from_profile(machine, gains).channels}
    for name, pwm, adc in m.heaters:
        ch = channels.get(name)
        if ch is not None:
            out.append(("config_pwm", ch.pwm_config(pwm, MOTION_HZ)))
            if adc is not None:
                out.append(("config_analog_in", ch.analog_in_config(adc, MOTION_HZ)))
        else:
            out.append(("config_pwm", {"oid": pwm, "max_duration": round(HEATER_DEADMAN_S * MOTION_HZ),
                                       "shutdown_value": 0}))  # fmt: skip
    return out
