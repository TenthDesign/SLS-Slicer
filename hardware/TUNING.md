# Tenth: full tuning cycle

Plan written 2026-12-28 for rev 2.1 (galvo laser) with the rev 2.2 Z drive (`z_drive_rev2.2/`), PA12 powder. Work from top to bottom. Each stage has a pass
mark, and you don't start the next stage until it passes. Change one setting at a time and write down every result.

Tools for measuring: calipers, feeler gauges and a straightedge. No dial indicator needed.

Numbers marked **start** are first guesses to tune from, not proven settings for this machine.

## Homing: change to optical sensors

Target: every position repeats well inside 0.1 mm. The current design uses 4 lever microswitches for homing. Klipper's docs put a
typical switch at about 0.1 mm [3], so they don't meet the target on paper. Replace those 4 with slotted optical sensors.
The two piston sensors are drawn in `z_drive_rev2.2/` and in the parts list. The two recoater mounts aren't drawn yet.

| Axis | Sensor | Where it homes |
|---|---|---|
| Build piston | 1 optical | Bottom, on the motor plate (was: top, under the hot bottom plate) |
| Feed piston | 1 optical | Same |
| Recoater | 2 optical, one per side | Parked at the feed end. Homing each side to its own sensor squares the roller |
| Laser mirrors | None needed | The galvo drivers sense mirror position. Calibrate the centre on card (stage 4) |

- **Sensor to use:** an industrial slotted type with a stated repeatability of 0.01 mm, the Panasonic PM-L25 [5]. Bare
  hobby optical boards rarely state one.
- **Heat:** the PM-L25 is rated for 55 °C at most. That's why the piston sensors should move from the underside of the bin to the motor plate, the coolest part of the cartridge.
- **Homing downwards is also safer.** It can't push a print up out of the bed or into the roller.
- **Dust:** powder in the slot can trip it. Face the slot sideways or down, cover it, and wipe it at every bin clean.
- **Wiring:** each needs 3 wires (5 V, ground, signal), not 2. The bin's contact board has 8 spare pins. Pick the output that
  is on while the beam is clear, so a broken wire reads as "home" and the check in rule 2 catches it.
- **Keep microswitches** for the doors and bin levers. Those need to be simple and to cut power directly, not to be precise.

### What the sensor can't fix: the layer step

The sensor only sets the starting point. Layer thickness comes from the screw, so rev 2.2 changes that too:

- **Fine screw.** 2 mm per turn makes one full motor step 0.01 mm. A layer is exactly 10 steps, and the feed is 12.
- **Whole steps only.** Microsteps make motion smooth but aren't exact positions [6]. Tenth Slicer refuses layers that aren't whole steps.
- **Spring-loaded nut**, so there is no slack when the load on the piston changes direction.
- **One direction only.** During a print the build bed only goes down and the feed bed only goes up. Before layer 1 each overshoots
  0.5 mm and comes back that way.
- **Driver settings** (in the `printer.cfg` that Tenth Slicer writes): spreadCycle, 16 microsteps, `interpolate: False`, and full current at rest [7].

### Rules for homing

The `printer.cfg` from Tenth Slicer follows these. It has only run in Klipper's offline mode, not on a printer.

1. **Recoater first, pistons second**, so the roller is parked out of the way.
2. **Check the sensor really changes.** After touching home, the bed backs off 1 mm. If the sensor still reads home, Klipper stops with an
   error. That catches a broken wire or powder in the slot.
3. **Only home with the bin levered up.** The sensor connects through the spring pins. Check the lever switch first.
4. **Go slowly.** Beds: 3 mm/s, back off 1 mm, then again at 0.5 mm/s, always downwards.
5. **Set software limits at the other ends:** the top of the pistons and the far end of the recoater (360 mm).
6. **Find the top once by hand:** home, raise the piston until it's level with the deck by straightedge, and save that distance as `build_level`.

## The cycle

| Stage | What you tune | Powder | Laser |
|---|---|---|---|
| 1 | Homing and motion | No | Off |
| 2 | Powder spreading, cold | Yes | Off |
| 3 | Heaters and temperature reading | No | Off |
| 4 | Laser focus, size and timing | No, on card | Low power |
| 5 | Powder spreading, hot, and bed temperature | Yes | Off |
| 6 | Laser power and speed | Yes | On |
| 7 | Solid blocks and layer bonding | Yes | On |
| 8 | Gap between parts | Yes | On |
| 9 | Size accuracy | Yes | On |
| 10 | Cooling | Yes | On |
| 11 | Full test print | Yes | On |

### Stage 1: homing and motion

1. Lever both bins up and shut the lower door. Block each sensor with a card and read it with `QUERY_ENDSTOPS`. Each must change, and only its own.
2. Buzz each motor with `STEPPER_BUZZ STEPPER=stepper_x` (x = build, z = feed, y and y1 = roller). It moves 1 mm there and back.
   Check it's the right motor and that it goes up (or away from park) first.
