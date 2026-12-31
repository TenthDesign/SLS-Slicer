# The motion board: stock Klipper firmware, Tenth's own host

Dec 31, 2026

This replaces the "Klipper on the Pi" part of `how-the-app-runs-the-printer.md`. Nothing here has run on a real board. Every test runs against a Klipper data dictionary written by hand from Klipper's documentation and a simulated stock board (`sim_klipper.py`) written for the tests. The first real check is the Octopus on the bench.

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
4. **Configuration.** One layout, `machine/boardmap.py`, is the only place oids and pins are decided. It is built from the machine profile and `job/boards.py` (the Octopus pins `printer.cfg` used, plus EXP1/EXP2 header pins for the safety inputs). The print service and `klipper_mcu.py` both read it, so the service's oid 10 and the board's build-bed switch can't drift apart. On the board that is: 4 steppers, 4 homing switches (each with a "trsync", the trigger that stops its motor), 4 TMC2209 UARTs, 4 thermistors, 5 heater outputs (4 heaters and the lamps), 4 motor-enable pins, bed_ready and permit, and two Klipper `buttons` objects for the 13 safety inputs (Klipper allows 8 per object). A CRC of the whole configuration lets the Pi tell, after a restart, whether the board still holds exactly these settings.
5. **Clock.** The board's clock wraps every 23.9 s, so the Pi keeps a 64-bit copy and fits the board's clock to its own once a second, drift included. A rate far from 180 MHz means the firmware was built for the wrong crystal, and the Pi refuses.
6. **Drivers.** Each TMC2209 gets spreadCycle, 16 microsteps, no interpolation, and hold current = run current. The Pi counts the writes the driver took (its IFCNT register) to make sure they landed. This needs motor power on.
7. **Running.** Tenth's own messages are turned into Klipper's:

