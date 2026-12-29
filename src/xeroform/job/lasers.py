"""Laser files. One small writer per kind of laser controller.

A writer gets the neutral job (positions in mm from the middle of the plate,
power in W, speed in mm/s) and writes files into a folder. To support another
controller, subclass LaserWriter and add it to LASER_WRITERS.
"""

from __future__ import annotations
import os
import zlib
from abc import ABC, abstractmethod

from .profile import JobError, Laser


class LaserWriter(ABC):
    label: str = ""

    @abstractmethod
    def write(self, job, folder: str, laser: Laser) -> list[str]:
        """Write `job.scans` to `folder`; return the names of the files made.
        If `job.laser_on` is False, every power in them must be zero."""
        raise NotImplementedError


class TenthWriter(LaserWriter):
    """The Tenth's own galvo controller (Teensy 4.1). Plain text, whole numbers,
    a checksum per layer. Described in docs/PRINTER_JOBS.md."""

    label = "Tenth galvo controller (Teensy)"

    def write(self, job, folder, laser):
        half = round(laser.field * 500)
        with open(os.path.join(folder, "job.tls"), "w", encoding="ascii", newline="\n") as f:
            f.write(
                f"TENTH-LASER 1\nJOB {job.id}\nLAYERS {len(job.scans)}\nFIELD {-half} {half}\n"
                f"LASER {'ON' if job.laser_on else 'OFF'}\n"
                f"DELAYS {laser.laser_on_delay} {laser.laser_off_delay} {laser.jump_delay} {laser.corner_delay}\n"
            )
            for scan in job.scans:
                lines, last = [], None
                for run in scan.runs:
                    settings = (_permille(run.power, laser) if job.laser_on else 0, round(run.speed), round(run.jump))
                    if settings != last:
                        lines.append("S {} {} {}".format(*settings))
                        last = settings
                    pts = [(round(x * 1000), round(y * 1000)) for x, y in run.points]
                    lines.append("J {} {}".format(*pts[0]))
                    lines += ["M {} {}".format(*p) for p in pts[1:]]
                body = "".join(line + "\n" for line in lines)
                f.write(f"LAYER {scan.number} {round(scan.z * 1000)} {len(lines)}\n{body}")
                f.write(f"END {scan.number} {zlib.crc32(body.encode('ascii')):08x}\n")
            f.write("DONE\n")
        return ["job.tls"]


class GcodeWriter(LaserWriter):
    """GRBL-style laser G-code, one file per layer: for a gantry laser, or a galvo
    (XY2-100) controller that takes G-code. S runs from 0 to 1000 = full power."""

    label = "G-code laser controller (GRBL style)"

    def write(self, job, folder, laser):
        names = []
        for scan in job.scans:
            name = f"layer_{scan.number:05d}.nc"
            out = [f"; job {job.id} layer {scan.number} of {len(job.scans)}, z {scan.z:.3f} mm"]
            out += [f"; laser {'ON' if job.laser_on else 'OFF: every S is 0'}", "G21", "G90", "M5", "M3 S0"]
            for run in scan.runs:
                s = _permille(run.power, laser) if job.laser_on else 0
                x, y = run.points[0]
                out.append(f"G0 X{x:.3f} Y{y:.3f} S0")
                x, y = run.points[1]
                out.append(f"G1 X{x:.3f} Y{y:.3f} F{run.speed * 60:.0f} S{s}")
                out += [f"G1 X{x:.3f} Y{y:.3f}" for x, y in run.points[2:]]
            out += ["M5", "G0 X0 Y0"]
            with open(os.path.join(folder, name), "w", encoding="ascii", newline="\n") as f:
                f.write("\n".join(out) + "\n")
            names.append(name)
        return names


def _permille(power: float, laser: Laser) -> int:
    if power > laser.max_power:
        raise JobError(f"{power:g} W is more than this printer's {laser.max_power:g} W laser.")
    return round(1000 * power / laser.max_power)


LASER_WRITERS = {"tenth": TenthWriter, "gcode": GcodeWriter}
