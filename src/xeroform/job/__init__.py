"""Printer jobs: one neutral build, written out for whichever boards a printer has.

    slice result + MachineProfile -> PrintJob -> motion.gcode   (motors, roller, heat: Klipper)
                                              -> laser/...      (mirrors and laser: a LaserWriter)
                                              -> printer.cfg    (made from the profile)

Nothing here talks to hardware. Files are only written to a folder, and the
laser is written at zero power unless it is switched on for that export.
"""

from .build import PrintJob, make_job, write_job
from .lasers import LASER_WRITERS, LaserWriter
from .klipper import printer_cfg
from .profile import BUILTIN_PROFILES, JobError, MachineProfile, builtin_profile

__all__ = [
    "BUILTIN_PROFILES",
    "JobError",
    "LASER_WRITERS",
    "LaserWriter",
    "MachineProfile",
    "PrintJob",
    "builtin_profile",
    "make_job",
    "printer_cfg",
    "write_job",
]
