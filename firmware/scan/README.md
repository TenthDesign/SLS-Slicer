# Tenth scan board firmware (Teensy 4.1: galvo mirrors + laser)

**Status: simulated only.** This code has never run on a Teensy, never moved a mirror and never switched a laser.
The C core is compiled for a PC by the tests and checked tick for tick against the Python reference model.
`teensy_main.cpp` has only been syntax-checked against stub Arduino headers; nothing in this repository builds it.

## What goes where

One job file is uploaded to the Pi. The Pi plans everything; this board only plays back timed segments.

| Where | Code | Job |
| --- | --- | --- |
| Pi (Python) | `src/xeroform/machine/galvo.py` | Plate mm to DAC codes (calibration grid, rotation, flips), layer runs to segments with the laser delays |
| Pi (Python) | `src/xeroform/machine/scanmcu.py` | Reference model of this firmware: the spec the C must match |
| Pi (Python) | `src/xeroform/machine/protocol.py`, `commands.py` | Message bytes and the reliable link (worker A) |
| Teensy (C99) | `scan_core.c/.h` | The state machine: loading, checks, arming, the 100 kHz tick, every interlock |
| Teensy (C99) | `scan_proto.c/.h` | Decodes message payloads into core calls, encodes the board's reports |
| Teensy (C99) | `scan_link.c/.h` | Blocks, CRC-16, sequence numbers, acks, retransmits (same rules as `protocol.Link`) |
| Teensy (C99) | `scan_board.c/.h` | Glue: core + messages + link, and the event ring between the timer and the main loop |
| Teensy (C++) | `teensy_main.cpp` | Pins, DAC writes, laser PWM/enable, the 10 us timer, USB |
| PC only | `host_harness.c` | Replays a script, writes every tick (tests) |
| PC only | `host_sim.c` | Whole board as a shared library for ctypes (tests) |

Flash one sketch to the Teensy, once: the `.c` files above plus `teensy_main.cpp`. Each print is then one job file
on the Pi; the Pi streams each layer's segments to the Teensy over USB while the bed recoats, and starts it.

## How one layer runs

0. The Pi starts each connection with the link's SYNC handshake (`protocol.Link.restart`): this board answers
   SYNC_ACK and starts both sequence numbers again at 0, so a second job works on a board that stayed powered.
1. `scan_config(max_power, watchdog_ticks, dwell_limit_ticks, dwell_move)` once after connecting. Values outside the
   board's own limits (watchdog 100..100000 ticks = 1 ms..1 s, dwell limit 1..1000 ticks = 10 us..10 ms, dwell_move
   8..4096 codes) are refused with fault 21 and the old values stay.
2. `layer_begin(layer, segments, crc)`, one `seg` per segment, `layer_commit(layer)`. Every segment is checked as it
   arrives; the commit checks the count and the CRC-32. Any failure discards the layer and sends one refusal.
3. `arm(layer)`, then `layer_start(layer, clock)` once the Octopus has parked the roller (bed_ready on).
4. The timer plays the segments, one sample per 10 us tick, and reports `layer_state(... DONE ...)`.

A segment is `(kind, x, y, ticks, power)`: move in a straight line, in DAC codes, to `(x, y)` over `ticks` ticks.
JUMP = laser off, MARK = laser at `power` permille (a MARK to the same point is a laser-on hold), DWELL = hold, laser
off. The exact position rule, the delay convention and the corner rule are in the docstring of `galvo.py`.

## The laser fires only when every one of these is true, in the same tick

armed for this layer; interlock sense high; bed_ready high; the layer passed its checks; state RUNNING; the segment
is a MARK; its power is at or under `max_power`. Anything else gives 0 in that tick. On top of the firmware:

- **Hardware first.** The door interlock and e-stop cut the laser PSU relay whatever the software does.
  Laser light needs the relay AND this board's enable pin AND the PWM.
