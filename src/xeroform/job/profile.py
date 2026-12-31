"""A printer, described once. Everything board- or machine-specific lives here.

Saved as JSON, so a new printer is a new file and no new code. Numbers marked
"measure" in docs/PRINTER_JOBS.md are placeholders until the machine is tuned.
"""

from __future__ import annotations
import json
import math
from dataclasses import asdict, dataclass, field, fields, is_dataclass

from .boards import BOARDS

FORMAT = "tenth-machine"
VERSION = 1
HEATER_GROUPS = ("piston", "walls", "lamps")
MAX_HEATER_TEMP = 250.0  # C; Klipper shuts everything down above a heater's max_temp, so it must stay a real limit
RESERVED_NAMES = ("laser_start", "laser_done", "laser_timeout", "chamber", "electronics")
HEATER_BINS = ("build", "feed")
SENSOR_TYPES = (
    "Generic 3950",
    "EPCOS 100K B57560G104F",
    "ATC Semitec 104GT-2",
    "ATC Semitec 104NT-4-R025H42G",
    "NTC 100K MGB18-104F39050L32",
    "Honeywell 100K 135-104LAG-J01",
    "SliceEngineering 450",
    "TDK NTCG104LH104JT1",
    "PT1000",
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


class JobError(ValueError):
    """The build can't be written for this printer. The message says why."""


@dataclass
class Bed:
    """A piston on a lead screw. 0 is the sensor at the bottom, up is positive."""

    lead: float = 2.0  # mm the piston moves per screw turn
    steps: int = 200  # full motor steps per turn
    microsteps: int = 16
    travel: float = 114.0  # mm from the sensor to the top
    current: float = 0.8  # A RMS
    speed: float = 3.0  # mm/s
    accel: float = 50.0  # mm/s^2
    invert: bool = False  # flip if the piston moves the wrong way

    @property
    def full_step(self) -> float:
        return self.lead / self.steps


@dataclass
class Recoater:
    motors: int = 2  # each side has its own motor and its own sensor, which squares the roller
    mm_per_turn: float = 40.0  # GT2 belt, 20 teeth
    steps: int = 200
    microsteps: int = 16
    travel: float = 360.0
    current: float = 0.6
    sweep_speed: float = 50.0
    return_speed: float = 80.0
    accel: float = 300.0
    invert: list[bool] = field(default_factory=lambda: [False, False])


@dataclass
class Process:
    feed_ratio: float = 1.2  # feed bed move / layer height, rounded up to a whole motor step
    build_level: float = 113.0  # build piston level with the deck, mm above its sensor
    feed_start: float = 1.0  # feed piston when its bin is filled, mm above its sensor
    slack: float = 0.5  # overshoot before layer 1, so the nut is already pushed the right way
    base_layers: int = 30  # powder only, under the parts: a warm mattress
    cover_layers: int = 20  # powder only, over the parts: a warm blanket
    piston_temp: float = 0.0  # C; 0 = no heat
    wall_temp: float = 0.0
    lamp_temp: float = 0.0
    soak_minutes: float = 0.0
    spread_wait: float = 3.0  # s after spreading a layer the laser will scan, so the fresh powder warms first
    cool_rate: float = 0.5  # C a minute the heaters step down after the last layer; 0 = straight off
    open_temp: float = 50.0  # C; the cooldown ends here, and the powder stays shut in until below it


@dataclass
class Heater:
    name: str
    output: str  # HE0..HE3 or BED
    sensor: str | None  # T0..T3, TB, or None: then the output is held off
    group: str  # "piston", "walls" or "lamps": which temperature it follows
    bin: str | None = None  # "build" or "feed": switched off when that bin is let down
    max_temp: float = 175.0
    sensor_type: str = "Generic 3950"


@dataclass
class Laser:
    writer: str = "tenth"  # key in lasers.LASER_WRITERS
    handshake: bool = True  # Klipper waits for the laser controller after each layer
    max_power: float = 10.0  # W; job powers are written as a share of this
    max_speed: float = 3000.0  # mm/s
    field: float = 95.0  # mm, the square the mirrors may reach, centred on the plate
    flip_x: bool = False
    flip_y: bool = False
    swap_xy: bool = False
    # microseconds, for the controller. Tuned on card
    laser_on_delay: int = 0
    laser_off_delay: int = 0
    jump_delay: int = 0
    corner_delay: int = 0


def _tenth_heaters() -> list[Heater]:
    return [
        Heater("build_piston", "HE0", "T0", "piston", "build"),
        Heater("feed_piston", "HE1", "T1", "piston", "feed"),
        Heater("build_walls", "HE3", "T2", "walls", "build"),
        Heater("feed_walls", "BED", "T3", "walls", "feed"),
        Heater("lamps", "HE2", None, "lamps"),
    ]


@dataclass
class MachineProfile:
    name: str = "Tenth"
    board: str = "octopus-v1.1"  # key in boards.BOARDS
    build: Bed = field(default_factory=Bed)
    feed: Bed = field(default_factory=Bed)
    recoater: Recoater = field(default_factory=Recoater)
    process: Process = field(default_factory=Process)
    heaters: list[Heater] = field(default_factory=_tenth_heaters)
    chamber_sensor: str | None = "TB"
    laser: Laser = field(default_factory=Laser)

    def __post_init__(self):
        self.validate()

    # ---------- checks ----------

    def validate(self) -> None:
        from .lasers import LASER_WRITERS

        if _has_control_chars(self.name):
            raise JobError("Printer name can't contain control characters.")
        if self.board not in BOARDS:
            raise JobError(f"Unknown board {self.board!r}. Available: {', '.join(BOARDS)}.")
        if self.laser.writer not in LASER_WRITERS:
            raise JobError(f"Unknown laser format {self.laser.writer!r}. Available: {', '.join(LASER_WRITERS)}.")
        b, p, r = BOARDS[self.board], self.process, self.recoater
        for label, bed in (("build", self.build), ("feed", self.feed)):
            for name in ("lead", "steps", "microsteps", "travel", "current", "speed", "accel"):
                if not _positive(getattr(bed, name)):
                    raise JobError(f"{label}.{name} must be above 0.")
        for name in ("mm_per_turn", "steps", "microsteps", "travel", "current", "sweep_speed", "return_speed", "accel"):
            if not _positive(getattr(r, name)):
                raise JobError(f"recoater.{name} must be above 0.")
        if (
            r.motors not in (1, 2)
            or not isinstance(r.invert, list)
            or len(r.invert) < r.motors
            or not all(isinstance(x, bool) for x in r.invert)
        ):
            raise JobError("recoater.motors must be 1 or 2, with one invert value each.")
        for name in ("laser_on_delay", "laser_off_delay", "jump_delay", "corner_delay"):
            v = getattr(self.laser, name)
            if not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100_000):
                raise JobError(f"laser.{name} must be a whole number of microseconds from 0 to 100000.")
        for name in ("max_power", "max_speed", "field"):
            if not _positive(getattr(self.laser, name)):
                raise JobError(f"laser.{name} must be above 0.")
        if not _positive(p.feed_ratio):
            raise JobError("process.feed_ratio must be above 0.")
        for name in (
            "slack",
            "base_layers",
            "cover_layers",
            "piston_temp",
            "wall_temp",
            "lamp_temp",
            "soak_minutes",
            "spread_wait",
            "cool_rate",
            "open_temp",
        ):
            v = getattr(p, name)
            if not (_number(v) and v >= 0):
                raise JobError(f"process.{name} can't be below 0.")
        if not 0 < p.build_level <= self.build.travel - p.slack:
            raise JobError(
                f"process.build_level must be between 0 and {self.build.travel - p.slack:g} mm: "
                "the piston first goes above it to take up the slack."
            )
        if 0 < p.cool_rate < 0.1:
            raise JobError("process.cool_rate must be 0 (heaters straight off) or at least 0.1 C a minute.")
        if not p.slack <= p.feed_start < self.feed.travel:
            raise JobError(f"process.feed_start must be from {p.slack:g} to {self.feed.travel:g} mm.")
        outputs, sensors, names = [], [], []
        for h in self.heaters:
            if not h.name.isascii() or not h.name.replace("_", "").isalnum() or not h.name.islower():
                raise JobError(f"Heater name {h.name!r}: use small letters, digits and _.")
            if h.name in RESERVED_NAMES:
                raise JobError(f"Heater name {h.name!r} is already used by the printer's settings. Pick another.")
            if not (_positive(h.max_temp) and h.max_temp <= MAX_HEATER_TEMP):
                raise JobError(f"Heater {h.name}: max_temp must be above 0 and at most {MAX_HEATER_TEMP:g} C.")
            if not isinstance(h.group, str) or h.group not in HEATER_GROUPS:
                raise JobError(f"Heater {h.name}: unknown group {h.group!r}. Use one of {', '.join(HEATER_GROUPS)}.")
            if h.bin is not None and (not isinstance(h.bin, str) or h.bin not in HEATER_BINS):
                raise JobError(f"Heater {h.name}: unknown bin {h.bin!r}. Use one of {', '.join(HEATER_BINS)}.")
            if (
                not isinstance(h.sensor_type, str)
                or _has_control_chars(h.sensor_type)
                or h.sensor_type not in SENSOR_TYPES
            ):
                raise JobError(
                    f"Heater {h.name}: unsupported sensor type {h.sensor_type!r}. "
                    f"Use one of: {', '.join(SENSOR_TYPES)}."
                )
            if h.output not in b.heaters:
                raise JobError(f"{b.name} has no heater output {h.output!r} (for {h.name}).")
            if h.sensor is not None and h.sensor not in b.temps:
                raise JobError(f"{b.name} has no temperature input {h.sensor!r} (for {h.name}).")
            names.append(h.name)
            outputs.append(h.output)
            sensors += [h.sensor] if h.sensor else []
        if self.chamber_sensor is not None:
            if self.chamber_sensor not in b.temps:
                raise JobError(f"{b.name} has no temperature input {self.chamber_sensor!r} (for the chamber).")
            sensors.append(self.chamber_sensor)
        for what, used in (("heater name", names), ("heater output", outputs), ("temperature input", sensors)):
            twice = sorted({u for u in used if used.count(u) > 1})
            if twice:
                raise JobError(f"The same {what} is used twice: {', '.join(twice)}.")
        for group, target in (("piston", p.piston_temp), ("walls", p.wall_temp), ("lamps", p.lamp_temp)):
            mine = [h for h in self.heaters if h.group == group]
            if target > 0 and (not mine or any(h.sensor is None for h in mine)):
                raise JobError(f"The {group} can't be heated: no temperature sensor is set up for them.")
            for h in mine:
                if target > h.max_temp - 5:
                    raise JobError(f"{h.name}: {target:g} C is too close to its {h.max_temp:g} C limit.")

    def layer_steps(self, layer: float) -> tuple[int, int]:
        """Full motor steps the build and feed beds move per layer.

        Raises JobError unless the layer is a whole number of full steps: a
        motor is only accurate there, and every layer then repeats the same way.
        """
        full = self.build.full_step
        steps = round(layer / full)
        if steps < 1 or abs(steps * full - layer) > 1e-6:
            low = max(1, math.floor(layer / full + 1e-9))
            near = " or ".join(f"{n * full:g}" for n in (low, low + 1))
            raise JobError(
                f"A {layer:g} mm layer isn't a whole number of motor steps on this printer "
                f"(one step is {full:g} mm). Use {near} mm layers."
            )
        return steps, max(1, math.ceil(layer * self.process.feed_ratio / self.feed.full_step - 1e-6))

    # ---------- JSON ----------

    def to_dict(self) -> dict:
        return {"format": FORMAT, "version": VERSION, **asdict(self)}

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.to_dict(), f, indent=2)
            f.write("\n")

    @classmethod
    def from_dict(cls, data: dict) -> MachineProfile:
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise JobError("This is not a printer profile.")
        if data.get("version") != VERSION:
            raise JobError("This printer profile was made by a different version.")
        values = {k: v for k, v in data.items() if k not in ("format", "version")}
        try:
            if "heaters" in values:
                values["heaters"] = [_read(Heater, h, "heaters") for h in values["heaters"]]
            return _read(cls, values, "profile")
        except (TypeError, AttributeError) as e:
            raise JobError(f"The printer profile has a value of the wrong kind: {e}") from e

    @classmethod
    def load(cls, path: str) -> MachineProfile:
        try:
            with open(path, encoding="utf-8") as f:
                return cls.from_dict(json.load(f))
        except OSError as e:
            raise JobError(f"Could not open {path}: {e.strerror or e}") from e
        except ValueError as e:
            if isinstance(e, JobError):
                raise
            raise JobError(f"{path} is not a valid JSON file.") from e