3. **Homing repeat.** Home, raise the build piston to just below the frame top, and lay a straightedge across the frame. Find the thickest feeler
   gauge that slides under it. Home and go back to the same height 10 times. **Pass: the same gauge fits every time, and the next one up (0.02 to 0.03 mm
   thicker) never does.** Repeat with the bin warm.
4. **Level.** Raise the piston until the thinnest gauge just drags under the straightedge. Save that height as `build_level`. **Pass: within 0.05 mm at all four corners.**
5. **Long move.** Measure from the frame top down to the piston with the calipers' depth rod. Run 200 layers down and measure again at the
   same spot. **Pass: 20.00 mm +/- 0.05.** Do it at the top, middle and bottom of the travel. Measure three times each and use the middle value.
   This averages 200 layers, so your calipers' 0.02 to 0.03 mm error becomes about 0.0001 mm per layer. It doesn't prove that each single layer is right.
6. **Single layers.** Put a gauge stack under the straightedge that just drags. Go down 0.1 mm and add a 0.10 mm gauge: it should drag the same. Do 10 in a row.
   **Pass: no layer is off by more than one gauge size.**
7. **Slack.** Go up 1 mm and back down 1 mm, then use the same gauge stack again. **Pass: the same drag.** If it's looser or tighter, check the
   nut's spring and its four screws.
8. **Smoothness.** Run the full travel at 1, 2 and 3 mm/s with a hand on the carriage. **Pass: no tight spot, knock or skipped step.** A tight spot at one height
   means the rods or nut aren't centred (`z_drive_rev2.2/README.md`, steps 5 to 7).
9. Roller gap: use feeler gauges at the left, middle and right. **Pass: the same within one gauge size.**

### Stage 2: cold powder

P100 mask, gloves and glasses on, bins earthed. Clean up with a damp cloth, never compressed air, a broom or a shop vac.

1. Spread 20 layers: build down 0.1 mm, feed up 0.12 mm (**start**). At that rate one full feed bin gives about 94 mm of build.
2. Bare patches at the far end: raise the feed in steps of 0.01 mm. Lots of overflow: lower it.
3. Streaks: clean the roller, then check the gap. Ripples: slow the sweep. **Start** at 50 mm/s and try 30-100 mm/s.

**Pass: 20 smooth full layers in a row, and no powder under the bin.**

### Stage 3: heat, no powder

Adult present for every hot run. Fume extraction on.

1. Every sensor reads room temperature cold. Tune one heater at a time with `PID_CALIBRATE`.
2. First soak at 100 °C for an hour, because new insulation smokes.
3. Check the infrared sensor against a thermistor taped to a dark plate in the bed at 60, 100 and 140 °C. Write down the difference.
4. Map the bed at 9 points. **Pass: within 5 °C across the 95 mm field**, then aim for 3 °C. Fix the lamps or reflectors, not the software.
5. **Pass: holds the set temperature within 2 °C for an hour.**

The wall cutoffs trip at 180 °C, so keep the wall setpoint at 160 °C or less.

### Stage 4: laser on card

Laser glasses on everyone, doors shut, interlock and E-stop tested first.

1. Focus: burn short lines at the lowest power that marks. Keep the thinnest. **Pass: 0.3 mm wide or less at the centre, 0.4 mm at the corners.**
2. Size: burn a 90 mm square and a 10 mm grid. **Pass: square within 0.2 mm, grid lines straight.**
3. Centre: the burned centre mark must match the centre of the bin. **Pass: within 0.5 mm.**
4. Timing: burn 5 mm hatch lines at the real speed. Dark dots at the ends mean the laser is on too long. Short or
   hooked ends mean the mirrors are lagging. Adjust the laser on, laser off and corner delays.

### Stage 5: hot powder, find the bed temperature

PA12 has a safe band: below it parts curl, above it the whole bed sets hard. One published measurement puts melting onset at
about 181 °C and re-hardening onset at about 156 °C, and lists an industrial machine running at 174 °C [1]. Your powder will differ, so find its own number:

1. Heat to 160 °C (**start**) and soak for an hour. Spread 5 layers.
2. Raise 2 °C at a time and wait 10 minutes. Stop when the surface first turns glossy or cracks. Don't go past 180 °C on the sensor.
3. Set the bed 4 °C below that. This is a **start** value. Stage 7 fine-tunes it.

**Pass: 20 hot layers with no cracks, clumps or gloss.**

### Stage 6: laser power and speed

What matters is energy per volume: power / (speed x line spacing x layer height). PA12 strength levels off
at about 0.25-0.4 J/mm³ in published tests [2]. Those used other lasers, so yours may need more or less.

One layer, nine 8 mm squares, 5 mm apart. Line spacing 0.2 mm, layer 0.1 mm:

| Energy (J/mm³) | 6 W | 8 W | 10 W |
|---|---|---|---|
| 0.25 | 1200 mm/s | 1600 mm/s | 2000 mm/s |
| 0.33 | 900 mm/s | 1200 mm/s | 1500 mm/s |
| 0.42 | 720 mm/s | 960 mm/s | 1200 mm/s |

Lift each square out. Crumbles: too little. Smoke, browning or a thick fuzzy edge: too much. Keep the fastest one that comes out whole and flexible.

