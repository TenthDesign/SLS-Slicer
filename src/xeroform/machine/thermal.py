"""Heat for the Tenth powder bed: sensors, PID, heater safety checks, warm-up and cool-down plans, and a sim plant.

What runs where (planned):
- The motion MCU (Octopus) only switches heater outputs at the duty the host last sent and samples the
  thermistors. On its own it shuts every heater off if a reading leaves the ADC window set at start-up
  (`Thermistor.adc_window`) or if the host stops sending duties (`max_duration`). `McuHeaterGuard` is the
  Python reference model of that firmware behaviour.
- The host (Raspberry Pi) runs everything else here: a PID per heater, `VerifyHeater` on each one, the
  `RampPlan` targets, and `HeaterGroup`, which says when the bed is "in window" so the service may scan.

Why the bed is hot: a semi-crystalline powder such as PA12 is held between its crystallisation and melting
temperatures (typically 5-25 C below the melt), so the laser only adds the last few degrees and a fresh layer
doesn't shrink and curl while it is printed. At the end it is cooled slowly so the part crystallises evenly
and doesn't warp (https://pmc.ncbi.nlm.nih.gov/articles/PMC11644084/).

Behaviour is re-implemented from Klipper's documentation (Klipper is GPLv3; no code is copied):
- heater control, PID formula, max_power, smooth_time, min_temp/max_temp:
  https://www.klipper3d.org/Config_Reference.html
- verify_heater (max_error, check_gain_time, hysteresis, heating_gain): the config reference text, e.g.
  https://gitea.escpe.net/escapegamesystem/klipper/src/commit/830cfc5414cc2ab9a634417ca6fecb3ee83feb93/config/example-extras.cfg
- ADC min/max range check and PWM max_duration: https://www.klipper3d.org/MCU_Commands.html
- PID_CALIBRATE: https://www.klipper3d.org/Config_checks.html (relay test; the gain rule here is the
  textbook Astrom-Hagglund relay method with Ziegler-Nichols "classic PID" gains,
  https://warwick.ac.uk/fac/cross_fac/education-academy/students/reinvention/archive/volume5issue2/hornsey/)

SIMULATED ONLY. Nothing here has run on the printer. Every plant number (heat capacity, loss, lag) is a
guess; real thermal mass, the powder surface emissivity the IR sensor sees, and lamp lag must be measured.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import numpy as np

from .commands import MOTION_HZ

HEATER_GROUPS = ("piston", "walls", "lamps")  # same as job.profile.HEATER_GROUPS (a test checks); numpy-only module
KELVIN = 273.15
PID_SCALE = 255.0  # Klipper's pid_Kp/Ki/Kd are per 255 of full output: heater_pwm = (Kp*e + Ki*int - Kd*d) / 255
REPORT_S = 0.3  # one (oversampled) thermistor reading reaches the host this often; also the control period
RANGE_CHECK_COUNT = 4  # readings in a row outside the ADC window before the MCU shuts down
MAX_HEAT_S = 3.0  # the MCU drops a heater to 0 if the host sends no new duty for this long
MAX_TARGET_GAP = 5.0  # a target must stay this far under max_temp (same rule as MachineProfile.validate)

# HeaterFault kinds
NOT_HEATING = "not_heating"
OUT_OF_RANGE = "out_of_range"
HEATING_WHILE_OFF = "heating_while_off"
OVER_TEMP = "over_temp"
UNDER_TEMP = "under_temp"
STALE = "stale_reading"
BAD_READING = "bad_reading"
WIRING = "wiring"
MCU_ADC = "mcu_adc_range"
MCU_PWM = "mcu_pwm_timeout"
SHUTDOWN = "shutdown"


class ThermalError(ValueError):
    """A heat setting can't be used. The message says why."""


class HeaterFault(RuntimeError):
    """A heater or its sensor misbehaved. Every heater must go off. `kind` is one of the constants above."""

    def __init__(self, heater: str, kind: str, message: str):
        super().__init__(f"{heater}: {message}")
        self.heater, self.kind = heater, kind


def _scalar_or_array(x, like):
    return float(x) if np.ndim(like) == 0 else x


# ---------------------------------------------------------------- thermistor


