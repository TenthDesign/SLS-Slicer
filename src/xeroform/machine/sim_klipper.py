"""The Octopus running STOCK Klipper MCU firmware, as a simulated board. SIMULATED ONLY.

This is the other motion board ``sim.Simulator`` can put in the printer (``WorldConfig(motion_firmware="klipper")``).
``sim.SimMotionMCU`` is a reference model of firmware Tenth would write; this one models firmware Tenth doesn't
write: Klipper's own, unmodified. It is written from Klipper's documentation (Protocol.html, MCU_Commands.html,
Code_Overview.html) and from reading what the firmware's source files do (src/command.c, stepper.c, endstop.c,
trsync.c, gpiocmds.c, adccmds.c, buttons.c, through https://the-tk.com/cgit/kutter/, a mirror of Klipper). No
Klipper code is copied. It is a model of that reading: a real board can differ, and the first check is the bench.

What it does, as the firmware does:

- Link: blocks with Klipper's sequence rule (an in-order block is accepted, its "next expected" number moves on,
  its commands run, each reply is its own block carrying that number, then an empty ack; anything else is answered
  with an empty block carrying the expected number). Replies are never resent.
- Dictionary: ``klipper_data_dictionary()``, written by hand for this sim in the formats of a 0.14-era build. The
  host reads it with ``identify`` like any board's.
- Config phase (``allocate_oids``, ``config_*``, ``finalize_config``; "Already finalized", "Can't assign oid").
- Steppers: ``queue_step`` exactly (every step at its clock, on the simulator's ``SimStepper``), the need-reset
  rule (after a trsync stop, steps are dropped silently until ``reset_step_clock``), "Can't reset time when stepper
  active", "Timer too close" for a step already past. Positions count pin-level direction (the host undoes its
  inversion). A stepper's driver is enabled only while its enable pin is driven (active low on the Octopus).
- Homing: ``endstop_home`` checks the pin every ``rest_ticks`` and, once it matches, confirms ``sample_count`` reads
  ``sample_ticks`` apart before it fires the trsync; ``trsync`` stops its steppers, reports ``can_trigger`` every
  ``report_ticks`` (on after it fires too, then with ``can_trigger=0``, so a lost first report is not the end of
  it) and fires by itself when ``trsync_set_timeout`` runs out; ``trsync_trigger`` stops both timers and always
  answers with the reason stored at the first firing.
  ``endstop_query_state`` answers with a fresh pin read.
- Outputs: ``queue_digital_out`` with software PWM and ``max_duration``: "Missed scheduling of next digital out
  event" when an output away from its default gets nothing new in time, "Scheduled digital out event will exceed
  max_duration" for a change scheduled too late.
- ADC: ``query_analog_in`` sums ``sample_count`` readings every ``rest_ticks`` and shuts down "ADC out of range"
  after ``range_check_count`` bad sums in a row.
- Buttons: sampled every ``rest_ticks``, a level accepted when two samples in a row agree, up to 8 reports queued
  and sent with the board's ack count, resent every ``retransmit_count`` samples until acked; ``buttons_query``
  seeds the state from its last argument. Sampling is computed only around changes (exact, since nothing happens
  at a sample that sees what the board already holds).
- TMC2209 UART: register writes counted in IFCNT, no answer without motor power.
- Shutdown: every output to its default, every queue dropped, timers stopped; then only the commands Klipper marks
  as allowed in shutdown are answered, the rest get ``is_shutdown``.

What it leaves out: the real ADC's conversion timing (one reading stands for the oversampled sum), software PWM
edges (the heater sees the average duty), interrupt latency, USB timing, the bootloader, and anything electrical.
"""

from __future__ import annotations

import json
import zlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .boardmap import BoardMap, MotionShutdown
from .klipper_mcu import (
    IDENTIFY_FORMAT,
    IDENTIFY_RESPONSE_FORMAT,
    REASON_ENDSTOP_HIT,
    KlipperDictionary,
    PinSpec,
    shutdown_reason,
    tmc_crc8,
    uart_frame_bits,
    uart_unframe_bits,
)
from .commands import MOTION_HZ
from .protocol import Deframer, ProtocolError, frame

__all__ = [
    "KLIPPER_COMMANDS",
    "KLIPPER_RESPONSES",
    "KLIPPER_SHUTDOWN_STRINGS",
    "SimKlipperMCU",
    "SimTmc",
    "klipper_data_dictionary",
]

MASK32 = 0xFFFF_FFFF
HALF32 = 1 << 31

