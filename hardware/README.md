# Tenth printer design files

| Folder or file | What it is |
| --- | --- |
| `bin_prints/` | Powder bins and Z drive, rev 2.1: CadQuery source, print and cut files. Start with `BUILD.md` |
| `z_drive_rev2.2/` | Newer Z drive: 2 mm screw, anti-backlash nut, optical homing. Measure the nut before printing (see its README) |
| `TUNING.md` | Tuning steps, with no dial indicator needed |
| `cooling_CM-1/` | Cooling module: CAD, drawings, calculations and research |
| `reports/` | Latest version of the powder cooling report |
| `assembly/` | Bed and cooling module in one model, with clash checks |
| `SLS_rev2.1_galvo_CAD/` | Laser and mirror module |
| `rev3_concept/` | Sketch of the next version, drawn to size. Not build CAD |
| `bench_z_test/` | Early Z test rig, replaced by `bin_prints/` |

Keep these folders side by side: some scripts load files from their neighbours. Nothing here is proven on a finished
printer yet. The laser (10 W, class 4), mains power, hot powder and fine dust are all dangerous.

No licence has been chosen for the hardware files yet. The MIT licence in the main folder came with the slicer and covers
the software only. Until a hardware licence is added, treat all CAD, cut, print, drawing, and production files in this
folder as **all rights reserved** (do not redistribute or manufacture commercially without permission).

## Operation gate (no-go until verified)

Do **not** energize motors or the laser on real hardware until all of the following are physically verified:

1. Hardware door interlocks and E-stop directly cutting laser power (the software `laser_start` / `laser_done`
   handshake is not a safety system).
2. Laser/controller firmware, sensor mounts, and limit/bin switches (`TUNING.md`).
3. Full motion and thermal cycle without laser power.
