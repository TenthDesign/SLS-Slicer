"""Which pin does what on each Klipper board.

Every pin is copied from Klipper's own example for that board (config/, commit
57330fa, 2026-12-26); `source` names the file. Add a board by adding an entry:
nothing else in the slicer knows a pin name.
"""

from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class Motor:
    step: str
    dir: str
    enable: str
    uart: str


@dataclass(frozen=True)
class Board:
    name: str
    source: str
    firmware: str  # what to pick when compiling Klipper for it
    motors: tuple[Motor, ...]
    inputs: tuple[str, ...]  # switch and sensor inputs, in the order they are handed out
    gpio: tuple[str, ...]  # 3.3 V pins on the display header, for the laser controller and door lock
    heaters: dict[str, str]
    temps: dict[str, str]
    fans: tuple[str, ...]
    warning: str = ""


BOARDS = {
    "octopus-v1.1": Board(
        name="BTT Octopus V1.1",
        source="config/generic-bigtreetech-octopus-v1.1.cfg",
        firmware="STM32F446, 32KiB bootloader, 12MHz crystal (STM32F429: 32KiB bootloader, 8MHz crystal)",
        motors=(
            Motor("PF13", "PF12", "!PF14", "PC4"),
            Motor("PG0", "PG1", "!PF15", "PD11"),
            Motor("PF11", "PG3", "!PG5", "PC6"),
            Motor("PG4", "PC1", "!PA0", "PC7"),
        ),
        inputs=("PG6", "PG9", "PG10", "PG11", "PG12", "PG13", "PG14", "PG15"),
        gpio=("PE8", "PE7", "PE9"),  # EXP1_1, EXP1_2, EXP1_3
        heaters={"HE0": "PA2", "HE1": "PA3", "HE2": "PB10", "HE3": "PB11", "BED": "PA1"},
        temps={"T0": "PF4", "T1": "PF5", "T2": "PF6", "T3": "PF7", "TB": "PF3"},
        fans=("PA8", "PE5", "PD12", "PD13", "PD14", "PD15"),
        warning="Never use this file on an Octopus Pro V1.1: a heater could switch on by itself.",
    ),
    "manta-m8p-v1.1": Board(
        name="BTT Manta M8P V1.1",
        source="config/generic-bigtreetech-manta-m8p-v1.1.cfg",
        firmware="STM32G0B1, 8KiB bootloader, 8 MHz crystal, USB on PA11/PA12",
        motors=(
            Motor("PE2", "PB4", "!PC11", "PC10"),
            Motor("PF12", "PF11", "!PB3", "PF13"),
            Motor("PD7", "PD6", "!PF10", "PF9"),
            Motor("PD3", "PD2", "!PD5", "PD4"),
        ),
        inputs=("PF3", "PF4", "PF5", "PC0", "PC1", "PC2", "PE13"),  # the last is EXP1_5
        gpio=("PE9", "PE10", "PE11"),  # EXP1_1, EXP1_2, EXP1_3
        heaters={"HE0": "PE3", "HE1": "PB5", "HE2": "PB6", "HE3": "PE1", "BED": "PB7"},
        temps={"T0": "PA1", "T1": "PA2", "T2": "PA3", "T3": "PA4", "TB": "PA0"},
        fans=("PE6", "PE0", "PC12", "PE5", "PE4"),
    ),
}