# Format strings of a 0.14-era Klipper build (interface facts; checked against klipper_mcu.REQUIREMENTS).
KLIPPER_COMMANDS = [
    "get_config",
    "allocate_oids count=%c",
    "finalize_config crc=%u",
    "get_clock",
    "get_uptime",
    "emergency_stop",
    "clear_shutdown",
    "reset",
    "config_stepper oid=%c step_pin=%c dir_pin=%c invert_step=%c step_pulse_ticks=%u",
    "queue_step oid=%c interval=%u count=%hu add=%hi",
    "set_next_step_dir oid=%c dir=%c",
    "reset_step_clock oid=%c clock=%u",
    "stepper_get_position oid=%c",
    "stepper_stop_on_trigger oid=%c trsync_oid=%c",
    "config_endstop oid=%c pin=%c pull_up=%c",
    "endstop_home oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u pin_value=%c trsync_oid=%c"
    " trigger_reason=%c",
    "endstop_query_state oid=%c",
    "config_trsync oid=%c",
    "trsync_start oid=%c report_clock=%u report_ticks=%u expire_reason=%c",
    "trsync_set_timeout oid=%c clock=%u",
    "trsync_trigger oid=%c reason=%c",
    "config_analog_in oid=%c pin=%u",
    "query_analog_in oid=%c clock=%u sample_ticks=%u sample_count=%c rest_ticks=%u bytes_per_report=%c"
    " min_value=%hu max_value=%hu range_check_count=%c",
    "config_digital_out oid=%c pin=%u value=%c default_value=%c max_duration=%u",
    "set_digital_out_pwm_cycle oid=%c cycle_ticks=%u",
    "queue_digital_out oid=%c clock=%u on_ticks=%u",
    "update_digital_out oid=%c value=%c",
    "set_digital_out pin=%u value=%c",
    "config_tmcuart oid=%c rx_pin=%u pull_up=%c tx_pin=%u bit_time=%u",
    "tmcuart_send oid=%c write=%*s read=%c",
    "config_buttons oid=%c button_count=%c",
    "buttons_add oid=%c pos=%c pin=%u pull_up=%c",
    "buttons_query oid=%c clock=%u rest_ticks=%u retransmit_count=%c invert=%c",
    "buttons_ack oid=%c count=%c",
]
KLIPPER_RESPONSES = [
    "config is_config=%c crc=%u is_shutdown=%c move_count=%hu",
    "clock clock=%u",
    "uptime high=%u clock=%u",
    "shutdown clock=%u static_string_id=%hu",
    "is_shutdown static_string_id=%hu",
    "stats count=%u sum=%u sumsq=%u",
    "starting",
    "stepper_position oid=%c pos=%i",
    "endstop_state oid=%c homing=%c next_clock=%u pin_value=%c",
    "trsync_state oid=%c can_trigger=%c trigger_reason=%c clock=%u",
    "analog_in_state oid=%c next_clock=%u values=%*s",
    "tmcuart_response oid=%c read=%*s",
    "buttons_state oid=%c ack_count=%c state=%*s",
]
KLIPPER_SHUTDOWN_STRINGS = [
    "Shutdown cleared when not shutdown",
    "Command request",
    "Timer too close",
    "Rescheduled timer in the past",
    "Stepper too far in past",
    "Invalid count parameter",
    "Can't reset time when stepper active",
    "Missed scheduling of next digital out event",
    "Scheduled digital out event will exceed max_duration",
    "Can not set soft pwm cycle ticks while updates pending",
    "ADC out of range",
    "Move queue overflow",
    "Can't assign oid",
    "Already finalized",
    "oids already allocated",
    "Invalid oid type",
    "Command parser error",
    "Max of 8 buttons",
    "Set button past maximum button count",
    "Invalid buttons retransmit count",
]
# Commands the firmware still runs in shutdown (Klipper's HF_IN_SHUTDOWN); every other one gets is_shutdown.
IN_SHUTDOWN = frozenset({"identify", "get_config", "get_clock", "get_uptime", "emergency_stop", "clear_shutdown",
                         "reset"})  # fmt: skip
KCONFIG = (
    "CONFIG_LOW_LEVEL_OPTIONS=y\nCONFIG_MACH_STM32=y\nCONFIG_MACH_STM32F446=y\nCONFIG_STM32_CLOCK_REF_12M=y\n"
    "CONFIG_STM32_FLASH_START_8000=y\nCONFIG_STM32_USB_PA11_PA12=y\n"
)


def klipper_data_dictionary(*, version: str = "v0.14.0-sim", adc_max: int = 4095, extra: dict | None = None) -> dict:
    """A Klipper-shaped data dictionary for the simulated Octopus: identify_response 0, identify 1, then the rest in
    list order; STM32F446 constants; the pin list A0..H15 (the F446's ports); the shutdown strings. Written by hand
    for this sim; not read from a real build."""
    commands = {IDENTIFY_FORMAT: 1}
    responses = {IDENTIFY_RESPONSE_FORMAT: 0}
    i = 2
    for fmt in KLIPPER_COMMANDS:
        commands[fmt] = i
        i += 1
    for fmt in KLIPPER_RESPONSES:
        responses[fmt] = i
        i += 1
    data = {
        "app": "Klipper",
        "license": "GNU GPLv3",
        "version": version,
        "build_versions": "sim",
        "commands": commands,
        "responses": responses,
        "output": {},
        "config": {
            "CLOCK_FREQ": MOTION_HZ,
            "MCU": "stm32f446xx",
            "ADC_MAX": adc_max,
            "PWM_MAX": 32768,
            "STATS_SUMSQ_BASE": 256,
            "STEPPER_STEP_BOTH_EDGE": 1,
            "RESERVE_PINS_USB": "PA11,PA12",
        },
        "kconfig": KCONFIG,
        "enumerations": {
            "pin": {f"P{port}0": [16 * i, 16] for i, port in enumerate("ABCDEFGH")},
            "static_string_id": {s: i + 2 for i, s in enumerate(KLIPPER_SHUTDOWN_STRINGS)},
        },
    }
    data.update(extra or {})
    return data


