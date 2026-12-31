# The motion board: stock Klipper firmware, Tenth's own host

Dec 31, 2026

This replaces the "Klipper on the Pi" part of `how-the-app-runs-the-printer.md`. Nothing here has run on a real board. Every test runs against a Klipper data dictionary written by hand from Klipper's documentation and a small fake board written for the tests. The first real check is the Octopus on the bench.

## What runs where

| Where | What | Who wrote it |
|---|---|---|
| Octopus (STM32F446) | Klipper's MCU firmware, stock, flashed once | Klipper (GPLv3), unmodified |
| Teensy 4.1 | Tenth's scan firmware (`firmware/scan`) | Tenth (MIT) |
| Raspberry Pi | Tenth's print service, including `machine/klipper_mcu.py` | Tenth (MIT) |

Klipper is two programs. The small one runs on the board's chip: it only does what it's told, at the exact clock tick it's told. The big one, klippy, runs on the Pi and does the planning. Moonraker (a web API) and the `printer.cfg` macros sit on top of that.

Tenth keeps the small one and replaces the rest:

- **klippy** is replaced by Tenth's own planner (`motion.py`, `thermal.py`) and by `klipper_mcu.py`, which speaks the board's language.
- **Moonraker** is replaced by the print service itself. The app sends one `.tenthjob` file and the service runs it.
- **The printer.cfg macros** are replaced by the service's layer steps (build down, feed up, recoat, settle, scan).

So there is no Klipper install on the Pi, no `printer.cfg` and no macros. SLS4All's printer works the same way: its own host program talks straight to stock Klipper firmware.

## Why stock Klipper firmware on the Octopus

- It already runs the STM32F446, the TMC2209 drivers over UART, timed steps, endstop homing and heater outputs, and thousands of printers use it every day.
- It has two safety nets built in. Each thermistor gets a hard min/max window (`query_analog_in`), so if a reading leaves it a few times in a row the board shuts every output off on its own. Each heater and safety output gets a `max_duration`, so if the Pi stops talking the board shuts down too.
- Writing our own motor firmware would mean testing all of that again from scratch.

The board is flashed once by SD card (the factory BTT bootloader reads `firmware.bin` at power-on). After that the Pi can update it over USB. `firmware_images.py` holds both routes as step-by-step plans. None of them has been tried.

## How the Pi talks to it (`klipper_mcu.py`)

1. **Link.** Klipper's blocks: length, sequence number, messages, CRC, sync byte. The board acks every good block. Only Pi-to-board blocks are resent; replies from the board are never resent, so the Pi asks again if one goes missing. At the start the Pi doesn't know the board's sequence number, so it learns it from two empty test blocks before it sends anything real.
2. **Dictionary.** The board's firmware describes its own commands in a "data dictionary". The Pi reads it in 40-byte chunks (`identify`), unzips it, and from then on encodes every command from it.
3. **Checks.** Before anything is configured, the Pi checks the firmware: it says Klipper, it was built for the STM32F446, its clock is 180 MHz, every command format Tenth uses is there in a form Tenth knows, every pin exists and isn't reserved for USB, and the build settings (12 MHz crystal, 32 KiB bootloader). If anything is wrong it refuses and lists every problem. Nothing moves.
4. **Configuration.** One message per object: 4 steppers, 4 endstops (each with a "trsync", the trigger that stops its motor), 4 TMC2209 UARTs, 5 thermistors, 5 heater outputs, 4 motor-enable pins, bed_ready and permit. Pins come from `job/boards.py`, the same ones `printer.cfg` used. A CRC of the whole configuration lets the Pi tell, after a restart, whether the board still holds exactly these settings.
5. **Clock.** The board's clock wraps every 23.9 s, so the Pi keeps a 64-bit copy and fits the board's clock to its own once a second, drift included. A rate far from 180 MHz means the firmware was built for the wrong crystal, and the Pi refuses.
6. **Drivers.** Each TMC2209 gets spreadCycle, 16 microsteps, no interpolation, and hold current = run current. The Pi counts the writes the driver took (its IFCNT register) to make sure they landed. This needs motor power on.
7. **Running.** Tenth's own messages are turned into Klipper's:

| Tenth (MOTION) | Klipper command(s) |
|---|---|
| `queue_step`, `reset_step_clock`, `set_next_step_dir` | the same commands, Klipper's ids (direction flipped on the Pi if a motor is inverted) |
| `endstop_home` | `trsync_start`, `stepper_stop_on_trigger`, `trsync_set_timeout`, `endstop_home` |
| `set_pwm` (heaters) | `queue_digital_out` with software PWM, 0.1 s cycle (Klipper's heater default) |
| `set_digital_out` | `queue_digital_out` |
| `heartbeat` | `get_clock`, plus a fresh value for every output whose deadman is running |
| `query_stepper` | `stepper_get_position` |
| `emergency_stop` | `emergency_stop` |

Homing has its own deadman: while a bed is homing, the Pi must renew the trsync timeout every 75 ms or so, or the board stops the motor by itself within 0.25 s.

Klipper sends no "queue empty" message, so Tenth's `moves_done` is worked out on the Pi from the last step's clock.

## What could break

- **A Klipper update changes the dictionary.** It has already happened: a 2024 build sent one thermistor reading per message (`value`), and the current 0.14 build sends them in batches (`bytes_per_report`, `values`). The adapter knows both forms. The hardware PWM scale (`PWM_MAX`) is 32768 on current STM32 builds and 255 on some other chips, so the adapter reads it from the board instead of assuming it. A form it doesn't know stops the connection with a plain list of what changed. Pin the Klipper version Tenth ships, and test every new one on the bench first.
- **Flashing can turn heaters on.** Some Octopus boards drive heater outputs while the bootloader or DFU runs. Every flash plan starts with heater power off.
- **TMC drivers need motor power** to answer. Without it, connecting stops at the driver step.
- **Deadman timing.** Heaters must get a new duty within 3 s, and bed_ready and permit within 1 s. The service must send heartbeats more often than once a second.
- **Inputs.** Door, bin lever and safety-chain sense switches aren't in Tenth's MOTION messages yet. On Klipper they would use its `buttons` commands. That is still to do.
- **The move queue.** The board has a fixed number of slots (`move_count`). The adapter counts them and refuses to overfill.
- **Clock accuracy.** On a simulated USB link with about 0.2 ms of jitter, the estimate stays within about 50 µs. That's fine for scheduling 25 ms or more ahead, which is all Tenth needs, because recoating and scanning never overlap.

## Licences

Klipper's firmware is GPLv3. Tenth runs it unmodified, as a separate program on its own chip, and talks to it over its documented protocol. Tenth's MIT code copies none of Klipper's code; it was written from Klipper's documentation. If Tenth ships a Klipper binary for one-click flashing, ship Klipper's licence with it and name the exact Klipper version it was built from.
