"""The neutral print job: what every layer does, in mm, W and mm/s. No pins, no G-code."""

from __future__ import annotations
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field

import numpy as np

from ..layers import Layer
from . import klipper
from .boards import BOARDS
from .lasers import LASER_WRITERS
from .profile import JobError, MachineProfile

MANIFEST = "job.json"
FORMAT = "tenth-job"


@dataclass
class Run:
    """The laser jumps to the first point, then marks to each of the others."""

    points: np.ndarray  # (N, 2) mm from the middle of the plate
    power: float  # W
    speed: float  # mm/s
    jump: float  # mm/s


@dataclass
class Scan:
    number: int  # 1, 2, 3... with no gaps: the laser controller counts these
    z: float  # mm, height in the parts
    runs: list[Run]
    seconds: float


@dataclass
class Recoat:
    number: int  # every layer of powder, from 1
    build_down: float  # mm the build bed is below the deck, in total
    feed_up: float  # mm the feed bed has risen, in total
    scan: Scan | None  # None = powder only


@dataclass
class PrintJob:
    id: str
    name: str
    layer: float
    feed_layer: float
    laser_on: bool
    recoats: list[Recoat] = field(default_factory=list)

    @property
    def scans(self) -> list[Scan]:
        return [r.scan for r in self.recoats if r.scan is not None]


def make_job(
    layers: list[Layer], config, machine: MachineProfile, name: str = "build", laser_on: bool = False
) -> PrintJob:
    """Turn sliced layers into a job for `machine`, or raise JobError if it can't print them."""
    machine.validate()
    if laser_on and not machine.laser.handshake:
        raise JobError(
            "The laser can only be switched on when Klipper waits for the laser controller (laser.handshake)."
        )
    t, p = config.layer_thickness, machine.process
    build_steps, feed_steps = machine.layer_steps(t)
    if not layers:
        raise JobError("There are no layers to print.")
    by_number: dict[int, Layer] = {}
    for layer in layers:
        i = round(layer.z / t)
        if i < 1 or abs(i * t - layer.z) > 1e-6 or i in by_number:
            raise JobError("The layers aren't evenly spaced. Slice again.")
        by_number[i] = layer
    top = max(by_number)
    count = p.base_layers + top + p.cover_layers
    down, up = machine.build.full_step * build_steps, machine.feed.full_step * feed_steps
    if count * down > p.build_level + 1e-6:
        raise JobError(
            f"The build needs {count * down:.1f} mm of bed travel and the printer has {p.build_level:g} mm "
            f"({p.base_layers} base and {p.cover_layers} cover layers included)."
        )
    room = machine.feed.travel - p.feed_start
    if count * up > room + 1e-6:
        raise JobError(
            f"One full feed bin isn't enough powder: the build has {count} layers and the bin gives {int(room / up)} "
            f"(about {int(room / up) * down:.0f} mm). Make the build lower, or use a smaller feed_ratio."
        )
    recoats, number = [], 0
    for n in range(1, count + 1):
        layer = by_number.get(n - p.base_layers)
        scan = None
        if layer is not None and (runs := _runs(layer, config, machine)):
            number += 1
            scan = Scan(number, layer.z, runs, _seconds(runs, machine.laser))
        recoats.append(Recoat(n, n * down, n * up, scan))
    digest = hashlib.sha256()
    for r in recoats:
        digest.update(repr((r.number, round(r.build_down, 6), round(r.feed_up, 6))).encode())
        for run in r.scan.runs if r.scan else ():
            digest.update(np.round(run.points, 4).tobytes() + repr((run.power, run.speed, run.jump)).encode())
    digest.update(repr(laser_on).encode())
    return PrintJob(digest.hexdigest()[:12], _plain(name), down, up, bool(laser_on), recoats)


def _runs(layer: Layer, config, machine: MachineProfile) -> list[Run]:
    laser = config.laser_settings()
    runs = []
    for c in layer.contours:
        q = c.params or laser.contour
        if len(c.points) > 1:
            runs.append((c.points, q))
    for h in layer.hatches:
        q = h.params or laser.hatch
        runs += [(s, q) for s in np.asarray(h.segments, dtype=float).reshape(-1, 2, 2)]
    out, m = [], machine.laser
    if laser.jump_speed > m.max_speed:
        raise JobError(f"The jump speed is {laser.jump_speed:g} mm/s and this printer's limit is {m.max_speed:g}.")
    for points, q in runs:
        if q.power > m.max_power:
            raise JobError(f"The laser power is {q.power:g} W and this printer's laser gives {m.max_power:g} W.")
        if q.speed > m.max_speed:
            raise JobError(f"The laser speed is {q.speed:g} mm/s and this printer's limit is {m.max_speed:g}.")
        xy = np.asarray(points, dtype=float)  # the slicer's 0, 0 is already the middle of the plate
        if not np.isfinite(xy).all() or np.abs(xy).max() > m.field / 2 + 1e-6:
            raise JobError("A part reaches outside the area the laser can scan. Arrange the parts again.")
        if m.swap_xy:
            xy = xy[:, ::-1]
        out.append(Run(xy * [-1 if m.flip_x else 1, -1 if m.flip_y else 1], q.power, q.speed, laser.jump_speed))
    return out