- **Interlock or bed_ready drops:** laser off that tick, state PAUSED, mirrors hold. Resuming needs both inputs back
  and the Pi sending `layer_start` again. It picks up at the next JUMP: the rest of the interrupted run is skipped,
  never marked twice, and the laser never restarts on stopped mirrors.
- **Heartbeat watchdog:** while armed, running or paused, no heartbeat for `watchdog_ticks` turns the laser off,
  aborts the layer and latches a fault until a new `scan_config`.
- **Dwell guard:** the laser may not stay within `dwell_move` codes (straight-line distance, default 16 = 29 um) of
  one point, nor step back and forth between two such points, for more than `dwell_limit_ticks` lit ticks. Dithering
  by a code or two counts as staying. It keeps an anchor and a count (two squared distances and a compare per tick,
  no division, six small stored values); the exact rule is in `scanmcu.py` and `galvo.dwell_peak` runs the same count so
  the Pi refuses a plan that would trip it. It is the software half of "never fire while the mirrors are stopped". It
  knows what it commanded, not where the mirror is, and a pattern that keeps reaching places `dwell_move` from the
  last two anchors in a small area (a ring of three points, a sweep back and forth over twice `dwell_move`) gets past
  it.
- **E-stop message:** latches until the board is reset.
- **Fault codes:** below 16 are hard faults (1 watchdog, 2 dwell, 3 e-stop); 16 and up are refusals of one command
  (16 state, 17 CRC, 18 segment bounds, 19 layer too big, 20 count or layer number, 21 config, 22 latched,
  23 payload didn't decode).

## Layer size

`SCAN_MAX_SEGMENTS` = 32768, 12 bytes each = 384 KiB, in the Teensy 4.1's RAM2 (512 KiB). A bigger layer is refused at
`layer_begin`, before anything is stored. Rough sizing: each run costs 5 to 7 segments (jump, settle, laser-on part,
marks, end hold, mark delay), so 32768 segments is about 5,000 hatch lines. A dense full-field layer with short island
hatches can need more: then the Pi must split the layer, or the build adds the 8 MB PSRAM chip and raises the limit
(the Python model must use the same number: `ScanController(max_segments=...)`).

## Hardware the code assumes (none of it bought or wired yet)

| Teensy 4.1 pin | Signal | Notes |
| --- | --- | --- |
| 11 MOSI, 13 SCK, 10 | DAC8552 DIN, SCLK, SYNC | SPI mode 1, 30 MHz. Two 24-bit words per tick: buffer A, then buffer B with "load both" |
| 2 | Laser PWM / TTL power | 25 kHz, 12 bits. Check the laser driver's maximum modulation rate |
| 3 | Laser enable | HIGH = may emit. 10 k pull-down so a reset or a dead Teensy means off |
| 4 | Interlock sense | HIGH = chain closed. Optocoupler from the 24 V door/e-stop chain; pull-down so a cut wire reads open |
| 5 | Bed ready (from Octopus) | HIGH = roller parked. Optocoupler or direct 3.3 V; pull-down |
| 6 | Busy (to Octopus) | HIGH while a layer runs |
| 7 | Galvo driver fault | Optional; read but not acted on yet |
| 9 | Status LED | Pin 13 is SCK on the Teensy 4.1 |

The Teensy 4.1 is not 5 V tolerant: every input above must be 3.3 V.

**DAC:** TI DAC8552, 16-bit dual, SPI ([datasheet](https://www.ti.com/lit/gpn/dac8552)): up to 30 MHz SCLK at VDD
3.6 to 5.5 V, data clocked on the SCLK falling edge, VIH 2.4 V at VDD 5 V (so 3.3 V logic drives it), output
`VREF * D / 65536` from 0 V to VREF, settling about 10 us full scale. Writing buffer A, then buffer B with LDA = LDB = 1,
updates both outputs together. With VDD = VREF = 5 V the outputs run 0 to 5 V; an op-amp stage (offset and gain,
then a differential pair) turns that into the galvo driver's +/-5 V differential input. GalvOS does the same with an
OPA4134 after a DAC8562 ([GalvOS](https://github.com/Andre1Becker/GalvOS), GPLv3: idea only, no code used).

**Timing budget per 10 us tick:** two 24-bit SPI words at 30 MHz is about 1.6 us of clocking plus chip-select time;
the core's tick is a few integer operations and two 64-bit divides. Loading payloads masks the timer for a few
microseconds, which can delay (not drop) a tick. Measure all of this on the scope; none of it is measured.

## Bring-up (proposed order, laser unplugged until step 6)

1. Flash, connect, run the Pi side's link test: `identify`, `get_clock`, heartbeats.
2. Scope the DAC outputs while a dry run (no `arm`) plays a square and a hatch: positions, 10 us steps, both channels
   updating together.
3. Scope the laser enable and PWM lines with an LED in place of the laser: they follow MARKs only; pulling the
   interlock or bed_ready line kills them within one tick (10 us); stopping heartbeats kills them after the watchdog.
4. Check the dwell guard with a hand-made long hold, and the e-stop message.
5. Add the hardware watchdog (TODO in `teensy_main.cpp`) and check a hung loop or a stopped timer turns the laser off.
6. Only then the laser, at low power, on card: the 90 mm square and corner patterns from the tuning cycle, to set
   `laser_on_delay`, `laser_off_delay`, `jump_delay`, `corner_delay` and the calibration grid.

## What the simulation proves, and what it can't

Proved in simulation (tests/test_machine_galvo.py, tests/test_machine_scanfw.py):

- The C core gives exactly the Python model's output, tick for tick, for 40 randomized layers (random calibration,
  delays, interlock and bed blips, resumes, lost heartbeats, aborts, e-stops) and every fault scenario, also when
  built with address and undefined-behaviour sanitizers, and on random and garbage payloads
  (tests/test_machine_guards.py). Its constants and message table match the Python ones.
- The dwell guard catches dithering (by one code, by less than `dwell_move`, between two points any distance apart)
  and too-slow marks; the planner's `dwell_peak` equals the board's count on random plans, so every plan the Pi
  sends passes, including the slowest mark speed `ScanConfig.slowest_mark_mm_s` allows with end and corner holds.
- The C board takes a new session (SYNC) after a finished job, three jobs in a row, over a lossy pipe.
- Laser only in MARK ticks with every gate true; off in the same tick an input drops, on abort, disarm, watchdog,
  dwell or e-stop; never before `scan_config`; never above `max_power`.
- The whole board (C link + messages + core) loads, runs and reports a layer over a pipe that drops and corrupts
  10% / 5% of writes in both directions, and its output then equals the plan.
- With a dense grid, the pincushion correction lands points within about 1 LSB (1.8 um) of target on the ideal
  two-mirror model, and long marks are split so lines stay straight.

Needs an oscilloscope: real tick period and jitter, ISR length, SPI timing, DAC settling, the latency from an input
edge to the enable pin, USB throughput while loading a big layer, the analog stage's gain and offset.

Needs a card burn test: the four delays, the real distortion (the model is ideal: no f-theta lens, perfect mirrors,
no drift), the units-per-mm scale, spot size, and whether a laser-on corner hold burns the powder.

Can't be shown in software at all: a stuck or lagging mirror (the board knows only what it commanded), the laser
driver's real response to PWM, and the hardware interlock chain.

## Open items

- Fit `TwoMirrorGeometry` to a 9 x 9 card measurement and generate a 65 x 65 grid from it (bilinear on 9 x 9 alone
  leaves about 65 um between nodes).
- Act on the galvo driver's fault or position-error output, if the driver has one.
- An independent hardware monitor that cuts the laser when the DAC outputs stop changing (GalvOS uses a 555 circuit
  for this) would cover a firmware hang between the watchdog's checks.
- Laser timing resolution is one tick (10 us). Finer laser on/off delays would need a hardware timer one-shot.
- `identify` has no reply message yet (open item in `commands.py`).