@dataclass(frozen=True)
class Thermistor:
    """NTC thermistor on a pull-up divider, Beta model, read as an ADC value 0..adc_max.

    The thermistor (plus `inline` ohms in series, Klipper's inline_resistor) goes from the ADC pin to ground;
    `pullup` goes from the pin to the ADC reference. So a hot thermistor reads low and a cold one high, an
    unplugged one reads adc_max and a shorted one 0. `r25` is the resistance at `t25` (25 C by default).
    Defaults are Klipper's "Generic 3950" with the Octopus 4.7 k pull-up. adc_max 65535 assumes the MCU scales
    its oversampled 12-bit sum to 16 bits before sending `analog_in_state` (to be agreed with the firmware).
    """

    beta: float = 3950.0
    r25: float = 100_000.0
    pullup: float = 4700.0
    adc_max: int = 65535
    t25: float = 25.0
    inline: float = 0.0

    def __post_init__(self):
        for name in ("beta", "r25", "pullup"):
            v = getattr(self, name)
            if not (math.isfinite(v) and v > 0):
                raise ThermalError(f"Thermistor {name} must be above 0.")
        if not (isinstance(self.adc_max, int) and self.adc_max >= 255):
            raise ThermalError("Thermistor adc_max must be a whole number of at least 255.")
        if not (math.isfinite(self.inline) and self.inline >= 0):
            raise ThermalError("Thermistor inline resistance can't be below 0.")
        if not self.t25 > -KELVIN:
            raise ThermalError("Thermistor t25 must be above absolute zero.")

    @classmethod
    def from_points(cls, t1: float, r1: float, t2: float, r2: float, **kw) -> Thermistor:
        """Beta from two datasheet points (temperature C, resistance ohms)."""
        k1, k2 = t1 + KELVIN, t2 + KELVIN
        if k1 <= 0 or k2 <= 0 or t1 == t2 or r1 <= 0 or r2 <= 0:
            raise ThermalError("Two different temperatures above absolute zero and resistances above 0 are needed.")
        return cls(beta=math.log(r1 / r2) / (1 / k1 - 1 / k2), r25=r1, t25=t1, **kw)

    def resistance(self, temp_c):
        t = np.asarray(temp_c, dtype=float)
        r = self.r25 * np.exp(self.beta * (1.0 / (t + KELVIN) - 1.0 / (self.t25 + KELVIN)))
        return _scalar_or_array(r, temp_c)

    def temp_from_resistance(self, ohms):
        r = np.asarray(ohms, dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = 1.0 / (self.t25 + KELVIN) + np.log(np.where(r > 0, r, np.nan) / self.r25) / self.beta
            t = np.where((r <= 0) | (inv <= 0), np.inf, 1.0 / inv - KELVIN)  # past the model's end: "too hot"
        return _scalar_or_array(t, ohms)

    def adc_exact(self, temp_c):
        """The ADC value before rounding (float)."""
        r = np.asarray(self.resistance(temp_c), dtype=float) + self.inline
        return _scalar_or_array(r / (r + self.pullup) * self.adc_max, temp_c)

    def adc_from_temp(self, temp_c):
        """What the MCU would report at this temperature (int, or an int array)."""
        raw = np.clip(np.rint(np.asarray(self.adc_exact(temp_c))), 0, self.adc_max).astype(np.int64)
        return int(raw) if np.ndim(temp_c) == 0 else raw

    def temp_from_adc(self, raw):
        """Temperature in C. 0 (shorted) reads +inf, adc_max (unplugged) reads -273.15, so both trip the limits."""
        a = np.asarray(raw, dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            frac = np.clip(a / self.adc_max, 0.0, 1.0)
            ohms = self.pullup * frac / (1.0 - frac) - self.inline
            t = np.asarray(self.temp_from_resistance(np.where(frac >= 1.0, np.inf, ohms)), dtype=float)
            t = np.where(frac >= 1.0, -KELVIN, np.where(frac <= 0.0, np.inf, t))
        return _scalar_or_array(t, raw)

    def adc_window(self, min_temp: float, max_temp: float) -> tuple[int, int]:
        """(min_value, max_value) for `config_analog_in`: the MCU shuts down outside it.

        Chosen so that every reading at or above max_temp, and at or below min_temp, falls outside, while every
        reading strictly between them (more than one ADC step away) is inside. A hotter thermistor reads lower,
        so min_value comes from max_temp.
        """
        if not min_temp < max_temp:
            raise ThermalError("min_temp must be below max_temp.")
        lo = int(round(self.adc_exact(max_temp))) + 1
        hi = int(round(self.adc_exact(min_temp))) - 1
        if not 0 < lo <= hi < self.adc_max:
            raise ThermalError(
                f"This thermistor can't tell {min_temp:g} C from {max_temp:g} C on a {self.adc_max} step ADC."
            )
        return lo, hi


# ---------------------------------------------------------------- IR surface sensor


@dataclass(frozen=True)
class IRSensor:
    """Non-contact sensor that looks at the powder surface (planned: an MLX90614-class thermopile).

    Broadband grey-body model: the sensor sees eps*T^4 + (1 - eps)*Tr^4 (kelvin), where Tr is what the
    surface reflects (the hood and lamps, taken as one temperature), and reports the temperature that would
    give that signal at its own `setting` emissivity. `emissivity` is what the powder really has; it is only
    known after comparing a reading with a contact thermometer in the powder (`calibrated`). Real sensors
    integrate a 5-14 um band and lamps reflect strongly, so the 4th-power law is only a first approximation.
    """

    emissivity: float = 0.9  # the powder's, a placeholder until measured
    setting: float = 1.0  # what the sensor itself assumes (MLX90614 ships at 1.0)

    def __post_init__(self):
        for name in ("emissivity", "setting"):
            v = getattr(self, name)
            if not (math.isfinite(v) and 0.05 <= v <= 1.0):
                raise ThermalError(f"IR {name} must be from 0.05 to 1.")

    def reading(self, surface_c, reflected_c=25.0):
        """What the sensor reports for a surface at `surface_c`."""
        t4, r4 = (
            (np.asarray(surface_c, dtype=float) + KELVIN) ** 4,
            (np.asarray(reflected_c, dtype=float) + KELVIN) ** 4,
        )
        out = ((self.emissivity * t4 + (self.setting - self.emissivity) * r4) / self.setting) ** 0.25 - KELVIN
        return _scalar_or_array(out, surface_c)

    def surface(self, reading_c, reflected_c=25.0):
        """The surface temperature behind a reading (the value the lamp PID follows)."""
        m4, r4 = (
            (np.asarray(reading_c, dtype=float) + KELVIN) ** 4,
            (np.asarray(reflected_c, dtype=float) + KELVIN) ** 4,
        )
        inner = (self.setting * m4 - (self.setting - self.emissivity) * r4) / self.emissivity
        out = np.where(inner > 0, np.abs(inner) ** 0.25 - KELVIN, -KELVIN)
        return _scalar_or_array(out, reading_c)

    def calibrated(self, surface_c: float, reading_c: float, reflected_c: float = 25.0) -> IRSensor:
        """A copy with the powder emissivity solved from one reference: thermometer says surface_c, IR says reading_c."""
        t4, m4, r4 = ((x + KELVIN) ** 4 for x in (surface_c, reading_c, reflected_c))
        if abs(t4 - r4) < 1e-6 * r4:
            raise ThermalError("Calibrate the IR sensor with the surface well above or below its surroundings.")
        eps = self.setting * (m4 - r4) / (t4 - r4)
        if not 0.05 <= eps <= 1.0:
            raise ThermalError(f"That reading gives an emissivity of {eps:.3g}: check the reference thermometer.")
        return IRSensor(emissivity=eps, setting=self.setting)


# ---------------------------------------------------------------- PID


class PID:
    """Klipper-style PID for one heater.

    Gains are in Klipper's units (pid_Kp, pid_Ki, pid_Kd: output per 255, C, seconds), so numbers from a
    PID_CALIBRATE run, or from `RelayTuner`, paste straight in. Like Klipper's documented controller:
    the derivative is taken on the measurement (a target change gives no kick) and smoothed over
    `smooth_time`; the integral never goes below 0 or above what would give max_power on its own, and only
    grows while the output isn't pinned at a limit (conditional integration), so a long warm-up doesn't wind
    it up. A target of 0 or less means off: output 0 and the integral is cleared.

    Klipper's rules still let the integral fill up while a big step is approached below full power, which is
    what makes a cold bed overshoot. Tenth always warms through a RampPlan, so that doesn't arise there;
    `integral_band` (not in Klipper; like Marlin's PID_FUNCTIONAL_RANGE) also stops the integral growing while
    the error is more than that many C, for a heater that may be given a big step directly.
    """

    def __init__(
        self,
        kp: float,
        ki: float,
        kd: float,
        max_power: float = 1.0,
        smooth_time: float = 1.0,
        integral_band: float | None = None,
    ):
        for name, v in (("kp", kp), ("ki", ki), ("kd", kd)):
            if not (math.isfinite(v) and v >= 0):
                raise ThermalError(f"PID {name} must be 0 or more.")
        if not (math.isfinite(max_power) and 0 < max_power <= 1):
            raise ThermalError("max_power must be above 0 and at most 1.")
        if not (math.isfinite(smooth_time) and smooth_time > 0):
            raise ThermalError("smooth_time must be above 0.")
        if integral_band is not None and not (math.isfinite(integral_band) and integral_band > 0):
            raise ThermalError("integral_band must be above 0, or None.")
        self.kp, self.ki, self.kd = kp, ki, kd
        self.max_power, self.smooth_time, self.integral_band = max_power, smooth_time, integral_band
        self.reset()

    def reset(self) -> None:
        self.integral = 0.0  # C*s
        self.rate = 0.0  # smoothed C/s
        self.output = 0.0
        self._last: tuple[float, float] | None = None

    @property
    def integral_max(self) -> float:
        return self.max_power * PID_SCALE / self.ki if self.ki > 0 else 0.0

    def update(self, t: float, temp: float, target: float) -> float:
        """Duty 0..max_power for the next period."""
        if not math.isfinite(temp):
            self.output = 0.0  # a broken reading never drives the heater; the safety checks fault it
            return 0.0
        dt = 0.0
        if self._last is not None:
            dt = max(0.0, t - self._last[0])
            if dt > 0:
                alpha = min(1.0, dt / self.smooth_time)
                self.rate += ((temp - self._last[1]) / dt - self.rate) * alpha
        self._last = (t, temp)
        if target <= 0:
            self.integral = 0.0
            self.output = 0.0
            return 0.0
        err = target - temp
        grow = self.integral_band is None or abs(err) <= self.integral_band
        integral = min(max(self.integral + (err * dt if grow else 0.0), 0.0), self.integral_max)
        co = (self.kp * err + self.ki * integral - self.kd * self.rate) / PID_SCALE
        out = min(max(co, 0.0), self.max_power)
        if out == co:
            self.integral = integral
        self.output = out
        return out


# ---------------------------------------------------------------- sim plant and sensor


class HeaterModel:
    """Simulated heater plus what it heats: C dT/dt = P(t - lag) - loss (T - ambient).

    One lumped mass (`heat_capacity` J/K) with a linear loss (`loss` W/K), driven by `max_watts * duty`
    that only arrives `lag_s` later (heat crossing the pad and plate, or a lamp filament warming). Faults for
    tests: `open_circuit` (element broken: no heat), `stuck_on` (switch failed closed: full heat whatever the
    duty), `extra_watts` (heat from somewhere else, e.g. lamps warming a wall). Real heaters have several
    masses, radiate more as they get hotter and lose heat to the powder: this is only good enough to exercise
    the control and safety code.
    """

    def __init__(
        self,
        heat_capacity: float,
        loss: float,
        max_watts: float,
        ambient: float = 25.0,
        lag_s: float = 0.0,
        temp: float | None = None,
    ):
        for name, v in (("heat_capacity", heat_capacity), ("loss", loss), ("max_watts", max_watts)):
            if not (math.isfinite(v) and v > 0):
                raise ThermalError(f"{name} must be above 0.")
        if not (math.isfinite(lag_s) and lag_s >= 0):
            raise ThermalError("lag_s can't be below 0.")
        self.heat_capacity, self.loss, self.max_watts = heat_capacity, loss, max_watts
        self.ambient, self.lag_s = ambient, lag_s
        self.temp = ambient if temp is None else float(temp)
        self.time = 0.0
        self.open_circuit = False
        self.stuck_on = False
        self.extra_watts = 0.0
        self._queue: deque[tuple[float, float]] = deque()
        self._arriving = 0.0

    @property
    def tau(self) -> float:
        return self.heat_capacity / self.loss

    def steady_temp(self, duty: float) -> float:
        return self.ambient + self.max_watts * duty / self.loss

    def watts(self, duty: float) -> float:
        if self.open_circuit:
            return 0.0
        return self.max_watts * (1.0 if self.stuck_on else min(max(float(duty), 0.0), 1.0))

    def step(self, dt: float, duty: float) -> float:
        self._queue.append((self.time + self.lag_s, self.watts(duty)))
        while self._queue and self._queue[0][0] <= self.time + 1e-9:
            self._arriving = self._queue.popleft()[1]
        settle = self.ambient + (self._arriving + self.extra_watts) / self.loss
        self.temp = settle + (self.temp - settle) * math.exp(-dt / self.tau)
        self.time += dt
        return self.temp


class SensorModel:
    """Simulated sensor on a plant: its own lag (`tau_s`), noise, ADC rounding and faults.

    Faults: `attached = False` (fell off the heater: it drifts to `ambient` over `detached_tau_s`),
    `wire_open` (reads adc_max), `shorted` (reads 0). With `ir` set it is the powder-surface IR sensor and
    `read_c` gives what that sensor would report (apparent temperature) instead of a thermistor value.
    """

    def __init__(
        self,
        thermistor: Thermistor | None = None,
        tau_s: float = 2.0,
        noise_c: float = 0.0,
        seed: int | None = 0,
        ambient: float = 25.0,
        detached_tau_s: float = 30.0,
        ir: IRSensor | None = None,
        reflected_c: float = 25.0,
    ):
        self.thermistor = thermistor or Thermistor()
        self.tau_s, self.noise_c, self.ambient, self.detached_tau_s = tau_s, noise_c, ambient, detached_tau_s
        self.ir, self.reflected_c = ir, reflected_c
        self.rng = np.random.default_rng(seed)
        self.temp = ambient
        self.attached, self.wire_open, self.shorted = True, False, False

    def step(self, dt: float, plant_temp: float) -> float:
        goal, tau = (plant_temp, self.tau_s) if self.attached else (self.ambient, self.detached_tau_s)
        self.temp = goal + (self.temp - goal) * (math.exp(-dt / tau) if tau > 0 else 0.0)
        return self.temp

    def _noisy(self) -> float:
        return self.temp + (self.rng.normal(0.0, self.noise_c) if self.noise_c > 0 else 0.0)

    def read_raw(self) -> int:
        if self.wire_open:
            return self.thermistor.adc_max
        if self.shorted:
            return 0
        return self.thermistor.adc_from_temp(self._noisy())

    def read_c(self) -> float:
        if self.ir is not None:
            return float(self.ir.reading(self._noisy(), self.reflected_c))
        return float(self.thermistor.temp_from_adc(self.read_raw()))


class ThermalRig:
    """Several simulated heaters and sensors. `wiring[channel] = plant` says which plant a channel's sensor
    really touches (identity by default), so swapped sensor wires can be tested."""

    def __init__(
        self,
        plants: Mapping[str, HeaterModel],
        sensors: Mapping[str, SensorModel],
        wiring: Mapping[str, str] | None = None,
    ):
        if set(plants) != set(sensors):
            raise ThermalError("Every simulated heater needs a sensor.")
        self.plants, self.sensors = dict(plants), dict(sensors)
        self.wiring = {name: name for name in plants} | dict(wiring or {})
        self.time = 0.0

    def step(self, dt: float, duties: Mapping[str, float]) -> dict[str, float]:
        """Advance dt seconds at these duties; return each channel's reading in C."""
        for name, plant in self.plants.items():
            plant.step(dt, duties.get(name, 0.0))
        for name, sensor in self.sensors.items():
            sensor.step(dt, self.plants[self.wiring[name]].temp)
        self.time += dt
        return {name: sensor.read_c() for name, sensor in self.sensors.items()}

    def true_temps(self) -> dict[str, float]:
        return {name: p.temp for name, p in self.plants.items()}


# Rough guesses for Tenth, to exercise the code. Measure before trusting any of them.
GUESSED_PLANTS = {
    # ~0.4 kg aluminium piston + silicone pad + some powder, 200 W pad, heat crosses ~10 mm of metal
    "piston": dict(heat_capacity=350.0, loss=0.4, max_watts=200.0, lag_s=15.0),
    # aluminium bin wall with a 100 W pad
    "walls": dict(heat_capacity=250.0, loss=0.35, max_watts=100.0, lag_s=10.0),
    # top few mm of powder under ~500 W of IR lamps; lamp filament + powder lag
    "lamps": dict(heat_capacity=120.0, loss=1.2, max_watts=500.0, lag_s=3.0),
}


# ---------------------------------------------------------------- MCU reference model


class McuHeaterGuard:
    """Reference model of what the motion MCU must do for one heater with no help from the host (simulated).

    `config_analog_in(min_value, max_value, range_check_count)`: each reading outside [min_value, max_value]
    counts; `range_check_count` in a row shuts the MCU down. `config_pwm(max_duration, shutdown_value)`: if the
    output is left at any value other than shutdown_value for more than max_duration ticks without a new
    `set_pwm`, the MCU shuts down. In shutdown the output is shutdown_value and new duties are ignored.
    """

    def __init__(
        self,
        min_value: int,
        max_value: int,
        range_check_count: int = RANGE_CHECK_COUNT,
        max_duration: int = 0,
        shutdown_value: int = 0,
    ):
        if not 0 <= min_value <= max_value <= 65535 or range_check_count < 1:
            raise ThermalError("Bad ADC window for the MCU guard.")
        self.min_value, self.max_value, self.range_check_count = min_value, max_value, range_check_count
        self.max_duration, self.shutdown_value = max_duration, shutdown_value
        self.value = shutdown_value
        self.last_set = 0
        self.bad = 0
        self.shutdown: str | None = None

    @property
    def output(self) -> int:
        return self.shutdown_value if self.shutdown else self.value

    def adc(self, clock: int, raw: int) -> None:
        if self.min_value <= raw <= self.max_value:
            self.bad = 0
            return
        self.bad += 1
        if self.bad >= self.range_check_count and not self.shutdown:
            self.shutdown = MCU_ADC
        self.poll(clock)

    def set_pwm(self, clock: int, value: int) -> None:
        self.poll(clock)
        if not self.shutdown:
            self.value, self.last_set = int(value), clock

    def poll(self, clock: int) -> None:
        if (
            not self.shutdown
            and self.max_duration
            and self.value != self.shutdown_value
            and clock - self.last_set > self.max_duration
        ):
            self.shutdown = MCU_PWM


# ---------------------------------------------------------------- verify_heater


class VerifyHeater:
    """Klipper-style check that a heater heats when told to and holds its target, plus two extras.

    Re-implemented from Klipper's documented verify_heater behaviour, checked once per `interval`:
    - Within `hysteresis` of the target (or no target): all fine, the error count is cleared.
    - Below that range: the shortfall times the seconds since the last check is added to an error count
      (C*s); over `max_error` trips OUT_OF_RANGE. The default 120 trips after 12 s at 10 C short, or 120 s
      at 1 C short.
    - After the target is raised, while heating up: each `heating_gain` C gained within `check_gain_time` s
      clears the count. If no gain comes in time the approach check ends and the count, no longer cleared,
      trips NOT_HEATING (open heater, or a thermistor that isn't on its heater).
    Extras that Klipper leaves to max_temp: `min_temp`/`max_temp` checked on the host too (OVER_TEMP,
    UNDER_TEMP), and HEATING_WHILE_OFF: with the duty at 0 and the temperature above target + hysteresis, a
    rise of heating_gain within check_gain_time, after `off_settle_s` for heat already on its way, means the
    output is stuck on, or this sensor is on another heater. Turn it off (`check_off_rise=False`) for a
    heater that something else can warm faster than that, e.g. walls next to strong lamps.
    """

    def __init__(
        self,
        name: str = "heater",
        hysteresis: float = 5.0,
        max_error: float = 120.0,
        check_gain_time: float = 20.0,
        heating_gain: float = 2.0,
        min_temp: float | None = None,
        max_temp: float | None = None,
        check_off_rise: bool = True,
        off_settle_s: float | None = None,
        interval: float = 1.0,
    ):
        for label, v in (
            ("hysteresis", hysteresis),
            ("max_error", max_error),
            ("check_gain_time", check_gain_time),
            ("heating_gain", heating_gain),
            ("interval", interval),
        ):
            if not (math.isfinite(v) and v > 0):
                raise ThermalError(f"verify_heater {label} must be above 0.")
        self.name, self.hysteresis, self.max_error = name, hysteresis, max_error
        self.check_gain_time, self.heating_gain = check_gain_time, heating_gain
        self.min_temp, self.max_temp = min_temp, max_temp
        self.check_off_rise = check_off_rise
        self.off_settle_s = check_gain_time if off_settle_s is None else off_settle_s
        self.interval = interval
        self.reset()

    def reset(self) -> None:
        self.error = 0.0
        self.approaching = False
        self.fault: HeaterFault | None = None
        self._starting = False
        self._goal_temp = 0.0
        self._goal_time = 0.0
        self._gave_up = False
        self._last_t: float | None = None
        self._last_target = 0.0
        self._off_since: float | None = None
        self._off_window: deque[tuple[float, float]] = deque()

    def _trip(self, kind: str, message: str):
        self.fault = HeaterFault(self.name, kind, message)
        raise self.fault

    def check(self, t: float, temp: float, target: float, duty: float | None = None) -> None:
        """Raise HeaterFault (and keep raising it) if this heater must be shut down."""
        if self.fault is not None:
            raise self.fault
        if math.isnan(temp):
            self._trip(BAD_READING, "the sensor gave no number")
        if self.max_temp is not None and temp > self.max_temp:
            self._trip(OVER_TEMP, f"{temp:.1f} C is over its {self.max_temp:g} C limit")
        if self.min_temp is not None and temp < self.min_temp:
            self._trip(UNDER_TEMP, f"{temp:.1f} C is under {self.min_temp:g} C: is the sensor unplugged?")
        if self._last_t is not None and t - self._last_t < self.interval - 1e-9:
            return
        dt = 0.0 if self._last_t is None else min(t - self._last_t, 2 * self.interval)
        self._last_t = t
        self._off_check(t, temp, target, duty)
        changed, self._last_target = target != self._last_target, target
        short = (target - self.hysteresis) - temp
        if target <= 0 or short <= 0:
            self.approaching = self._starting = self._gave_up = False
            if temp <= target + self.hysteresis or target <= 0:
                self.error = 0.0
            return
        self.error += short * dt
        if changed and not self.approaching:
            self.approaching = self._starting = True
            self._gave_up = False
            self._goal_temp, self._goal_time = temp + self.heating_gain, t + self.check_gain_time
        elif self.approaching:
            if temp >= self._goal_temp:
                self.error, self._starting = 0.0, False
                self._goal_temp, self._goal_time = temp + self.heating_gain, t + self.check_gain_time
            elif t >= self._goal_time:
                self.approaching, self._gave_up = False, True
            elif self._starting:
                self._goal_temp = min(self._goal_temp, temp + self.heating_gain)  # heat still on its way
        if not self.approaching and self.error >= self.max_error:
            if self._gave_up:
                self._trip(
                    NOT_HEATING,
                    f"not heating: under {self.heating_gain:g} C gained in {self.check_gain_time:g} s "
                    f"(at {temp:.1f} C, target {target:g} C). Check the heater and that its sensor is on it.",
                )
            self._trip(
                OUT_OF_RANGE,
                f"can't hold {target:g} C (at {temp:.1f} C). The heater may have failed, or its sensor fallen off.",
            )

    def _off_check(self, t: float, temp: float, target: float, duty: float | None) -> None:
        if not self.check_off_rise or duty is None or duty > 0 or temp <= max(target, 0.0) + self.hysteresis:
            self._off_since = None
            self._off_window.clear()
            return
        if self._off_since is None:
            self._off_since = t
        if t - self._off_since < self.off_settle_s:
            return
        w = self._off_window
        w.append((t, temp))
        while w and w[0][0] < t - self.check_gain_time:
            w.popleft()
        low = min(x for _, x in w)
        if temp - low >= self.heating_gain:
            self._trip(
                HEATING_WHILE_OFF,
                f"rose {temp - low:.1f} C in {t - w[0][0]:.0f} s with its heater off: the output may be stuck on, "
                "or this sensor is on another heater.",
            )


def check_wiring(rises: Mapping[str, Mapping[str, float]], min_rise: float = 2.0) -> None:
    """Check sensor wiring from a one-heater-at-a-time test (simulated or real).

    rises[h][s] is how much channel s's sensor rose while only heater h was on. Each heater must raise its own
    sensor by min_rise and more than any other. Raises HeaterFault(kind=WIRING) naming every problem.
    """
    problems = []
    for h, row in rises.items():
        own = row.get(h, 0.0)
        best = max(row, key=lambda s: row[s]) if row else h
        if not row or row[best] < min_rise:
            problems.append(f"{h} raised its own sensor only {own:.1f} C: heater, fuse or sensor not connected?")
        elif best != h:
            back = rises.get(best, {})
            if back and max(back, key=lambda s: back[s]) == h:
                pair = sorted((h, best))
                msg = f"sensors of {pair[0]} and {pair[1]} look swapped"
            else:
                msg = f"{h} warmed {best}'s sensor ({row[best]:.1f} C) more than its own ({own:.1f} C)"
            if msg not in problems:
                problems.append(msg)
    if problems:
        raise HeaterFault(", ".join(sorted(rises)), WIRING, "; ".join(problems))


# ---------------------------------------------------------------- autotune


@dataclass(frozen=True)
class TuneResult:
    kp: float  # Klipper units, ready for PID()
    ki: float
    kd: float
    ku: float  # ultimate gain, duty per C
    tu: float  # ultimate period, s
    amplitude: float  # C, half the peak-to-peak swing
    peaks: tuple[tuple[float, float], ...]  # (time, temp) of every peak used


class RelayTuner:
    """Relay (bang-bang) autotune, the method Klipper's PID_CALIBRATE uses.

    Full power until the reading reaches `target`, off until it falls to target - hysteresis, repeat. The
    swing and period of the oscillation give Ku = 4 d / (pi a) (d = half the power swing, a = half the
    temperature swing) and Tu; then Ziegler-Nichols classic PID: Kp = 0.6 Ku, Ti = Tu / 2, Td = Tu / 8. The
    relay hysteresis makes a look bigger than at the true ultimate point, so the gains come out a little
    gentler than textbook ZN, which suits a slow bed. Peaks overshoot the target by lag x heating rate, so tune
    well under max_temp: crossing `max_temp` raises HeaterFault. Feed it smoothed readings.
    """

    def __init__(
        self,
        target: float,
        max_power: float = 1.0,
        hysteresis: float = 5.0,
        cycles: int = 4,
        skip: int = 1,
        max_temp: float | None = None,
        timeout_s: float = 4 * 3600.0,
        name: str = "heater",
    ):
        if not (0 < max_power <= 1) or hysteresis <= 0 or cycles < 2 or skip < 0:
            raise ThermalError("Bad autotune settings.")
        if max_temp is not None and target >= max_temp:
            raise ThermalError("Tune below the heater's max_temp.")
        self.target, self.max_power, self.hysteresis = target, max_power, hysteresis
        self.cycles, self.skip, self.max_temp, self.timeout_s, self.name = cycles, skip, max_temp, timeout_s, name
        self.heating = True
        self.done = False
        self._t0: float | None = None
        self._extreme: tuple[float, float] | None = None
        self.highs: list[tuple[float, float]] = []
        self.lows: list[tuple[float, float]] = []

    def update(self, t: float, temp: float) -> float:
        if self.done:
            return 0.0
        if self._t0 is None:
            self._t0 = t
        if self.max_temp is not None and temp >= self.max_temp:
            self.done = True
            raise HeaterFault(self.name, OVER_TEMP, f"autotune reached {temp:.1f} C: tune at a lower target")
        if t - self._t0 > self.timeout_s:
            self.done = True
            raise HeaterFault(self.name, NOT_HEATING, "autotune found no steady swing in time")
        if self.heating:
            if self._extreme is None or temp < self._extreme[1]:
                self._extreme = (t, temp)  # lowest point after switching on
            if temp >= self.target:
                if self._extreme is not None and self.highs:
                    self.lows.append(self._extreme)
                self.heating, self._extreme = False, (t, temp)
        else:
            if temp > self._extreme[1]:
                self._extreme = (t, temp)  # highest point after switching off
            if temp <= self.target - self.hysteresis:
                self.highs.append(self._extreme)
                self.heating, self._extreme = True, (t, temp)
                if len(self.highs) >= self.skip + self.cycles + 1 and len(self.lows) >= self.skip + self.cycles:
                    self.done = True
                    return 0.0
        return self.max_power if self.heating else 0.0

    def result(self) -> TuneResult:
        if not self.done or len(self.highs) < self.skip + 2:
            raise ThermalError("Autotune hasn't finished.")
        highs, lows = self.highs[self.skip :], self.lows[self.skip :]
        tu = float(np.median(np.diff([p[0] for p in highs])))
        swings = [h[1] - lo[1] for h, lo in zip(highs, lows)]
        a = float(np.median(swings)) / 2
        if a <= 0 or tu <= 0:
            raise ThermalError("Autotune saw no swing.")
        ku = 4 * (self.max_power / 2) / (math.pi * a)
        kp = 0.6 * ku
        ki, kd = kp / (tu / 2), kp * (tu / 8)
        return TuneResult(
            kp * PID_SCALE, ki * PID_SCALE, kd * PID_SCALE, ku, tu, a, tuple(highs) + tuple(lows[: len(highs)])
        )


def autotune_model(
    plant: HeaterModel,
    target: float,
    sensor: SensorModel | None = None,
    dt: float = REPORT_S,
    smooth_time: float = 1.0,
    **tuner_kw,
) -> TuneResult:
    """Run a RelayTuner against a simulated plant (and sensor) and return its gains."""
    sensor = sensor or SensorModel(tau_s=0.0, ambient=plant.ambient)
    tuner = RelayTuner(target, **tuner_kw)
    duty, t, smooth = tuner.max_power, 0.0, None
    while not tuner.done:
        plant.step(dt, duty)
        sensor.step(dt, plant.temp)
        t += dt
        reading = sensor.read_c()
        smooth = reading if smooth is None else smooth + (reading - smooth) * min(1.0, dt / smooth_time)
        duty = tuner.update(t, smooth)
    return tuner.result()


# ---------------------------------------------------------------- ramps


def _process_temps(process) -> tuple[dict[str, float], dict]:
    """Group targets and the other heat numbers from a process.json dict or a job.profile.Process."""
    if isinstance(process, Mapping):
        temps = process.get("temps")
        if isinstance(temps, Mapping):
            targets = {g: float(temps.get(g, 0.0) or 0.0) for g in HEATER_GROUPS}
        else:
            targets = {
                "piston": float(process.get("piston_temp", 0.0)),
                "walls": float(process.get("wall_temp", 0.0)),
                "lamps": float(process.get("lamp_temp", 0.0)),
            }
        get = process.get
    else:
        targets = {"piston": process.piston_temp, "walls": process.wall_temp, "lamps": process.lamp_temp}

        def get(key, default=None):
            return getattr(process, key, default)

    rest = {k: get(k) for k in ("soak_minutes", "cool_rate", "open_temp") if get(k) is not None}
    return targets, rest


@dataclass(frozen=True)
class RampPlan:
    """Heat targets as pure functions of time: preheat in steps, soak, and the end-of-job cooldown.

    Preheat: every heated group's target climbs from `start_temp` in `preheat_step` C steps at `preheat_rate`
    C a minute (the first step at once), each group stopping at its own target; 0 jumps straight there. Then
    the targets hold for `soak_s`. Cooldown (time counted from its own start) follows exactly the rule of
    job/klipper.py cooldown(): every target above open_temp steps down 1 C at once and then 1 C every
    60/cool_rate s, never below open_temp, until the hottest reaches it; targets at or under open_temp stay.
    After `cooldown_s` the service switches the heaters off, as SLS_FINISH does. `smooth_cooldown` ramps
    linearly instead, so the target itself never falls faster than cool_rate (not what Klipper does).
    The service may hold the plan's clock while a group lags behind its target.
    """

    targets: Mapping[str, float]  # by group; stored with every group, missing ones as 0
    start_temp: float = 25.0
    preheat_rate: float = 2.0  # C a minute
    preheat_step: float = 5.0  # C; keep it at or under verify_heater's hysteresis
    soak_s: float = 0.0
    cool_rate: float = 0.5  # C a minute
    open_temp: float = 50.0
    smooth_cooldown: bool = False

    def __post_init__(self):
        unknown = sorted(set(self.targets) - set(HEATER_GROUPS))
        if unknown:
            raise ThermalError(f"Unknown heater group {', '.join(unknown)}. Use {', '.join(HEATER_GROUPS)}.")
        clean = {g: float(self.targets.get(g, 0.0)) for g in HEATER_GROUPS}
        for label, v in [*clean.items(), ("start_temp", self.start_temp), ("open_temp", self.open_temp)]:
            if not math.isfinite(v):
                raise ThermalError(f"{label} must be a normal number.")
        for label, v in (
            ("preheat_rate", self.preheat_rate),
            ("preheat_step", self.preheat_step),
            ("soak_s", self.soak_s),
            ("cool_rate", self.cool_rate),
        ):
            if not (math.isfinite(v) and v >= 0):
                raise ThermalError(f"{label} can't be below 0.")
        if self.preheat_rate > 0 and self.preheat_step <= 0:
            raise ThermalError("preheat_step must be above 0.")
        if any(t < 0 for t in clean.values()):
            raise ThermalError("Targets can't be below 0.")
        object.__setattr__(self, "targets", clean)  # every group, as floats

    @classmethod
    def from_process(cls, process, **kw) -> RampPlan:
        """From process.json (a dict with temps.piston/walls/lamps) or a job.profile.Process."""
        targets, rest = _process_temps(process)
        args = {"targets": targets}
        if "soak_minutes" in rest:
            args["soak_s"] = float(rest["soak_minutes"]) * 60
        for key in ("cool_rate", "open_temp"):
            if key in rest:
                args[key] = float(rest[key])
        return cls(**(args | kw))

    # preheat

    @property
    def _step_s(self) -> float:
        return self.preheat_step * 60 / self.preheat_rate

    @property
    def preheat_steps(self) -> int:
        top = max(self.targets.values())
        if self.preheat_rate <= 0 or top <= self.start_temp:
            return 0
        return math.ceil((top - self.start_temp) / self.preheat_step - 1e-9)

    @property
    def preheat_s(self) -> float:
        return self.preheat_steps * self._step_s if self.preheat_steps else 0.0

    @property
    def warmup_s(self) -> float:
        return self.preheat_s + self.soak_s

    def warmup_targets(self, t: float) -> dict[str, float]:
        n = self.preheat_steps
        if n == 0 or t >= self.preheat_s:
            return dict(self.targets)
        level = self.start_temp + min(n, math.floor(max(t, 0.0) / self._step_s + 1e-9) + 1) * self.preheat_step
        return {g: (min(v, level) if v > self.start_temp else v) for g, v in self.targets.items()}

    def warmup_phase(self, t: float) -> str:
        return "preheat" if t < self.preheat_s else ("soak" if t < self.warmup_s else "ready")

    # cooldown

    @property
    def cooldown_steps(self) -> int:
        top = max(self.targets.values())
        if self.cool_rate <= 0 or top <= self.open_temp:
            return 0
        return math.ceil(top - self.open_temp - 1e-9)

    @property
    def cooldown_s(self) -> float:
        if not self.cooldown_steps:
            return 0.0
        return (max(self.targets.values()) - self.open_temp) * 60 / self.cool_rate

    def cooldown_targets(self, t: float) -> dict[str, float]:
        """Targets t seconds into the cooldown."""
        n, o = self.cooldown_steps, self.open_temp
        if n == 0:
            return dict(self.targets)
        t = min(max(t, 0.0), self.cooldown_s)
        if self.smooth_cooldown:
            drop = self.cool_rate * t / 60
        else:
            drop = min(n, math.floor(t * self.cool_rate / 60 + 1e-9) + 1)
        return {g: (max(v - drop, o) if v > o else v) for g, v in self.targets.items()}

    def cooldown_done(self, t: float) -> bool:
        return t >= self.cooldown_s


# ---------------------------------------------------------------- one heater, and the group


class HeaterChannel:
    """One heater: its group, PID, duty cap, limits, sensor, and verify_heater.

    `max_power` caps the duty (Klipper's max_power). `max_temp` is the hard limit; both the host check and the
    MCU's ADC window sit `mcu_margin` C under it, so the MCU's few-reading delay still stops a runaway before
    the sensor passes max_temp (size the margin to heating rate x RANGE_CHECK_COUNT x REPORT_S). `watts` is
    only used for an optional power budget. `check_gain_time` defaults to 120 s, the value Tenth's
    printer.cfg uses for these slow pads. `integral_band` defaults to 10 C (see PID): on the guessed piston
    plant a cold step straight to 170 C then peaks near 171 C instead of 174.5 C. None gives Klipper's rule.
    `smooth_time` (the PID's derivative filter) defaults to 5 s, not Klipper's 1 s: with 0.3 C of reading noise
    every 0.3 s, a 1 s filter lets the D term turn noise into a few percent of net heat (the output can't go
    below 0), and in the sim that held the end of a 0.5 C/min cooldown nearly 5 C too warm. Slow beds lose
    nothing from the longer filter. Measure the real thermistor noise before changing it.
    """

    def __init__(
        self,
        name: str,
        group: str,
        kp: float,
        ki: float,
        kd: float,
        max_power: float = 1.0,
        min_temp: float = 0.0,
        max_temp: float = 175.0,
        mcu_margin: float = 1.0,
        sensor: Thermistor | IRSensor | None = None,
        watts: float = 0.0,
        verify: VerifyHeater | None = None,
        smooth_time: float = 5.0,
        integral_band: float | None = 10.0,
    ):
        if group not in HEATER_GROUPS:
            raise ThermalError(f"Heater {name}: unknown group {group!r}. Use {', '.join(HEATER_GROUPS)}.")
        if not (math.isfinite(mcu_margin) and 0 <= mcu_margin < max_temp - min_temp):
            raise ThermalError(f"Heater {name}: bad mcu_margin.")
        self.name, self.group = name, group
        self.pid = PID(kp, ki, kd, max_power, smooth_time, integral_band)
        self.max_power, self.min_temp, self.max_temp, self.mcu_margin = max_power, min_temp, max_temp, mcu_margin
        self.sensor = Thermistor() if sensor is None else sensor
        self.watts = watts
        self.verify = verify or VerifyHeater(name, check_gain_time=120.0, off_settle_s=30.0)
        self.verify.name = name
        if self.verify.min_temp is None:
            self.verify.min_temp = min_temp
        if self.verify.max_temp is None:
            self.verify.max_temp = self.trip_temp

    @property
    def trip_temp(self) -> float:
        return self.max_temp - self.mcu_margin

    def pwm_value(self, duty: float) -> int:
        """`set_pwm` value 0..65535 for a duty, never above the cap."""
        return int(round(min(max(duty, 0.0), self.max_power) * 65535))

    def pwm_config(self, oid: int, hz: int = MOTION_HZ, max_duration_s: float = MAX_HEAT_S) -> dict:
        """Fields for MOTION `config_pwm`: off (0) at shutdown, and off if the host goes quiet."""
        return {"oid": oid, "max_duration": round(max_duration_s * hz), "shutdown_value": 0}

    def analog_in_config(
        self, oid: int, hz: int = MOTION_HZ, report_s: float = REPORT_S, range_check_count: int = RANGE_CHECK_COUNT
    ) -> dict:
        """Fields for MOTION `config_analog_in`, with the hard ADC window from min_temp and trip_temp."""
        if not isinstance(self.sensor, Thermistor):
            raise ThermalError(f"Heater {self.name}: its sensor isn't a thermistor on the motion MCU.")
        lo, hi = self.sensor.adc_window(self.min_temp, self.trip_temp)
        return {
            "oid": oid,
            "sample_ticks": round(report_s * hz),
            "min_value": lo,
            "max_value": hi,
            "range_check_count": range_check_count,
        }

    def mcu_guard(self, hz: int = MOTION_HZ) -> McuHeaterGuard:
        a, p = self.analog_in_config(0, hz), self.pwm_config(0, hz)
        return McuHeaterGuard(a["min_value"], a["max_value"], a["range_check_count"], p["max_duration"], 0)


class HeaterGroup:
    """Runs every heater toward its group's target and says when the bed is ready to scan.

    Call `set_targets` (from a RampPlan or the service) and `update(t, temps)` once per reading period with
    each heater's temperature in C (thermistors converted with `channel.sensor.temp_from_adc`, the lamps from
    the IR sensor's `surface`). It returns the duty for each heater. Any HeaterFault (from verify_heater, a
    missing or broken reading, or `shutdown`) is latched in `.fault` and every duty is 0 from then on until
    `reset`. `in_window()` is True once every heated group has stayed within its window (C either side of the
    target, `windows`, default 2) for `settle_s`: the service holds the laser until then. With
    `max_total_watts`, duties are scaled down together when the heaters' `watts` would add up to more.
    """

    def __init__(
        self,
        channels: Iterable[HeaterChannel],
        windows: Mapping[str, float] | None = None,
        settle_s: float = 30.0,
        smooth_time: float = 1.0,
        stale_s: float = 2.0,
        max_total_watts: float | None = None,
    ):
        self.channels = list(channels)
        names = [c.name for c in self.channels]
        if len(set(names)) != len(names):
            raise ThermalError("Two heaters have the same name.")
        self.windows = {g: 2.0 for g in HEATER_GROUPS} | dict(windows or {})
        self.settle_s, self.smooth_time, self.stale_s = settle_s, smooth_time, stale_s
        self.max_total_watts = max_total_watts
        self.targets = {g: 0.0 for g in HEATER_GROUPS}
        self.reset()

    @classmethod
    def from_profile(cls, machine, gains: Mapping[str, tuple[float, float, float]], lamp_sensor=None, **kw):
        """Channels for a job.profile.MachineProfile. gains[name] = (kp, ki, kd) in Klipper units.

        A heater with no sensor is left out (held off, as printer.cfg does), except the lamps when
        `lamp_sensor` (an IRSensor) is given. Only "Generic 3950" thermistors are modelled.
        """
        channels = []
        for h in machine.heaters:
            if h.sensor is None and not (h.group == "lamps" and lamp_sensor is not None):
                continue
            if h.name not in gains:
                raise ThermalError(f"Heater {h.name} has no PID gains yet: run the autotune first.")
            if h.sensor is None:
                sensor = lamp_sensor
            elif h.sensor_type == "Generic 3950":
                sensor = Thermistor()
            else:
                raise ThermalError(f"Heater {h.name}: {h.sensor_type} isn't modelled here yet.")
            kp, ki, kd = gains[h.name]
            channels.append(HeaterChannel(h.name, h.group, kp, ki, kd, max_temp=h.max_temp, sensor=sensor))
        return cls(channels, **kw)

    def reset(self) -> None:
        self.fault: HeaterFault | None = None
        self.time: float | None = None
        self._started = 0.0
        self.temps: dict[str, float] = {}
        self.duties = {c.name: 0.0 for c in self.channels}
        self._read_at: dict[str, float] = {}
        self._since: dict[str, float | None] = {g: None for g in HEATER_GROUPS}
        for c in self.channels:
            c.pid.reset()
            c.verify.reset()

    def set_targets(self, targets: Mapping[str, float]) -> None:
        new = dict(self.targets)
        for g, v in targets.items():
            if g not in HEATER_GROUPS:
                raise ThermalError(f"Unknown heater group {g!r}.")
            v = float(v)
            if not (math.isfinite(v) and v >= 0):
                raise ThermalError(f"The {g} target must be 0 or more.")
            mine = [c for c in self.channels if c.group == g]
            if v > 0 and not mine:
                raise ThermalError(f"The {g} can't be heated: no heater with a sensor is set up for them.")
            for c in mine:
                if v > c.max_temp - MAX_TARGET_GAP:
                    raise ThermalError(f"{c.name}: {v:g} C is too close to its {c.max_temp:g} C limit.")
            if v != new[g]:
                self._since[g] = None
            new[g] = v
        self.targets = new

    def shutdown(self, reason: str = "stopped") -> None:
        """Latch a fault from outside (e-stop, MCU shutdown, interlock): every heater off."""
        if self.fault is None:
            self.fault = HeaterFault("all", SHUTDOWN, reason)
        self.duties = {c.name: 0.0 for c in self.channels}

    def update(self, t: float, temps: Mapping[str, float]) -> dict[str, float]:
        """New readings (C, by heater name) at time t -> duty for every heater.

        A heater with no new reading keeps its last duty (the PID runs on readings, like Klipper's);
        one with none for `stale_s` faults.
        """
        if self.fault is not None:
            return dict(self.duties)
        last, self.time = self.time, t
        if last is None:
            self._started = t
        try:
            duties = dict(self.duties)
            for c in self.channels:
                if c.name not in temps:
                    if t - self._read_at.get(c.name, self._started) > self.stale_s:
                        raise HeaterFault(c.name, STALE, f"no reading for over {self.stale_s:g} s")
                    continue
                reading = float(temps[c.name])
                if math.isnan(reading):
                    raise HeaterFault(c.name, BAD_READING, "the sensor gave no number")
                if reading > c.trip_temp:  # the same line as the MCU's ADC window, checked on every reading
                    raise HeaterFault(c.name, OVER_TEMP, f"read {reading:.1f} C, over its {c.trip_temp:g} C limit")
                if reading < c.min_temp:
                    raise HeaterFault(c.name, UNDER_TEMP, f"read {reading:.1f} C: is the sensor unplugged?")
                old, self._read_at[c.name] = self.temps.get(c.name), t
                if old is None or not (math.isfinite(old) and math.isfinite(reading)):
                    self.temps[c.name] = reading
                else:
                    self.temps[c.name] = old + (reading - old) * min(1.0, (t - last) / self.smooth_time)
                duties[c.name] = min(c.pid.update(t, reading, self.targets[c.group]), c.max_power)
            if self.max_total_watts is not None:
                total = sum(duties[c.name] * c.watts for c in self.channels)
                if total > self.max_total_watts:
                    scale = self.max_total_watts / total
                    duties = {k: v * scale for k, v in duties.items()}
            for c in self.channels:
                if c.name in self.temps:
                    c.verify.check(t, self.temps[c.name], self.targets[c.group], duties[c.name])
        except HeaterFault as fault:
            self.fault = fault
            self.duties = {c.name: 0.0 for c in self.channels}
            return dict(self.duties)
        self.duties = duties
        self._track_window(t)
        return dict(self.duties)

    def _track_window(self, t: float) -> None:
        for g in HEATER_GROUPS:
            target, mine = self.targets[g], [c for c in self.channels if c.group == g]
            ok = target > 0 and all(
                c.name in self.temps and abs(self.temps[c.name] - target) <= self.windows[g] for c in mine
            )
            if not ok:
                self._since[g] = None
            elif self._since[g] is None:
                self._since[g] = t

    def group_in_window(self, group: str) -> bool:
        if self.fault is not None or self.time is None:
            return False
        if self.targets[group] <= 0:
            return True
        since = self._since[group]
        return since is not None and self.time - since >= self.settle_s

    def in_window(self, want: Mapping[str, float] | None = None) -> bool:
        """True when it is safe, heat-wise, to scan: no fault and every heated group settled in its window.

        With `want` (the job's own targets, e.g. RampPlan.targets) the current targets must also be those, so a
        group settled on a preheat step doesn't count.
        """
        if want is not None and any(abs(self.targets[g] - float(v)) > 1e-9 for g, v in want.items()):
            return False
        return self.fault is None and self.time is not None and all(self.group_in_window(g) for g in HEATER_GROUPS)

    def status(self) -> dict:
        return {
            "fault": None
            if self.fault is None
            else {"heater": self.fault.heater, "kind": self.fault.kind, "message": str(self.fault)},
            "in_window": self.in_window(),
            "targets": dict(self.targets),
            "groups": {g: self.group_in_window(g) for g in HEATER_GROUPS},
            "heaters": {
                c.name: {"group": c.group, "temp": self.temps.get(c.name), "duty": self.duties.get(c.name, 0.0)}
                for c in self.channels
            },
        }
