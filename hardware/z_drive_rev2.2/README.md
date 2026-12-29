# Z drive rev 2.2: made for even layers

Replaces the lead screw drive of both bins. Nothing in `bin_prints/` was changed, so rev 2.1 is still there.
**Order the parts and measure the nut before you print the carriages.**

## What changed and why

| | Rev 2.1 (Prusa motors) | Rev 2.2 |
|---|---|---|
| Screw | 8 mm per turn | 2 mm per turn |
| One full motor step | 0.04 mm | 0.01 mm |
| A 0.1 mm layer | 2.5 steps: half of it is microstepping | exactly 10 steps |
| Nut | plain brass, has slack | spring-loaded, slack pushed out |
| Homing | lever switch at the top | optical sensor at the bottom, on the cool motor plate |
| Motor and screw | one piece | one piece, so no coupler to slip or flex |

A stepper is accurate at its full steps. Microsteps make the motion smooth, but they aren't exact positions. With whole
steps per layer, the small microstep error is the same every time and drops out of the layer height.

## Print

PETG-CF, 100 %, same settings as in `bin_prints/BUILD.md`. Files are in `stl/`.

| Part | How many | Replaces |
|---|---|---|
| `build_carriage_r22` | 1 | build carriage |
| `feed_carriage_r22` | 1 | feed carriage |
| `motor_plate_r22` | 2 | motor plate. Same part plus two holes: you can drill an old one 3.4 mm at x 29, y -47 and y -19, measured from the screw |
| `sensor_bracket_r22` | 2 | new. The home switch bracket is no longer used |

## Measure first

The maker's drawing gives the nut's flange, but not the spring and ring. I scaled those from a photo.

- Spring and ring: at most 14 mm across.
- Flange face to the end of the ring, spring loose: **29 mm at most**. There is only 1.7 mm to spare above the motor at the bottom.

If yours is bigger, change `NUT_RING_D` or `NUT_TOTAL_L` in `z_drive.py` and run it again. It stops with a list of clashes if the nut doesn't fit.

## Put together

1. Cut the screw to 163 mm from the motor face, as before. File the end so the nut starts cleanly.
2. Put M3 inserts in the two feet of the sensor bracket. Screw the sensor to its wall with 2 x M3 x 12 and nuts, slot facing the screw.
3. Bolt the bracket to the top of the motor plate from below, 2 x M3 x 16.
4. Hang the nut under the carriage, flange up against the web, with 4 x M3 x 10 and washers from above. **Leave them loose.** The holes are
   oversize so the nut can move 0.5 mm.
5. Fit the rods, motor plate and motor as in `BUILD.md`. Run the carriage to the very bottom, next to the motor.
6. **Now tighten the four nut screws**, a little at a time, crosswise. The screw has pulled the nut to its own centre, so it doesn't fight the guide rods.
7. Run the full travel by hand. It should feel the same all the way. If it tightens anywhere, loosen the nut screws and do step 5 again.

Don't add a bearing at the top of the screw. The guide rods steer the carriage, and the screw should only push.

## Sensor wiring (Panasonic PM-L25, NPN)

Brown to 5 V, blue to ground, **black** to the signal pin. Insulate the white wire. Check these colours against the sheet that comes with it.
Black is on while the slot is clear, so a cut wire looks like "home" and the machine stops instead of driving on.
It needs 3 of the bin's 8 spare contact pins. Keep powder off it: the slot faces sideways, and it gets wiped at every bin clean.

## Checked and not checked

- No clashes at 12 heights in both bins, and none with the whole bed and cooling assembly at the top, middle and bottom.
- Usable travel is 113.5 mm. With 0.12 mm of feed per 0.1 mm layer, one full feed bin gives 946 layers, about 94 mm. At 0.11 mm it gives 103 mm.
- **Not built or tested.** Backlash, noise and smoothness can only be measured on the real drive (TUNING.md stage 1).

## No money for new motors yet?

The Prusa motors still work if you print 0.12 mm layers: that is exactly 3 of their full steps (0.08 mm is 2). 0.1 mm isn't.
Set `lead` to 8 for both beds in the printer profile and Tenth Slicer enforces it.