_PARTS = {"build": Bed, "feed": Bed, "recoater": Recoater, "process": Process, "laser": Laser}


def _read(cls, data: dict, where: str):
    if not isinstance(data, dict):
        raise JobError(f"{where} must be a group of settings.")
    unknown = sorted(set(data) - {f.name for f in fields(cls)})
    if unknown:
        raise JobError(f"Unknown setting in {where}: {', '.join(unknown)}.")
    defaults = None if cls is Heater else cls()
    values = {}
    for k, v in data.items():
        if cls is MachineProfile and k in _PARTS:
            v = _read(_PARTS[k], v, k)
        elif defaults is not None and not is_dataclass(getattr(defaults, k)):
            want = getattr(defaults, k)
            if isinstance(want, bool) != isinstance(v, bool):
                raise JobError(f"{where}.{k} has a value of the wrong kind.")
            if isinstance(want, (int, float)) and not isinstance(v, (int, float)):
                raise JobError(f"{where}.{k} must be a number.")
            if isinstance(v, float) and not math.isfinite(v):
                raise JobError(f"{where}.{k} must be a normal number.")
            if isinstance(want, int) and not isinstance(want, bool):
                if v != int(v):
                    raise JobError(f"{where}.{k} must be a whole number.")
                v = int(v)  # 16.0 would reach printer.cfg as "16.0", which Klipper refuses
        values[k] = v
    return cls(**values)


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


BUILTIN_PROFILES = {
    "tenth-octopus": {"name": "Tenth (BTT Octopus V1.1)"},
    "tenth-manta": {"name": "Tenth (BTT Manta M8P V1.1)", "board": "manta-m8p-v1.1"},
}


def builtin_profile(key: str = "tenth-octopus") -> MachineProfile:
    try:
        return MachineProfile(**BUILTIN_PROFILES[key])
    except KeyError:
        raise JobError(f"Unknown printer {key!r}. Available: {', '.join(BUILTIN_PROFILES)}.") from None