class SimTmc:
    """A TMC2209 on its single-wire UART: writes are counted in IFCNT (register 0x02); no motor power, no answer."""

    def __init__(self, powered: Callable[[], bool]):
        self.powered, self.regs, self.ifcnt = powered, {}, 0

    def transfer(self, write: bytes, read: int) -> bytes:
        if not self.powered():
            return b"\xff" * read  # line stays high: no start bits
        if read == 0:
            dg = uart_unframe_bits(write, 8)
            if dg[0] == 0x05 and dg[2] & 0x80 and tmc_crc8(dg[:7]) == dg[7]:
                self.regs[dg[2] & 0x7F] = int.from_bytes(dg[3:7], "big")
                self.ifcnt = (self.ifcnt + 1) & 0xFF
            return b""
        rq = uart_unframe_bits(write, 4)
        if tmc_crc8(rq[:3]) != rq[3]:
            return b"\xff" * read
        value = self.ifcnt if rq[2] == 0x02 else self.regs.get(rq[2], 0)
        body = bytes((0x05, 0xFF, rq[2])) + value.to_bytes(4, "big")
        return uart_frame_bits(body + bytes((tmc_crc8(body),)))


# ---------------------------------------------------------------------------------------------------------------------
# Firmware objects


@dataclass
class _KStepper:
    st: object  # sim.SimStepper
    need_reset: bool = False


@dataclass
class _KEndstop:
    pin: str
    raw: Callable[[], int]
    mover: object | None  # the SimStepper whose position flips this switch (None: not a switch the sim moves)
    homing: bool = False
    start: int = 0
    rest: int = 1
    sample_ticks: int = 1
    count: int = 1
    pin_value: int = 1
    trsync: int = -1
    reason: int = 0
    match_since: int | None = None
    nextwake: int = 0


@dataclass
class _KTrsync:
    can: bool = False
    report: int | None = None
    report_ticks: int = 0
    expire: int | None = None
    expire_reason: int = 0
    reason: int = 0
    steppers: list[int] = field(default_factory=list)


@dataclass
class _KAdc:
    pin: str
    name: str | None
    active: bool = False
    next: int = 0
    sample_count: int = 1
    rest: int = 1
    bytes_per_report: int = 2
    min_value: int = 0
    max_value: int = 0xFFFF
    range_check: int = 0
    invalid: int = 0
    buf: bytearray = field(default_factory=bytearray)


@dataclass
class _KOut:
    pin: str
    role: str  # "heater:<name>", "bed_ready", "permit", "enable:<stepper oid>", or "" (unwired)
    invert: bool  # how the wiring reads the pin (enables are active low)
    level: int = 0
    default: int = 0
    max_duration: int = 0
    cycle: int = 0
    duty: float = 0.0
    queue: deque = field(default_factory=deque)  # (64-bit clock, on_ticks)
    end_time: int | None = None


@dataclass
class _KButtons:
    count: int
    pins: list = field(default_factory=list)  # raw readers by pos (None = not added)
    active: bool = False
    next: int = 0
    rest: int = 1
    retransmit: int = 0
    pressed: int = 0
    last: int = 0
    cur: int = 0
    reports: list[int] = field(default_factory=list)
    ack_count: int = 0
    waiting: bool = False
    resend_at: int = 0


class _BoardLink:
    """The firmware never resends: nothing is ever in flight on its side."""

    in_flight = 0
    queued = 0

    def poll(self, t=None) -> None:
        return None