| Tenth (MOTION) | Klipper command(s) |
|---|---|
| `queue_step`, `reset_step_clock`, `set_next_step_dir` | the same commands, Klipper's ids (direction flipped on the Pi if a motor is inverted) |
| `endstop_home` on a homing switch | `trsync_start`, `stepper_stop_on_trigger`, `trsync_set_timeout`, `endstop_home` |
| end of a homing | `trsync_trigger`, `endstop_home` with zeros, `endstop_query_state` (the trigger time is its `next_clock` minus one check), the same order Klipper's own host uses |
| "read this switch now" (`endstop_home` with `sample_count 0`) | homing switch: `endstop_query_state`, a fresh pin read. Safety input: answered from the last `buttons_state`, or a new `buttons_query` |
| `set_pwm` (heaters) | `queue_digital_out` with software PWM, 0.1 s cycle (Klipper's heater default) |
| `set_digital_out` | `queue_digital_out` |
| `heartbeat` | `get_clock`, plus a fresh value for every output whose deadman is running |
| `query_stepper` | `stepper_get_position` |
| `emergency_stop` | `emergency_stop` |

Homing has its own deadman: while a bed is homing, the Pi must renew the trsync timeout every 75 ms or so, or the board stops the motor by itself within 0.25 s. The trsync keeps reporting after it fires, so a lost "triggered" report costs one report interval, not the rest of the homing move.

**Safety inputs.** E-stop, key, remote plug, both laser doors, the chain sense, laser supply, both relays, safety power, the lower door, the bin levers and the bed-ready sense line are read with Klipper's `buttons` commands (`config_buttons`, `buttons_add`, `buttons_query`, `buttons_ack`, answered by `buttons_state`). The board samples every 2 ms, takes a level once two samples agree, queues up to 8 changes and resends them every 8 samples (16 ms) until the Pi acks them. Tenth asks for 8 instead of Klipper's usual 50 because the relay check allows 50 ms. `buttons_query` takes a seed for the "pressed" state, and the board reports only when the pins differ from it. The Pi uses that to read an input on demand: it seeds the opposite of what it believes, so the board answers at once with every bit. A full 8-report queue may have dropped a change, so the Pi then reads the inputs again the same way.

**When are the moves done?** Klipper sends no "queue empty" message. The Pi waits until the board's clock is past a stepper's last step, asks `stepper_get_position`, and calls that stepper finished only when the count matches every step it sent. A reply to a lost or older question doesn't count (each reply is matched to the block that asked it). `moves_done` goes to the service only when every stepper has been confirmed this way.

**bed_ready.** Stock Klipper can't refuse to raise a pin while a stepper moves, the way Tenth's own motor firmware did. So the guarantee moved to the wiring and the Pi (see `machine-safety.md`). The line the scan board reads is the Octopus's bed_ready pin in series with both recoater park switches' second contacts and the lower door switch, so a roller off park cuts it whatever any software does. The Pi only schedules bed_ready on after the drain check above, never while a step is queued or a homing is running, and stops the board (`emergency_stop`) if a step is sent while bed_ready is on.

**Shutdowns.** A stock board reports why it stopped as a text. The Pi maps each text Klipper can send for these commands onto Tenth's own fault codes (`boardmap.MotionShutdown`):

| Klipper's text | Tenth reads it as |
|---|---|
| "Command request" | e-stop (`emergency_stop` from the Pi) |
| "Missed scheduling of next digital out event" | the Pi stopped refreshing an output in time (lost host or link) |
| "Scheduled digital out event will exceed max_duration" | a refresh scheduled too late |
| "ADC out of range" | a thermistor outside its window |
| "Timer too close", "Rescheduled timer in the past", "Stepper too far in past" | a command arrived too late |
| "Can't reset time when stepper active" | a clock reset during a move |
| "Move queue overflow" | the move queue overflowed |
| "Invalid count parameter" and the parser/encoder texts | a malformed command |
| pin, oid and config texts | a configuration the firmware refused |

Anything else reads as "unknown", never as a lost heartbeat.

**Two board kinds, one service.** `PrintService` takes either Tenth's own motion firmware over its link, or `KlipperMotionPort` (a message port: Tenth messages in and out, Klipper on the wire). The simulator has both: `WorldConfig(motion_firmware="klipper")` puts `sim_klipper.SimKlipperMCU`, a model of a stock board, on the far end of the lossy link. The full heated job and the fault cases (door mid-scan, e-stop, lost link, frozen host, heater runaway, recoater off park, thermistor short) run on it in `tests/test_machine_klipper_sim.py`.

## What could break

- **A Klipper update changes the dictionary.** It has already happened: a 2024 build sent one thermistor reading per message (`value`), and the current 0.14 build sends them in batches (`bytes_per_report`, `values`). The adapter knows both forms. The hardware PWM scale (`PWM_MAX`) is 32768 on current STM32 builds and 255 on some other chips, so the adapter reads it from the board instead of assuming it. A form it doesn't know stops the connection with a plain list of what changed. Pin the Klipper version Tenth ships, and test every new one on the bench first.
- **The simulated board is a model.** `SimKlipperMCU` was written from Klipper's documentation and from reading how its source behaves, not run against a real board. The things it assumes that only a real Octopus can confirm: the buttons seed and debounce rules, that each reply comes in its own block before the empty ack (the Pi matches replies to questions by that), that steps after a trsync stop are dropped until `reset_step_clock`, the exact `max_duration` timing, USB latency, and that the EXP header pins are free.
- **Flashing can turn heaters on.** Some Octopus boards drive heater outputs while the bootloader or DFU runs. Every flash plan starts with heater power off.
- **TMC drivers need motor power** to answer. Without it, connecting stops at the driver step.
- **Deadman timing.** Heaters must get a new duty within 3 s, and bed_ready and permit within 1 s. Over a lossy link, a refresh can be resent a few times before it lands, so on Klipper the Pi schedules outputs 0.4 s ahead (`output_lead_s`) and refreshes 0.3 s ahead; a refresh that lands too late shuts the board down ("Timer too close"), which is the safe direction.
- **The move queue.** The board has a fixed number of slots (`move_count`). The adapter counts them and refuses to overfill.
- **Clock accuracy.** On a simulated USB link with about 0.2 ms of jitter, the estimate stays within about 50 µs. That's fine for scheduling 25 ms or more ahead, which is all Tenth needs, because recoating and scanning never overlap.

## Licences

Klipper's firmware is GPLv3. Tenth runs it unmodified, as a separate program on its own chip, and talks to it over its documented protocol. Tenth's MIT code copies none of Klipper's code; it was written from Klipper's documentation. If Tenth ships a Klipper binary for one-click flashing, ship Klipper's licence with it and name the exact Klipper version it was built from.

## Sources

Behaviour only; no Klipper code is copied.

- Commands, `buttons`, `trsync`, `max_duration`, shutdowns: https://www.klipper3d.org/MCU_Commands.html
- Blocks, sequence numbers, acks: https://www.klipper3d.org/Protocol.html
- Timers, shutdown and the command table: https://www.klipper3d.org/Code_Overview.html
- How the firmware behaves, read from its source (a mirror of Klipper): https://the-tk.com/cgit/kutter/tree/src/buttons.c, https://the-tk.com/cgit/kutter/plain/src/endstop.c, https://the-tk.com/cgit/kutter/tree/src/trsync.c, https://the-tk.com/cgit/kutter/tree/src/stepper.c, https://the-tk.com/cgit/kutter/tree/src/gpiocmds.c
- Octopus V1.1 pins, EXP1/EXP2 headers: https://the-tk.com/cgit/kutter/plain/config/generic-bigtreetech-octopus-v1.1.cfg
- A printer whose own host drives stock Klipper firmware: https://github.com/sls4all/SLS4All.Compact
