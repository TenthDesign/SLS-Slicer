"""The two board dictionaries: MOTION (BTT Octopus, STM32F446) and SCAN (Teensy 4.1 galvo + laser board).

Each is the full list of messages one board understands or sends, with ids handed out in list order from 1 across
both directions (one id space per board, as in Klipper's data dictionary, so a payload decodes by id alone).
Host->board commands come first, then board->host responses. Changing, adding or reordering a message changes the
ids and the hash, so the firmware must be rebuilt from the same list.

Firmware check: ``MOTION_DESCRIPTION`` / ``SCAN_DESCRIPTION`` are JSON-able data dictionaries and
``MOTION_SHA256`` / ``SCAN_SHA256`` (and the ``*_CRC32`` forms, which fit a u32 field) hash them. A board built from
the same list reports the same hash. How a board reports it is not in this message list yet (there is no
``identify_response``); that is an open item for the service.

All clocks are absolute u32 board ticks. The 32-bit wrap (about 23.9 s on the motion board at 180 MHz, about
11.9 h on the scan board at 100 kHz) is NOT handled by the simulator; real use needs the host to widen clocks the way
Klipper does (https://www.klipper3d.org/Code_Overview.html: append the high bits of the last clock seen, valid while
no message is more than 2**31 ticks away). Nothing here has run on hardware.
"""

from __future__ import annotations

from enum import IntEnum

from .protocol import Command, Dictionary

__all__ = [
    "MOTION",
    "MOTION_CRC32",
    "MOTION_DESCRIPTION",
    "MOTION_HZ",
    "MOTION_SHA256",
    "SCAN",
    "SCAN_CRC32",
    "SCAN_DESCRIPTION",
    "SCAN_SHA256",
    "SCAN_TICK_HZ",
    "LayerState",
    "SegKind",
    "build_dictionary",
]

MOTION_HZ = 180_000_000  # Octopus V1.1 STM32F446 timer clock (spec)
SCAN_TICK_HZ = 100_000  # Teensy command clock == galvo sample clock, XY2-100 rate (spec)


class SegKind(IntEnum):
    """``seg.kind`` values."""

    JUMP = 0  # move with the laser off
    MARK = 1  # move with the laser at ``power``
    DWELL = 2  # hold position, laser off


class LayerState(IntEnum):
    """``layer_state.state`` values."""

    EMPTY = 0
    LOADING = 1
    LOADED = 2
    RUNNING = 3
    PAUSED = 4
    DONE = 5
    ABORTED = 6


Spec = tuple[str, tuple[tuple[str, str], ...]]

_MOTION_HOST: list[Spec] = [
    ("identify", ()),
    ("get_clock", ()),
    ("heartbeat", (("clock", "u32"),)),
    ("emergency_stop", ()),
    ("config_stepper", (("oid", "u8"), ("invert_dir", "u8"))),
    ("set_next_step_dir", (("oid", "u8"), ("dir", "u8"))),
    ("reset_step_clock", (("oid", "u8"), ("clock", "u32"))),
    ("queue_step", (("oid", "u8"), ("interval", "u32"), ("count", "u16"), ("add", "i16"))),
    (
        "endstop_home",
        (
            ("oid", "u8"),
            ("stepper_oid", "u8"),
            ("clock", "u32"),
            ("sample_ticks", "u32"),
            ("sample_count", "u8"),  # 0 = stop homing
            ("pin_value", "u8"),
        ),
    ),
    ("config_pwm", (("oid", "u8"), ("max_duration", "u32"), ("shutdown_value", "u16"))),
    ("set_pwm", (("oid", "u8"), ("clock", "u32"), ("value", "u16"))),  # value 0..65535
    (
        "config_analog_in",
        (
            ("oid", "u8"),
            ("sample_ticks", "u32"),
            ("min_value", "u16"),
            ("max_value", "u16"),
            ("range_check_count", "u8"),
        ),
    ),
    ("config_digital_out", (("oid", "u8"), ("value", "u8"))),
    ("set_digital_out", (("oid", "u8"), ("clock", "u32"), ("value", "u8"))),
    ("query_stepper", (("oid", "u8"),)),
]

_MOTION_MCU: list[Spec] = [
    ("clock", (("clock", "u32"),)),
    ("endstop_state", (("oid", "u8"), ("triggered", "u8"), ("clock", "u32"))),
    ("analog_in_state", (("oid", "u8"), ("clock", "u32"), ("value", "u16"))),
    ("stepper_position", (("oid", "u8"), ("pos", "i32"))),
    ("shutdown", (("clock", "u32"), ("reason", "u8"))),
    ("moves_done", (("clock", "u32"),)),  # step queue drained
]

_SCAN_HOST: list[Spec] = [
    ("identify", ()),
    ("get_clock", ()),
    ("heartbeat", (("clock", "u32"),)),
    ("emergency_stop", ()),
    (
        "scan_config",
        (("max_power", "u16"), ("watchdog_ticks", "u32"), ("dwell_limit_ticks", "u32"), ("dwell_move", "u16")),
    ),
    ("layer_begin", (("layer", "u32"), ("segments", "u32"), ("crc", "u32"))),
    ("seg", (("kind", "u8"), ("x", "u16"), ("y", "u16"), ("ticks", "u32"), ("power", "u16"))),
    ("layer_commit", (("layer", "u32"),)),
    ("arm", (("layer", "u32"),)),
    ("disarm", ()),
    ("layer_start", (("layer", "u32"), ("clock", "u32"))),
    ("abort", ()),
]

_SCAN_MCU: list[Spec] = [
    ("clock", (("clock", "u32"),)),
    ("layer_state", (("layer", "u32"), ("state", "u8"), ("done", "u32"))),
    ("fault", (("code", "u8"), ("clock", "u32"))),
]


def build_dictionary(name: str, host: list[Spec], mcu: list[Spec], **kwargs) -> Dictionary:
    """Number ``host`` then ``mcu`` messages from 1 in order and make a Dictionary."""
    cmds = [Command(i, n, p, "host") for i, (n, p) in enumerate(host, start=1)]
    cmds += [Command(i, n, p, "mcu") for i, (n, p) in enumerate(mcu, start=len(host) + 1)]
    return Dictionary(cmds, name=name, **kwargs)


MOTION = build_dictionary(
    "motion",
    _MOTION_HOST,
    _MOTION_MCU,
    constants={"CLOCK_FREQ": MOTION_HZ, "MCU": "stm32f446"},
)
SCAN = build_dictionary(
    "scan",
    _SCAN_HOST,
    _SCAN_MCU,
    constants={"CLOCK_FREQ": SCAN_TICK_HZ, "MCU": "imxrt1062"},
    enumerations={
        "seg_kind": {k.name: int(k) for k in SegKind},
        "layer_state": {s.name: int(s) for s in LayerState},
    },
)

MOTION_DESCRIPTION = MOTION.describe()
SCAN_DESCRIPTION = SCAN.describe()
MOTION_SHA256 = MOTION.sha256()
SCAN_SHA256 = SCAN.sha256()
MOTION_CRC32 = MOTION.crc32()
SCAN_CRC32 = SCAN.crc32()
