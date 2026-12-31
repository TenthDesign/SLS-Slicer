"""Tenth machine backend: one job file in, two boards driven, no Klipper, Moonraker or macros in between.

Simulated only. Nothing in this package has run on a Raspberry Pi, an Octopus board, a Teensy, a motor, a heater,
a mirror or a laser. The tests drive all of it against ``sim.Simulator``.

What runs where
---------------

    Tenth Slicer (your computer)
        slices, then bundle.write_bundle()  ->  one file: name.tenthjob
                                                (manifest + SHA-256s, machine.json, process.json, layers/00001.vec ...)
    Raspberry Pi in the printer: service.PrintService
        bundle.Bundle.open + check_against   refuse a damaged file or a job for another printer
        motion.*                             beds and recoater: trapezoids -> step times -> queue_step
        thermal.*                            PID per heater, verify_heater, warm-up and cooldown plans
        galvo.*                              plate mm -> mirror codes and laser delays -> timed segments
        safety.Supervisor                    the rule table checked before every step
        protocol.Link + commands.MOTION/SCAN framed, checked, acknowledged messages to each board
            |  USB                                      |  USB
    Octopus V1.1 (STM32F446), motion firmware       Teensy 4.1, scan firmware (firmware/scan/)
        replays queue_step, homes on switches            plays segments at 100 kHz: mirrors + laser power
        heater PWM with max_duration, ADC windows        arm / bed-ready / interlock gates, watchdog, dwell guard
        bed-ready wire (only when parked and still)      reference model: scanmcu.ScanController
        reference model: sim.SimMotionMCU (no firmware yet)
            |                                               |
        beds, recoater, heaters, switches  ---- bed-ready wire ---->  laser enable
    Hardware chain (safety.HardwareChain): e-stop, key, doors, latch, relays: cuts laser power whatever software does

One file is uploaded; the boards never see it. The Pi splits it into per-board streams at print time and streams each
scanned layer to the Teensy while the previous recoat runs.

Run it: ``python -m xeroform.machine demo`` or ``python -m xeroform.machine simulate JOB.tenthjob``.
"""

from .bundle import Bundle, BundleError, write_bundle
from .commands import MOTION, MOTION_HZ, SCAN, SCAN_TICK_HZ
from .safety import FaultInjector, FaultKind, Injection, Supervisor
from .service import BoardMap, PrintService, Progress, ServiceConfig, ServiceEvent
from .sim import LinkConfig, Operator, Simulator, WorldConfig, demo_job, run_print

__all__ = [
    "MOTION",
    "MOTION_HZ",
    "SCAN",
    "SCAN_TICK_HZ",
    "BoardMap",
    "Bundle",
    "BundleError",
    "FaultInjector",
    "FaultKind",
    "Injection",
    "LinkConfig",
    "Operator",
    "PrintService",
    "Progress",
    "ServiceConfig",
    "ServiceEvent",
    "Simulator",
    "Supervisor",
    "WorldConfig",
    "demo_job",
    "run_print",
    "write_bundle",
]