class SimKlipperMCU:
    """The Octopus with stock Klipper firmware on the simulated printer. See the module docstring.

    Wired by pin from ``board_map.wires`` (the same table the host's layout comes from: a harness built from the pin
    list). ``steppers`` are the simulator's ``SimStepper`` objects by MOTION stepper oid; ``inputs`` the world's
    logical readers (1 = closed / pressed / OK) by MOTION input oid; ``switch_stepper`` says which stepper moves each
    homing switch (for event timing only). The bed-ready line is the bed-ready pin in series with both park switches
    and the lower-door switch (``bed_ready_pin``): that is wiring, not firmware.
    """

    series_bed_ready = True

    def __init__(
        self,
        sim,
        board_map: BoardMap,
        clock,
        to_host,
        steppers: dict,
        inputs: dict[int, Callable[[], int]],
        adc_reader: Callable[[str], int],
        *,
        motor_power: Callable[[], bool] = lambda: True,
        move_count: int = 1024,
        data: dict | None = None,
        seq0: int = 0,
    ):
        self.sim, self.map, self.clock, self.to_host = sim, board_map, clock, to_host
        self.data = data or klipper_data_dictionary()
        self.blob = zlib.compress(json.dumps(self.data, separators=(",", ":"), sort_keys=True).encode(), 9)
        self.kd = KlipperDictionary(self.data)
        self.adc_max = int(self.data["config"]["ADC_MAX"])
        self.link = _BoardLink()
        self.deframer = Deframer()
        self.seq = seq0 & 15
        self.steppers = steppers
        self.inputs = inputs
        self.adc_reader = adc_reader
        self.motor_power = motor_power
        self.move_count = move_count
        self.now = clock.ticks(0.0)
        self.shutdown_text: str | None = None
        self.shutdown_clock: int | None = None
        self.is_config, self.crc, self.oid_count = False, 0, None
        self.objects: dict[int, tuple[str, object]] = {}
        self.messages = 0
        self.ignored = 0
        self.protocol_errors = 0
        self.dropped_steps = 0  # queue_step commands dropped by the need-reset rule
        self.log: list[tuple[int, str, dict]] = []  # every command run, with the board clock
        # wiring by pin name
        self._step_pin: dict[str, object] = {}
        self._uart_pin: dict[str, object] = {}
        self._raw: dict[str, Callable[[], int]] = {}
        self._mover: dict[str, object] = {}
        self._heater_pin: dict[str, str] = {}
        self._adc_pin: dict[str, str] = {}
        self._out_role: dict[str, tuple[str, bool]] = {}
        stepper_of_endstop = {e: s for s, e in board_map.stepper_endstops.items()}
        for w in board_map.wires:
            spec = PinSpec.parse(w.pin)
            if w.kind == "stepper":
                self._step_pin[spec.name] = steppers[w.oid]
                if w.uart_pin:
                    self._uart_pin[PinSpec.parse(w.uart_pin).name] = steppers[w.oid]
            elif w.kind in ("endstop", "input"):
                reader = inputs[w.oid]
                self._raw[spec.name] = lambda r=reader, inv=int(spec.invert): int(r()) ^ inv
                if w.kind == "endstop":
                    self._mover[spec.name] = steppers.get(stepper_of_endstop.get(w.oid))
            elif w.kind == "heater":
                self._heater_pin[spec.name] = w.name
            elif w.kind == "thermistor":
                self._adc_pin[spec.name] = w.name
            elif w.kind == "output":
                if w.oid in board_map.enable_outs:
                    i = board_map.enable_outs.index(w.oid)
                    self._out_role[spec.name] = (f"enable:{board_map.steppers[i]}", spec.invert)
                else:
                    self._out_role[spec.name] = (w.name, spec.invert)
        self._park = [steppers[s] for s in board_map.recoater_steppers if s in steppers]
        self._lower_door = inputs.get(board_map.input_oid("lower_door"), lambda: 1)

    # -- clocks -----------------------------------------------------------------------------------------------------

    def widen(self, c32: int) -> int:
        d = (int(c32) - self.now) & MASK32
        return self.now + (d - (1 << 32) if d & HALF32 else d)

    def time(self, clock: int) -> float:
        return self.clock.time(clock)

    # -- what the world reads ---------------------------------------------------------------------------------------

    def _outs(self):
        return [o for kind, o in self.objects.values() if kind == "out"]

    def _out(self, role: str) -> _KOut | None:
        return next((o for o in self._outs() if o.role == role), None)

    def permit_pin(self) -> bool:
        o = self._out("permit")
        return o is not None and bool(o.level ^ int(o.invert))

    def bed_ready_output(self) -> bool:
        """The Octopus's bed-ready pin itself."""
        o = self._out("bed_ready")
        return o is not None and bool(o.level ^ int(o.invert))

    def series_closed(self) -> bool:
        """Both park switches' second contacts and the lower-door switch, in series on the bed-ready line."""
        return all(st.pressed() for st in self._park) and bool(self._lower_door())

    def bed_ready_pin(self) -> bool:
        """The bed-ready line as the AND gate and the laser board see it: pin AND park switches AND lower door."""
        return self.bed_ready_output() and self.series_closed()

    def duty(self, name: str) -> float:
        if self.shutdown_text is not None:
            return 0.0
        o = self._out(f"heater:{name}")
        return 0.0 if o is None else o.duty

    @property
    def shutdown_reason(self) -> MotionShutdown | None:
        return None if self.shutdown_text is None else shutdown_reason(self.shutdown_text)

    # -- link -------------------------------------------------------------------------------------------------------

    def _write(self, payload: bytes) -> None:
        self.to_host.write(frame(self.seq, payload))

    def _send(self, name: str, **f) -> None:
        self._write(self.kd.encode(name, **f))

    def receive(self, data: bytes, t: float) -> None:
        bad = self.deframer.bad
        for seq4, payload in self.deframer.feed(data):
            if seq4 != self.seq:
                self._write(b"")  # out of order or a repeat: the expected number back (a nak)
                continue
            self.seq = (self.seq + 1) & 15  # moved on before the commands run (src/command.c)
            try:
                msgs = self.kd.decode(payload)
            except (ProtocolError, ValueError):
                self.protocol_errors += 1
                msgs = []
                self.shutdown("Command parser error")
            for name, f in msgs:
                self.messages += 1
                self.dispatch(name, f)
            self._write(b"")  # the ack, after the commands' own replies
        if self.deframer.bad > bad:
            self._write(b"")

    # -- commands ---------------------------------------------------------------------------------------------------

    def _obj(self, oid: int, kind: str):
        got = self.objects.get(int(oid))
        if got is None or got[0] != kind:
            self.shutdown("Invalid oid type")
            return None
        return got[1]

    def _new(self, oid: int, kind: str, obj) -> None:
        if self.is_config:
            return self.shutdown("Already finalized")
        if self.oid_count is None or not 0 <= oid < self.oid_count or oid in self.objects:
            return self.shutdown("Can't assign oid")
        self.objects[oid] = (kind, obj)

    def _past(self, clock64: int) -> bool:
        if clock64 < self.now:
            self.shutdown("Timer too close")
            return True
        return False

    def dispatch(self, name: str, f: dict) -> None:
        self.log.append((self.now, name, f))
        if self.shutdown_text is not None and name not in IN_SHUTDOWN:
            self.ignored += 1
            self._send("is_shutdown", static_string_id=self.shutdown_text)
            return
        now = self.now
        if name == "identify":
            o, n = int(f["offset"]), int(f["count"])
            self._send("identify_response", offset=o, data=self.blob[o : o + n])
        elif name == "get_config":
            self._send("config", is_config=int(self.is_config), crc=self.crc,
                       is_shutdown=int(self.shutdown_text is not None),
                       move_count=self.move_count if self.is_config else 0)  # fmt: skip
        elif name == "get_clock":
            self._send("clock", clock=now & MASK32)
        elif name == "get_uptime":
            self._send("uptime", high=now >> 32, clock=now & MASK32)
        elif name == "emergency_stop":
            self.shutdown("Command request")
        elif name in ("clear_shutdown", "reset"):
            pass  # not used by Tenth's host
        elif name == "allocate_oids":
            if self.oid_count is not None:
                return self.shutdown("oids already allocated")
            self.oid_count = int(f["count"])
        elif name == "finalize_config":
            self.is_config, self.crc = True, int(f["crc"])
        elif name == "config_stepper":
            st = self._step_pin.get(f["step_pin"])
            if st is not None:
                st.invert = False  # the host flips direction itself; the board only sets the pin
                st.changed()
            self._new(int(f["oid"]), "stepper", _KStepper(st))
        elif name == "config_endstop":
            pin = f["pin"]
            self._new(int(f["oid"]), "endstop", _KEndstop(pin, self._raw.get(pin, lambda: 0), self._mover.get(pin)))
        elif name == "config_trsync":
            self._new(int(f["oid"]), "trsync", _KTrsync())
        elif name == "config_analog_in":
            self._new(int(f["oid"]), "adc", _KAdc(f["pin"], self._adc_pin.get(f["pin"])))
        elif name == "config_digital_out":
            pin = f["pin"]
            role, inv = self._out_role.get(pin, ("", False))
            if pin in self._heater_pin:
                role = f"heater:{self._heater_pin[pin]}"
            o = _KOut(pin, role, inv, default=int(f["default_value"]), max_duration=int(f["max_duration"]))
            self._new(int(f["oid"]), "out", o)
            self._apply_level(o, int(f["value"]), 1.0 if f["value"] else 0.0)
        elif name == "set_digital_out_pwm_cycle":
            o = self._obj(f["oid"], "out")
            if o is not None:
                if o.queue:
                    return self.shutdown("Can not set soft pwm cycle ticks while updates pending")
                o.cycle = int(f["cycle_ticks"])
        elif name == "config_tmcuart":
            st = self._uart_pin.get(f["rx_pin"])
            self._new(int(f["oid"]), "tmc", SimTmc(self.motor_power if st is not None else (lambda: False)))
        elif name == "config_buttons":
            if int(f["button_count"]) > 8:
                return self.shutdown("Max of 8 buttons")
            n = int(f["button_count"])
            self._new(int(f["oid"]), "buttons", _KButtons(n, [None] * n))
        else:
            self._run(name, f)

    def _run(self, name: str, f: dict) -> None:  # noqa: C901 - one branch per firmware command, as the firmware has
        now = self.now
        if name == "set_next_step_dir":
            k = self._obj(f["oid"], "stepper")
            if k is not None and k.st is not None:
                k.st.next_dir = 1 if int(f["dir"]) else -1
        elif name == "reset_step_clock":
            k = self._obj(f["oid"], "stepper")
            if k is None or k.st is None:
                return
            if k.st.busy:
                return self.shutdown("Can't reset time when stepper active")
            k.st.base = self.widen(f["clock"])
            k.need_reset = False
        elif name == "queue_step":
            k = self._obj(f["oid"], "stepper")
            if k is None or k.st is None:
                return
            if int(f["count"]) == 0:
                return self.shutdown("Invalid count parameter")
            if k.need_reset and not k.st.busy:
                self.dropped_steps += 1
                return  # dropped silently until reset_step_clock (src/stepper.c)
            if self._slots() >= self.move_count:
                return self.shutdown("Move queue overflow")
            busy = k.st.busy
            why = k.st.queue(int(f["interval"]), int(f["count"]), int(f["add"]), now)
            if why is not None:
                past = getattr(why, "name", "") == "STEP_IN_PAST" and not busy
                return self.shutdown("Timer too close" if past or k.st.base is None else "Stepper too far in past")
        elif name == "stepper_get_position":
            k = self._obj(f["oid"], "stepper")
            if k is not None:
                pos = 0 if k.st is None else k.st.count
                self._send("stepper_position", oid=int(f["oid"]), pos=max(-(2**31), min(2**31 - 1, pos)))
        elif name == "stepper_stop_on_trigger":
            ts = self._obj(f["trsync_oid"], "trsync")
            if ts is not None:
                ts.steppers.append(int(f["oid"]))
        elif name == "endstop_home":
            e = self._obj(f["oid"], "endstop")
            if e is None:
                return
            if int(f["sample_count"]) == 0:
                e.homing = False
                return
            start = self.widen(f["clock"])
            if self._past(start):
                return
            e.homing, e.start, e.rest = True, start, max(1, int(f["rest_ticks"]))
            e.sample_ticks, e.count = max(1, int(f["sample_ticks"])), int(f["sample_count"])
            e.pin_value, e.trsync, e.reason = int(f["pin_value"]), int(f["trsync_oid"]), int(f["trigger_reason"])
            e.match_since = now if e.raw() == e.pin_value else None
        elif name == "endstop_query_state":
            e = self._obj(f["oid"], "endstop")
            if e is not None:
                self._send("endstop_state", oid=int(f["oid"]), homing=int(e.homing), next_clock=e.nextwake & MASK32,
                           pin_value=int(e.raw()))  # fmt: skip
        elif name == "trsync_start":
            ts = self._obj(f["oid"], "trsync")
            if ts is None:
                return
            report = self.widen(f["report_clock"])
            ts.can, ts.reason, ts.steppers, ts.expire = True, 0, [], None
            ts.report_ticks, ts.expire_reason = int(f["report_ticks"]), int(f["expire_reason"])
            ts.report = report if ts.report_ticks else None
            if ts.report is not None:
                self._past(report)
        elif name == "trsync_set_timeout":
            ts = self._obj(f["oid"], "trsync")
            if ts is not None and ts.can:
                ts.expire = self.widen(f["clock"])
                self._past(ts.expire)
        elif name == "trsync_trigger":
            ts = self._obj(f["oid"], "trsync")
            if ts is not None:  # fires (if it still can), stops both timers, answers with the stored reason
                self._trigger(int(f["oid"]), int(f["reason"]), now, report=False)
                ts.report = ts.expire = None
                self._send("trsync_state", oid=int(f["oid"]), can_trigger=int(ts.can), trigger_reason=ts.reason,
                           clock=0)  # fmt: skip
        elif name == "query_analog_in":
            a = self._obj(f["oid"], "adc")
            if a is None:
                return
            a.next = self.widen(f["clock"])
            a.sample_count, a.rest = int(f["sample_count"]), max(1, int(f["rest_ticks"]))
            a.bytes_per_report = int(f.get("bytes_per_report", 2)) or 2
            a.min_value, a.max_value, a.range_check = (
                int(f["min_value"]),
                int(f["max_value"]),
                int(f["range_check_count"]),
            )
            a.invalid, a.buf, a.active = 0, bytearray(), True
            self._past(a.next)
        elif name == "queue_digital_out":
            o = self._obj(f["oid"], "out")
            if o is None:
                return
            if self._slots() >= self.move_count:
                return self.shutdown("Move queue overflow")
            t = self.widen(f["clock"])
            first = not o.queue
            o.queue.append((t, int(f["on_ticks"])))
            if first:
                if o.end_time is not None and o.end_time < t:
                    return self.shutdown("Scheduled digital out event will exceed max_duration")
                self._past(t)
        elif name == "update_digital_out":
            o = self._obj(f["oid"], "out")
            if o is not None:
                if o.queue:
                    return self.shutdown("update_digital_out not valid with active queue")
                self._apply_level(o, int(f["value"]), 1.0 if f["value"] else 0.0)
        elif name == "tmcuart_send":
            tmc = self._obj(f["oid"], "tmc")
            if tmc is not None:
                self._send("tmcuart_response", oid=int(f["oid"]), read=tmc.transfer(bytes(f["write"]), int(f["read"])))
        elif name == "buttons_add":
            b = self._obj(f["oid"], "buttons")
            if b is None:
                return
            if int(f["pos"]) >= b.count:
                return self.shutdown("Set button past maximum button count")
            b.pins[int(f["pos"])] = self._raw.get(f["pin"], lambda: 0)
            b.cur = self._bits(b)
        elif name == "buttons_query":
            b = self._obj(f["oid"], "buttons")
            if b is None:
                return
            if int(f["retransmit_count"]) >= 128:
                return self.shutdown("Invalid buttons retransmit count")
            b.next, b.rest, b.retransmit = self.widen(f["clock"]), int(f["rest_ticks"]), int(f["retransmit_count"])
            b.pressed = b.last = int(f["invert"])  # the seed: the board starts out believing this
            b.ack_count, b.reports, b.waiting = 0, [], False
            b.active = b.rest > 0
            b.cur = self._bits(b)
            if b.active:
                self._past(b.next)
        elif name == "buttons_ack":
            b = self._obj(f["oid"], "buttons")
            if b is not None:
                n = int(f["count"])
                b.ack_count = (b.ack_count + n) & 0xFF
                b.reports = b.reports[n:] if n < len(b.reports) else []
                if not b.reports:
                    b.waiting = False
        # anything else (debug commands and the like) does nothing here

    def _slots(self) -> int:
        n = sum(len(k.st.moves) for kind, k in self.objects.values() if kind == "stepper" and k.st is not None)
        return n + sum(len(o.queue) for o in self._outs())

    # -- outputs ----------------------------------------------------------------------------------------------------

    def _apply_level(self, o: _KOut, level: int, duty: float) -> None:
        if o.role.startswith("heater:"):
            self.sim._rig_to(self.time(self.now))
        o.level, o.duty = int(bool(level)), duty
        if o.role.startswith("enable:"):
            st = self.steppers.get(int(o.role.split(":")[1]))
            if st is not None:
                st.enabled = bool(o.level ^ int(o.invert))
                st.changed()
        self.sim._world_changed = True

    def _load_out(self, o: _KOut, t: int) -> None:
        """Apply the next queued change at its clock (gpiocmds.c's load event)."""
        _, on = o.queue.popleft()
        if on <= 0:
            level, duty, toggling = 0, 0.0, False
        elif o.cycle <= 0 or on >= o.cycle:
            level, duty, toggling = 1, 1.0, False
        else:
            level, duty, toggling = 1, on / o.cycle, True
        self._apply_level(o, level, duty)
        o.end_time = None
        if o.max_duration and (toggling or level != o.default):
            o.end_time = t + o.max_duration
            if o.queue and o.end_time < o.queue[0][0]:
                self.shutdown("Scheduled digital out event will exceed max_duration")

    # -- trsync, homing ---------------------------------------------------------------------------------------------

    def _trigger(self, toid: int, reason: int, clock: int, *, report: bool = True) -> None:
        ts = self._obj(toid, "trsync")
        if ts is None or not ts.can:
            return
        ts.can, ts.reason, ts.expire = False, reason, None  # the report timer runs on: reports say can_trigger=0
        for soid in ts.steppers:
            k = self._obj(soid, "stepper")
            if k is not None and k.st is not None:
                k.st.stop()
                k.st.next_dir = -1  # stepper_stop drives the direction pin low
                k.need_reset = True
                if reason == REASON_ENDSTOP_HIT:
                    k.st.home_count, k.st.home_phys = k.st.count, k.st.phys
        for _kind, e in self.objects.values():
            if isinstance(e, _KEndstop) and e.trsync == toid:
                e.homing = False
        if report:
            self._send("trsync_state", oid=toid, can_trigger=0, trigger_reason=reason, clock=clock & MASK32)
        self.sim._world_changed = True

    def _homing_decision(self, e: _KEndstop) -> tuple[int, int] | None:
        """(clock it fires, the rest check that first saw the pin match) for a homing endstop, from what is queued."""
        since = e.match_since
        if since is None:
            if e.raw() == e.pin_value:
                since = self.now
            else:
                edge = e.mover.next_edge() if e.mover is not None else None
                if edge is None:
                    return None
                since = edge
        g = e.start if since <= e.start else e.start + -(-(since - e.start) // e.rest) * e.rest
        return max(g + (e.count - 1) * e.sample_ticks, self.now), g

    # -- buttons ----------------------------------------------------------------------------------------------------

    @staticmethod
    def _bits(b: _KButtons) -> int:
        out = 0
        for i, r in enumerate(b.pins):
            if r is not None and r():
                out |= 1 << i
        return out

    def _buttons_due(self, b: _KButtons) -> int | None:
        if not b.active:
            return None
        if b.cur != b.pressed or b.cur != b.last:
            self._catch_up(b, self.now)
            return min(b.next, b.resend_at) if b.waiting else b.next
        return b.resend_at if b.waiting else None

    @staticmethod
    def _catch_up(b: _KButtons, clock: int) -> None:
        """Samples were skipped while nothing could change (the pins read what the board holds): move the grid on."""
        if b.next < clock:
            b.next += -(-(clock - b.next) // b.rest) * b.rest

    def _sample_buttons(self, b: _KButtons, g: int) -> None:
        status = b.cur
        diff = status ^ b.pressed
        if diff:
            changed = diff & ~(status ^ b.last) & 0xFF
            if changed:
                b.pressed ^= changed
                if len(b.reports) < 8:
                    b.reports.append(b.pressed)
                self._send_buttons(b, g)
        b.last = status

    def _send_buttons(self, b: _KButtons, g: int) -> None:
        oid = next(k for k, (kind, o) in self.objects.items() if o is b)
        self._send("buttons_state", oid=oid, ack_count=b.ack_count & 0xFF, state=bytes(b.reports))
        b.waiting = bool(b.reports)
        b.resend_at = g + max(1, b.retransmit) * b.rest

    # -- shutdown ---------------------------------------------------------------------------------------------------

    def shutdown(self, text: str) -> None:
        if self.shutdown_text is not None:
            return
        self.shutdown_text = text
        self.shutdown_clock = self.now
        self.sim._rig_to(self.time(self.now))
        for kind, o in self.objects.values():
            if kind == "out":
                o.queue.clear()
                o.end_time = None
                self._apply_level(o, o.default, float(o.default))
            elif kind == "stepper" and o.st is not None:
                o.st.stop()
                o.need_reset = True
            elif kind == "endstop":
                o.homing = False
            elif kind == "trsync":
                o.can, o.report, o.expire = False, None, None
            elif kind in ("adc", "buttons"):
                o.active = False
        self._send("shutdown", clock=self.now & MASK32, static_string_id=text)
        self.sim._world_changed = True

    # -- time -------------------------------------------------------------------------------------------------------

    def next_event_clock(self) -> int | None:
        cands = []
        for kind, o in self.objects.values():
            if kind == "stepper" and o.st is not None and o.st.moves:
                e = o.st.next_edge()
                if e is not None:
                    cands.append(e)
                cands.append(o.st.drain_clock())
            if self.shutdown_text is not None:
                continue
            if kind == "endstop" and o.homing:
                d = self._homing_decision(o)
                if d is not None:
                    cands.append(d[0])
            elif kind == "trsync":
                cands += [c for c in (o.report, o.expire if o.can else None) if c is not None]
            elif kind == "adc" and o.active:
                cands.append(o.next)
            elif kind == "out":
                if o.queue:
                    cands.append(o.queue[0][0])
                elif o.end_time is not None:
                    cands.append(o.end_time)
            elif kind == "buttons":
                d = self._buttons_due(o)
                if d is not None:
                    cands.append(d)
        return min(cands) if cands else None

    def advance(self, to_clock: int) -> None:
        """Run the board to ``to_clock``, handling every internal event in order."""
        for _ in range(100_000):
            c = self.next_event_clock()
            if c is None or c > to_clock:
                break
            self._process(max(c, self.now))
        else:  # pragma: no cover - a bug in event bookkeeping
            raise RuntimeError(f"Klipper board stuck at clock {self.now}")
        self._run_steppers(to_clock)
        if to_clock > self.now:
            self.now = to_clock

    def _run_steppers(self, clock: int) -> None:
        for st in self.steppers.values():
            if st.moves:
                st.run_to(clock)
            elif clock > st.upto:
                st.upto = clock

    def _process(self, c: int) -> None:  # noqa: C901 - the firmware's timers, in one place
        self._run_steppers(c)
        self.now = c
        self._sample_inputs()
        if self.shutdown_text is None:
            for kind, e in list(self.objects.values()):
                if kind == "endstop" and e.homing:
                    d = self._homing_decision(e)
                    if d is not None and d[0] <= c:
                        if e.raw() == e.pin_value:
                            e.nextwake = d[1] + e.rest
                            self._trigger(e.trsync, e.reason, c)
                        else:
                            e.match_since = None
        for oid, (kind, o) in list(self.objects.items()):
            if self.shutdown_text is not None:
                break
            if kind == "trsync":  # the expire timer (while it can fire) and the report timer, in clock order
                while True:
                    exp = o.expire if o.can else None
                    due = [x for x in (exp, o.report) if x is not None and x <= c]
                    if not due:
                        break
                    if exp is not None and exp == min(due):
                        self._trigger(oid, o.expire_reason, exp)
                    else:
                        self._send("trsync_state", oid=oid, can_trigger=int(o.can), trigger_reason=o.reason,
                                   clock=o.report & MASK32)  # fmt: skip
                        o.report += max(1, o.report_ticks)
            elif kind == "out":
                while o.queue and o.queue[0][0] <= c and self.shutdown_text is None:
                    self._load_out(o, o.queue[0][0])
                if not o.queue and o.end_time is not None and o.end_time <= c:
                    self.shutdown("Missed scheduling of next digital out event")
            elif kind == "adc" and o.active and o.next <= c:
                t = o.next
                self.sim._rig_to(self.time(t))
                if o.name is not None:
                    raw12 = int(round(int(self.adc_reader(o.name)) * self.adc_max / 65535))
                    self.sim._on_adc(o.name, self.time(t))
                else:
                    raw12 = 0
                total = raw12 * o.sample_count
                o.next = t + o.rest
                if o.range_check and not o.min_value <= total <= o.max_value:
                    o.invalid += 1
                    if o.invalid >= o.range_check:
                        self.shutdown("ADC out of range")
                        break
                else:
                    o.invalid = 0
                o.buf += min(total, 0xFFFF).to_bytes(2, "little")
                if len(o.buf) >= o.bytes_per_report:
                    self._send("analog_in_state", oid=oid, next_clock=o.next & MASK32, values=bytes(o.buf))
                    o.buf = bytearray()
                if o.next <= c:
                    o.next = c + o.rest
            elif kind == "buttons" and o.active:
                if o.cur != o.pressed or o.cur != o.last:
                    self._catch_up(o, c)  # only lags if it was idle until this event
                    if o.next == c:
                        self._sample_buttons(o, c)
                        o.next += o.rest
                if o.waiting and o.resend_at <= c:
                    self._send_buttons(o, o.resend_at)
        self._sample_inputs()

    def _sample_inputs(self) -> None:
        """Re-read every input (the world changed, or an output or a motor did)."""
        for kind, o in self.objects.values():
            if kind == "buttons":
                o.cur = self._bits(o)
            elif kind == "endstop" and o.homing:
                if o.raw() != o.pin_value:
                    o.match_since = None
                elif o.match_since is None:
                    o.match_since = self.now
