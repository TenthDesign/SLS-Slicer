"""The "one install" story: which firmware each Tenth board runs, how the host checks it, and how it would flash it.

PLANS ONLY. Nothing here builds, downloads or flashes anything, and no step below has been tried on a board. Every
``FlashStep`` has ``tested=False``. The functions return data (and plain English) that the print service can show
the person and, once each step has been tried on the bench, carry out.

The boards:

- Motion board, BTT Octopus V1.1 (STM32F446): stock, unmodified Klipper MCU firmware. Klipper's own docs and BTT's
  give the build settings: STM32F446, 32 KiB bootloader, 12 MHz crystal, USB on PA11/PA12
  (https://www.klipper3d.org/Installation.html, config/generic-bigtreetech-octopus-v1.1.cfg in Klipper,
  https://github.com/bigtreetech/BIGTREETECH-OCTOPUS-V1.0/blob/master/Firmware/Klipper/README.md). Tenth's host
  checks the running firmware from its own data dictionary (``klipper_mcu.check_dictionary``): app, MCU,
  CLOCK_FREQ, every command format, and, on recent builds, the embedded kconfig. A build's ``out/klipper.dict``
  is the same JSON the board serves, so a host that ships a build can also compare SHA-256 for "exactly my build".
- Scan board, Teensy 4.1: Tenth's own firmware in ``firmware/scan`` (MIT), built with the Teensy toolchain
  (Teensyduino / arduino-cli / PlatformIO "teensy41"). The host checks it by the SCAN dictionary hash
  (``commands.SCAN_SHA256`` / ``SCAN_CRC32``). The scan firmware has no identify reply yet (open item in
  commands.py), so that check can't run on a board until the reply exists.

Flashing routes (from Klipper's docs; not tried here):

- Octopus, first time: the factory BTT bootloader flashes ``firmware.bin`` from a FAT32 microSD card at power-on
  (Klipper SDCard_Updates.html; BTT README; https://docs.vorondesign.com/build/software/octopus_klipper.html).
  This is the one hands-on step: the card goes into the board once.
- Octopus, later updates with stock Klipper running: Klipper reboots to a bootloader when its USB serial port is
  opened at 1200 baud and DTR is pulsed; with no Katapult installed, an STM32F4 falls back to the ROM DFU
  bootloader (https://www.klipper3d.org/Bootloader_Entry.html). Then ``dfu-util`` writes the image at 0x08008000,
  past the 32 KiB BTT bootloader. Klipper's docs warn that some Octopus boards drive heaters while in DFU or the
  bootloader, so every route here starts by cutting heater power.
- Teensy 4.1: ``teensy_loader_cli --mcu=TEENSY41 -w -v [-s] file.hex`` (https://www.pjrc.com/teensy/loader_cli.html).
  ``-s`` asks running Teensyduino USB-serial firmware to reboot itself into the loader; otherwise the person
  presses the Teensy's program button once.

Licences: Klipper's firmware is GPLv3. Tenth uses it unmodified, as a separate program on a separate chip, and
talks to it over its documented protocol; Tenth's MIT code copies none of it. If Tenth's host package ships a
Klipper binary, the GPLv3 applies to that binary: ship Klipper's licence and say exactly which Klipper source
(tag or commit) it was built from, so anyone can rebuild it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

from .commands import SCAN_CRC32, SCAN_SHA256
from .klipper_mcu import KlipperDictionary, check_dictionary, layout_from_profile

__all__ = [
    "IMAGES",
    "MOTION_FIRMWARE",
    "SCAN_FIRMWARE",
    "BuildSetting",
    "FirmwareCheck",
    "FirmwareImage",
    "FlashPlan",
    "FlashStep",
    "check_motion_firmware",
    "check_scan_firmware",
    "expected_kconfig",
    "first_install_plan",
    "motion_flash_plan",
    "scan_flash_plan",
]


@dataclass(frozen=True)
class BuildSetting:
    """One ``make menuconfig`` choice and the kconfig line it saves (None if it is the menu's default)."""

    menu: str
    choice: str
    kconfig: str | None


@dataclass(frozen=True)
class FirmwareImage:
    board: str
    role: str  # "motion" or "scan"
    firmware: str
    license: str
    source: str
    file_name: str
    build: tuple[BuildSetting, ...]
    build_steps: tuple[str, ...]
    check: str
    notes: tuple[str, ...] = ()
    dictionary_sha256: str | None = None  # SHA-256 of the build's data dictionary, when the host ships a build


MOTION_FIRMWARE = FirmwareImage(
    board="BTT Octopus V1.1 (STM32F446)",
    role="motion",
    firmware="Klipper MCU firmware, stock and unmodified",
    license="GNU GPLv3 (Klipper). Used as a separate program; Tenth's code doesn't copy it.",
    source="https://github.com/Klipper3d/klipper (pin a release tag, e.g. v0.14.0, and record the commit)",
    file_name="klipper.bin (named firmware.bin on the SD card)",
    build=(
        BuildSetting("Enable extra low-level configuration options", "yes", "CONFIG_LOW_LEVEL_OPTIONS=y"),
        BuildSetting("Micro-controller Architecture", "STMicroelectronics STM32", "CONFIG_MACH_STM32=y"),
        BuildSetting("Processor model", "STM32F446", "CONFIG_MACH_STM32F446=y"),
        BuildSetting("Bootloader offset", "32KiB bootloader", None),  # the first, default choice for an F446
        BuildSetting("Clock Reference", "12 MHz crystal", "CONFIG_STM32_CLOCK_REF_12M=y"),
        BuildSetting("Communication interface", "USB (on PA11/PA12)", None),  # default choice
    ),
    build_steps=(
        "On a computer with Klipper's source (any Linux machine; this is not a Klipper host install): "
        "git clone https://github.com/Klipper3d/klipper and check out the pinned tag.",
        "make menuconfig, and pick the settings listed in 'build' (the saved config can be kept with the host "
        "package and reused with 'make olddefconfig').",
        "make. The image is out/klipper.bin; out/klipper.dict is its data dictionary (keep its SHA-256).",
    ),
    check=(
        "On connect the host reads the board's data dictionary and checks app == Klipper, MCU == stm32f446xx, "
        "CLOCK_FREQ == 180000000, every command format the host uses, the pins, and the kconfig build settings. "
        "If the host ships a build, the dictionary's SHA-256 says whether it is exactly that build."
    ),
    notes=(
        "Never use the Octopus V1.1 settings on an Octopus Pro: a heater could switch on by itself (Klipper's "
        "example config warns about this).",
        "The TMC2209 drivers only answer over UART with motor power (12-24 V) on; the host checks this at connect.",
    ),
)

SCAN_FIRMWARE = FirmwareImage(
    board="Teensy 4.1 (i.MX RT1062)",
    role="scan",
    firmware="Tenth scan firmware (firmware/scan in this repository)",
    license="MIT (Tenth)",
    source="firmware/scan: teensy_main.cpp with scan_core.c, scan_proto.c, scan_link.c, scan_board.c",
    file_name="tenth_scan.hex",
    build=(
        BuildSetting("Board", "Teensy 4.1", None),
        BuildSetting("USB Type", "Serial", None),
        BuildSetting("CPU Speed", "600 MHz (default)", None),
    ),
    build_steps=(
        "Put teensy_main.cpp and scan_core.c, scan_proto.c, scan_link.c, scan_board.c and their headers in one "
        "sketch folder (not host_harness.c or host_sim.c, which are for the PC).",
        "Build with Teensyduino 1.59 or later, or arduino-cli compile --fqbn teensy:avr:teensy41, or PlatformIO "
        "board teensy41. The result is a .hex file.",
    ),
    check=(
        "The board's identify reply must report the SCAN dictionary hash (commands.SCAN_CRC32 / SCAN_SHA256). "
        "The reply message isn't defined yet (open item in commands.py), so this check is planned, not working."
    ),
    notes=("teensy_main.cpp has never been compiled for a Teensy; see firmware/scan/README.md, 'Bring-up'.",),
)

IMAGES = {"motion": MOTION_FIRMWARE, "scan": SCAN_FIRMWARE}


# ---------------------------------------------------------------------------------------------------------------------
# Checking what a board runs


@dataclass
class FirmwareCheck:
    """``ok``: the host can work with what runs now. ``needs_flash``: it can't, and the plan should be offered.
    ``exact``: it is exactly the build the host ships (only known when the host ships one)."""

    role: str
    ok: bool
    needs_flash: bool
    exact: bool | None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    version: str = ""


def check_motion_firmware(
    dictionary: KlipperDictionary | Mapping | bytes,
    *,
    machine=None,
    shipped_sha256: str | None = MOTION_FIRMWARE.dictionary_sha256,
) -> FirmwareCheck:
    """Check the Octopus's running firmware from its data dictionary (a KlipperDictionary, the parsed JSON, or the
    raw JSON bytes). Uses the same checks the connection does, for Tenth's default layout (or ``machine``'s)."""
    if isinstance(dictionary, KlipperDictionary):
        kd = dictionary
    elif isinstance(dictionary, bytes | bytearray):
        kd = KlipperDictionary.from_json(bytes(dictionary))
    else:
        kd = KlipperDictionary(dictionary)
    layout = layout_from_profile(machine)
    rep = check_dictionary(kd, layout.features() | {"tmc"}, layout.pins_used())
    exact = None if shipped_sha256 is None else hashlib.sha256(kd.raw_json).hexdigest() == shipped_sha256
    chk = FirmwareCheck("motion", rep.ok, not rep.ok, exact, list(rep.problems), list(rep.warnings), kd.version)
    if rep.ok and exact is False:
        chk.warnings.append("the board runs a different Klipper build than the one Tenth ships; it is compatible")
    return chk


def check_scan_firmware(reported: str | int | None) -> FirmwareCheck:
    """Check the Teensy's firmware by the dictionary hash it reports: the hex SHA-256 or the u32 CRC-32 of
    ``commands.SCAN``. None means the board didn't report one (today's firmware can't yet)."""
    if reported is None:
        return FirmwareCheck(
            "scan", False, False, None, ["the scan board didn't report a dictionary hash (no identify reply yet)"]
        )
    if isinstance(reported, int):
        good = reported == SCAN_CRC32
    else:
        good = reported.strip().lower() == SCAN_SHA256
    if good:
        return FirmwareCheck("scan", True, False, True)
    return FirmwareCheck(
        "scan", False, True, False, ["the scan board runs firmware built from a different message list: flash it"]
    )


# ---------------------------------------------------------------------------------------------------------------------
# Flash plans


@dataclass(frozen=True)
class FlashStep:
    number: int
    who: str  # "host" (Tenth's software would do it) or "person"
    text: str
    command: tuple[str, ...] | None = None  # what the host would run; never run by this module
    warning: str = ""
    tested: bool = False  # no step has been tried on a board


@dataclass(frozen=True)
class FlashPlan:
    board: str
    method: str
    reason: str
    steps: tuple[FlashStep, ...]
    warnings: tuple[str, ...] = ()
    tested: bool = False

    def person_steps(self) -> list[FlashStep]:
        return [s for s in self.steps if s.who == "person"]

    def text(self) -> str:
        """Numbered plain English, the way the app would show it."""
        lines = [f"{self.board}: {self.method} ({self.reason}). NOT TESTED ON HARDWARE."]
        lines += [f"Warning: {w}" for w in self.warnings]
        for s in self.steps:
            who = "You" if s.who == "person" else "Tenth"
            lines.append(f"{s.number}. {who}: {s.text}" + (f" (Warning: {s.warning})" if s.warning else ""))
        return "\n".join(lines)


def _steps(*items: tuple) -> tuple[FlashStep, ...]:
    return tuple(FlashStep(i, *item) for i, item in enumerate(items, start=1))


HEAT_WARNING = (
    "Some Octopus boards switch heaters and fans on while the bootloader or DFU runs, before Klipper sets them up. "
    "Heater power must be cut first."
)
OCTOPUS_USB_ID = "usb-Klipper_stm32f446xx"  # how stock Klipper names its USB serial device
DFU_ID = "0483:df11"  # STM32 ROM DFU bootloader
APP_ADDRESS = "0x08008000"  # past the 32 KiB BTT bootloader


def motion_flash_plan(method: str = "sd_card", reason: str | None = None) -> FlashPlan:
    """Steps to put Klipper's firmware on the Octopus. ``method``: "sd_card" (first time, factory bootloader),
    "dfu_usb" (later, hands-free while Klipper runs) or "sd_over_usb" (Klipper's flash-sdcard route; not built)."""
    board = MOTION_FIRMWARE.board
    reason = reason or ("first install" if method == "sd_card" else "update")
    off = ("person", "Turn the printer off and switch off (or unplug) the heater power supply.", None, HEAT_WARNING)
    check = (
        "host",
        f"Find the board's USB serial port (/dev/serial/by-id/{OCTOPUS_USB_ID}_*), connect, read its data "
        "dictionary and run the firmware check. Nothing moves or heats until it passes.",
        ("tenth", "board-check", "motion"),
    )
    if method == "sd_card":
        steps = _steps(
            off,
            ("person", "Put a microSD card (FAT32, not exFAT) in the Raspberry Pi's card reader.", None),
            (
                "host",
                "Copy the Klipper image Tenth ships onto the card's top folder as firmware.bin. The bootloader only "
                "looks for that exact name.",
                ("cp", "klipper-octopus-f446.bin", "<card>/firmware.bin"),
            ),
            ("person", "Move the card to the Octopus's microSD slot, then turn the printer on. Wait 10 seconds.", None),
            check,
            (
                "host",
                "Read the card back if it is moved to the Pi again: the bootloader usually renames the file "
                "(Klipper's SD card docs expect firmware.cur). Optional.",
                None,
            ),
            ("person", "Turn heater power back on only after Tenth says the board passed.", None),
        )
        return FlashPlan(board, "SD card", reason, steps, (HEAT_WARNING,))
    if method == "dfu_usb":
        steps = _steps(
            (
                "host",
                "Stop the print service's link to the motion board and send emergency_stop, so every output goes "
                "to its off value.",
                None,
            ),
            off,
            (
                "host",
                "Ask Klipper for its bootloader: open the board's USB serial port at 1200 baud and pulse DTR. With no "
                "Katapult installed, an STM32F4 restarts into its ROM DFU bootloader.",
                ("tenth", "request-bootloader", f"/dev/serial/by-id/{OCTOPUS_USB_ID}_*"),
            ),
            ("host", f"Wait up to 10 s for the DFU device {DFU_ID} to appear.", ("lsusb", "-d", DFU_ID)),
            (
                "host",
                f"Write the image at {APP_ADDRESS} so the BTT bootloader stays, then let the board start it.",
                ("dfu-util", "-d", DFU_ID, "-a", "0", "-s", f"{APP_ADDRESS}:leave", "-D", "klipper-octopus-f446.bin"),
                "Writing at 0x08000000 would erase the SD card bootloader.",
            ),
            check,
            ("person", "Turn heater power back on only after Tenth says the board passed.", None),
        )
        return FlashPlan(board, "USB (DFU)", reason, steps, (HEAT_WARNING,))
    if method == "sd_over_usb":
        steps = _steps(
            ("host", "Stop the print service's link to the motion board.", None),
            (
                "host",
                "Through the running Klipper firmware, drive the board's own SD card slot over software SPI (MISO "
                "PC8, MOSI PD2, SCK PC12, CS PC11, per Klipper's board_defs for btt-octopus-f446-v1) and write "
                "firmware.bin. Tenth's host doesn't have this yet; Klipper's scripts/flash-sdcard.sh does it.",
                None,
            ),
            off,
            ("person", "Turn the printer fully off and on again (the SD card must reset to leave SPI mode).", None),
            check,
        )
        return FlashPlan(board, "SD card over USB", reason, steps, (HEAT_WARNING, "Not built in Tenth's host yet."))
    raise ValueError(f"unknown flash method {method!r}: use sd_card, dfu_usb or sd_over_usb")


def scan_flash_plan(reason: str = "first install", soft_reboot: bool = False) -> FlashPlan:
    """Steps to put Tenth's scan firmware on the Teensy 4.1. ``soft_reboot``: the board already runs Tenth's
    firmware with USB serial, so ``-s`` can start the loader without the button."""
    loader = ["teensy_loader_cli", "--mcu=TEENSY41", "-w", "-v"]
    if soft_reboot:
        loader.append("-s")
    steps = _steps(
        (
            "host",
            "Open the motion board's permit output so the laser supply relay drops, and check the safety chain "
            "reads open.",
            ("tenth", "permit", "off"),
        ),
        ("person", "Turn the laser key switch off.", None, "The laser must have no power while its board restarts."),
        *(
            ()
            if soft_reboot
            else (("person", "Press the white program button on the Teensy once when Tenth asks.", None),)
        ),
        (
            "host",
            "Load tenth_scan.hex with PJRC's command-line loader; it waits for the Teensy and restarts it when done.",
            (*loader, "tenth_scan.hex"),
        ),
        (
            "host",
            "Connect and compare the board's dictionary hash with commands.SCAN_CRC32 (planned: needs the identify "
            "reply).",
            ("tenth", "board-check", "scan"),
        ),
    )
    return FlashPlan(SCAN_FIRMWARE.board, "USB (teensy_loader_cli)", reason, steps)


def first_install_plan() -> list[FlashPlan]:
    """Both boards, first time. After this the person flashes nothing by hand: Tenth checks both boards at every
    connect and offers the USB routes for updates."""
    return [motion_flash_plan("sd_card"), scan_flash_plan()]


def expected_kconfig() -> dict[str, str]:
    """The kconfig lines a correct Octopus build saves (defaults are left out by Klipper's savedefconfig)."""
    out = {}
    for s in MOTION_FIRMWARE.build:
        if s.kconfig:
            key, _, value = s.kconfig.partition("=")
            out[key] = value
    return out
