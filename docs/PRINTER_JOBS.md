# Print jobs: driving the motors and the laser

**Hardware status: no-go for real operation.** Nothing in here has run on a real printer yet. The Klipper half has
only run in Klipper's offline mode. The laser half has been checked by a second reader in the tests, but no laser
controller exists to read it. Keep motor and laser operation blocked until hardware door interlocks, E-stop,
controller firmware, sensor mounts, and the full motion/thermal cycle are physically verified.

## How a print runs

Two controllers share the work, because Klipper can't drive galvo mirrors.

| Who | Does | Reads |
|---|---|---|
| Klipper (a Pi plus a printer board) | bed motors, roller, heaters, doors | `motion.gcode` + `printer.cfg` |
| Laser controller (Teensy + DAC, or another) | mirrors and laser power | `laser/` |

1. `SLS_START` homes the roller, then both beds, and checks the job fits. Each bed overshoots by 0.5 mm and comes back
   the way it will move while printing, so the nut's slack is already taken up. The job waits for you to fill the feed bin.
2. `SLS_PREHEAT` heats and soaks. It is left out when every temperature is 0.
3. For every layer, `SLS_LAYER` lowers the build bed, raises the feed bed, and rolls the powder across and back.
   The first 30 and last 20 layers are powder only, a warm mattress under the parts and a blanket over them.
4. On a layer with parts, the job waits 3 s so the fresh powder warms, then `SLS_LASER` tells the laser controller
   to scan, and the job waits for its answer.
5. If anything was heated, `SLS_COOL` steps every heater's target down 1 °C at a time, at 0.5 °C a minute, to 50 °C.
   That is about 4 hours from 170 °C. A lower target can't cool the powder faster than it cools on its own, so this
   only caps the speed. The waits are short lines in `motion.gcode`, so the job can still be paused or cancelled.
6. `SLS_FINISH` switches the heaters off.

The build bed only ever goes down and the feed bed only ever goes up. `printer.cfg` stops the job if a layer would go backwards.

### The two wires between the controllers

Both are 3.3 V signals, and the grounds must be joined.

| Klipper | Controller | Klipper | Meaning |
|---|---|---|---|
| `laser_start` high | | | Scan the next layer. The laser is allowed |
| | `laser_done` high | | Finished, laser off |
| | | `laser_start` low | Seen |
| | `laser_done` low | | Ready for the next layer |

- **The controller must cut the laser the moment `laser_start` goes low**, and hold its place. If the line comes back, it carries on
  from there. The line drops when a bin or the lower door opens, a job is cancelled, the controller takes too long, or Klipper fails.
- A pull-down resistor on `laser_start` keeps it low while the printer board is off or resetting.
- This is not the safety system. The upper door switch must still cut the laser's power directly, in hardware.

## The files

`motion.gcode` has no pin names. It only uses the `SLS_` commands, with bed positions as totals in mm since the start.

`printer.cfg` is made from the profile. Klipper's X is the build bed, Y the roller, Z the feed bed.

### `laser/job.tls` (the Tenth's own controller)

Plain text, one item per line, whole numbers.

```
TENTH-LASER 1            format and version
JOB 22d3e3ff4df7         the same number as in motion.gcode
LAYERS 9                 how many LAYER blocks follow
FIELD -47500 47500       smallest and largest x and y, in micrometres
LASER OFF                OFF = every power is 0
DELAYS 0 0 0 0           laser on, laser off, jump, corner: microseconds
LAYER 1 100 136          number, height in micrometres, how many lines until END
S 400 400 2000           power 0-1000 (1000 = full), marking mm/s, jumping mm/s
J 4921 -4921             laser off, jump to x y (micrometres from the middle)
M 4921 4921              laser on, mark to x y
END 1 5a0c91de           number, CRC-32 of the lines between LAYER and END, newlines included
DONE
```

A controller should check a whole layer's CRC before it switches the laser on, and refuse positions outside `FIELD`.

### `laser/layer_00001.nc` (G-code controllers)

GRBL-style: `G0` moves with `S0`, `G1` marks with `S` 0-1000, `F` in mm/min. One file per layer. Set the controller's
full-power S value to 1000 and switch its laser mode on.

## Add or change a printer

In **Export print job**, *Save as…* writes the profile as a small text file. Edit it, then *Load…* it.

| Setting | Meaning |
|---|---|
| `board` | `octopus-v1.1` or `manta-m8p-v1.1` |
| `build`, `feed` | screw `lead`, full `steps` per turn, `travel`, motor `current`, `invert` |
| `recoater` | 1 or 2 motors, `travel`, sweep speeds |
| `process.feed_ratio` | powder fed per layer height, rounded up to a whole motor step |
| `process.build_level` | **measure**: piston level with the deck, mm above its sensor |
| `process.*_temp` | 0 = no heat. Find these with TUNING.md |
| `process.base_layers`, `cover_layers` | powder-only layers under and over the parts, 30 and 20 |
| `process.spread_wait` | seconds between spreading a layer with parts and scanning it, 3 |
| `process.cool_rate` | °C a minute the heat steps down after the last layer, 0.5. 0 switches it straight off |
| `process.open_temp` | °C where the cooldown ends. Leave the bins shut until the powder is below it, 50 |
| `heaters` | which output and which sensor. `sensor: null` holds the output off |
| `laser.writer` | `tenth` or `gcode` |
| `laser.handshake` | `false` = no laser controller connected, motors and powder only. The laser can't be switched on then |
| `laser.flip_x`, `flip_y`, `swap_xy` | if the burned test pattern comes out mirrored or turned |

- **Layer height must be a whole number of full motor steps**, or the export refuses it. With a 2 mm screw that is any multiple of 0.01 mm.
- **Another Klipper board:** copy an entry in `src/xeroform/job/boards.py` and fill in the pins from that board's file in Klipper's `config/` folder.
- **Another laser controller:** add one class to `src/xeroform/job/lasers.py`.

Lamps have no temperature sensor that Klipper reads yet (the planned MLX90614 isn't one it supports), so their output is held off.