Tenth Slicer's current laser numbers (5 W, 500 mm/s) are placeholders. They work out at 0.5 J/mm³, above this table. Don't use them for a first print.

The powder has to absorb blue light. White nylon absorbs it poorly, so confirm that the powder you buy is made for diode-laser printers.

### Stage 7: solid blocks

Print 20 x 20 x 5 mm blocks at the best three settings from stage 6.

| What you see | Change |
|---|---|
| Corners curl up, or the roller catches | Bed up 1 °C |
| Powder stuck hard round the part | Bed down 1 °C, then less energy |
| Layers peel apart | More energy: slow down 10 % |
| Rough, swollen faces | Less energy: speed up 10 % |
| One side worse than the other | Uneven heat: back to stage 3 |

**Pass: flat within 0.2 mm, doesn't split when bent by hand, and three blocks in a row come out the same.**
Weigh and measure each block to work out its density, and keep the densest setting that still has clean faces.

### Stage 8: gap between parts

Print pairs of blocks 1, 2, 3, 4 and 5 mm apart, side by side and stacked. The smallest gap where the powder brushes out cleanly,
plus 1 mm, becomes the spacing in Tenth Slicer. Keep 3 mm until this is done.

### Stage 9: size

Nylon shrinks as it cools, and the melted edge adds a little to every outside face. Two part sizes separate them.
Print 20 mm and 80 mm bars along X and Y, and 20 mm and 60 mm posts along Z. For each direction:

- scale = (big part measured - small part measured) / (big part drawn - small part drawn)
- edge growth = small part measured - scale x 20

Scale the model by 1 / scale. Move the outline in by half of the edge growth. Print again. **Pass: 80 mm within 0.3 mm.**

Tenth Slicer has one scale for all directions and no edge setting yet, so it needs both added before this stage.

### Stage 10: cooling

Cool in the powder with the heaters ramping down, and dig out below 50 °C (**start**). Warped parts that printed flat mean it cooled too fast.
Tune the slow version first. Forced air (CM-1) is a separate test after this cycle passes.

### Stage 11: full test print

Run `packing_test.stl` (16 parts) with the final settings. **Pass: every part comes out whole and separate, sizes within 0.3 mm, no heater or
homing errors.** Then print it again. Tuning is finished when two runs in a row pass.

## When to tune again

| Change | Redo |
|---|---|
| New powder type or batch, or a new mix of used and fresh powder | 5, 6, 7 |
| Lamp, sensor or insulation | 3, 5, 7 |
| Laser, lens, mirror or window | 4, 6, 9 |
| Roller, belt or bin | 1, 2 |
| Homing sensor, lead screw or spring contacts | 1 |

## Record sheet (copy for every run)

Date / powder batch / used-to-fresh mix / bed °C / wall °C / layer mm / feed mm / power W / speed mm/s / line spacing mm / result / photo / next change

## Before the cycle can finish

| Needed for | Missing |
|---|---|
| Stage 1 | Motors, nuts and sensors on the parts list's *Z drive rev 2.2* tab (not ordered), and the printed parts |
| Stage 1 | Mounts and flags for the 2 recoater sensors (not drawn). Lever switches work until then |
| Stage 1, in the machine | Pin carrier and lever-switch mount (not designed yet) |
| Stage 3 | A surface temperature sensor Klipper can read. Until then the lamp output is held off |
| Stage 4 onwards | Teensy scan firmware. Tenth Slicer now writes the file for it (its `docs/PRINTER_JOBS.md`) |
| Stage 9 | X/Y/Z scale and edge offset in Tenth Slicer |

Stage 1 can start on the bench with one bin drive (`bin_prints/BUILD.md` sections 6 and 7, with the changes in `z_drive_rev2.2/README.md`).

## Sources

Machine facts: the Tenth system design, assembly guide stages 5-11, `bin_prints/BUILD.md` and the order spreadsheet.

[1] Yuan et al. 2016, PA12 temperatures and industrial settings: https://pmc.ncbi.nlm.nih.gov/articles/PMC6432175
[2] PA12 review, energy range (read as a search extract; the page itself wouldn't load): https://link.springer.com/10.1007/s00170-023-12806-y
[3] Klipper, switch accuracy: https://www.klipper3d.org/Endstop_Phase.html
[4] Klipper, homing a second motor to its own switch, and manual steppers: https://www.klipper3d.org/Config_Reference.html
[5] Panasonic PM-25 family (the drawn part is the PM-L25) and PM-45 slotted sensors, repeatability 0.01 mm or less, 5-24 V, PM-25 rated -25 to +55 °C (search extract): https://industry.panasonic.com/global/en/products/fasys/sensor/micro/pm-25 and https://industry.panasonic.com/global/en/products/fasys/sensor/micro/pm-45
[6] Analog Devices, microstepping adds positions, not accuracy (search extract): https://www.analog.com/en/resources/analog-dialogue/articles/mastering-precision-understanding-microstepping.html
[7] Klipper, driver modes: https://www.klipper3d.org/TMC_Drivers.html