def _seconds(runs: list[Run], laser) -> float:
    """Jumps and marks, plus the controller's waits: one jump, laser on and laser off per run, and a corner per bend."""
    total, at = 0.0, np.zeros(2)
    per_run = (laser.jump_delay + laser.laser_on_delay + laser.laser_off_delay) / 1e6
    for r in runs:
        total += float(np.hypot(*(r.points[0] - at))) / r.jump
        total += float(np.hypot(*np.diff(r.points, axis=0).T).sum()) / r.speed
        total += per_run + laser.corner_delay / 1e6 * max(0, len(r.points) - 2)
        at = r.points[-1]
    return total


def _plain(name: str) -> str:
    """Safe inside a G-code line: letters, digits and a few marks only."""
    return "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "_" for c in name)[:60] or "build"


def write_job(job: PrintJob, machine: MachineProfile, folder: str) -> str:
    """Write the job to `folder`, which must not exist yet (or be empty). Returns the folder.

    Written next to it first and then renamed, so a failure never leaves half a job behind.
    """
    folder = os.path.abspath(folder)
    if os.path.exists(folder) and (not os.path.isdir(folder) or os.listdir(folder)):
        raise JobError(f"{folder} already exists. Pick a new name.")
    tmp = os.path.join(os.path.dirname(folder), f".{os.path.basename(folder)}.{os.getpid()}.tmp")
    os.mkdir(tmp)
    try:
        os.mkdir(os.path.join(tmp, "laser"))
        laser_files = LASER_WRITERS[machine.laser.writer]().write(job, os.path.join(tmp, "laser"), machine.laser)
        texts = {
            "motion.gcode": klipper.motion_gcode(job, machine),
            "printer.cfg": klipper.printer_cfg(machine),
            "README.txt": _readme(job, machine),
        }
        for name, text in texts.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        machine.save(os.path.join(tmp, "machine.json"))
        manifest = {
            "format": FORMAT,
            "version": 1,
            "id": job.id,
            "name": job.name,
            "machine": machine.name,
            "laser_on": job.laser_on,
            "laser_format": machine.laser.writer,
            "layer_mm": round(job.layer, 6),
            "feed_mm": round(job.feed_layer, 6),
            "powder_layers": len(job.recoats),
            "laser_layers": len(job.scans),
            "laser_seconds": round(sum(s.seconds for s in job.scans), 1),
            "files": {
                n: _sha256(os.path.join(tmp, *n.split("/")))
                for n in ["motion.gcode", "printer.cfg", "machine.json", *(f"laser/{x}" for x in laser_files)]
            },
        }
        with open(os.path.join(tmp, MANIFEST), "w", encoding="utf-8", newline="\n") as f:
            json.dump(manifest, f, indent=2)
        if os.path.isdir(folder):
            os.rmdir(folder)  # empty, checked above
        os.replace(tmp, folder)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return folder


def _sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _readme(job: PrintJob, machine: MachineProfile) -> str:
    minutes = sum(s.seconds for s in job.scans) / 60
    laser = (
        "The laser is ON in this job. Doors shut, laser glasses on."
        if job.laser_on
        else "The laser is OFF in this job: the mirrors move, but every power is zero."
    )
    return f"""{job.name}: a print job for {machine.name}
{laser}

motion.gcode   motors, roller and heat, for Klipper. Works with any board in printer.cfg.
laser/         mirror and laser moves ({LASER_WRITERS[machine.laser.writer].label}).
printer.cfg    Klipper settings for {BOARDS[machine.board].name}. Set it up once; a job doesn't change it.
machine.json   the printer profile this was made with. Edit it and load it in Tenth Slicer to change the printer.
job.json       what is in the job, with checksums.

{len(job.recoats)} powder layers of {job.layer:g} mm, {len(job.scans)} of them scanned, about {minutes:.0f} min of scanning.

Use motion.gcode and laser/ from the same job: both carry the job number {job.id}.
printer.cfg has not run on a real printer. Go through TUNING.md stage 1 before the first print.
"""
