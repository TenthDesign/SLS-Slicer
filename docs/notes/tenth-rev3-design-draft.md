# Tenth rev 3 design draft

Dec 28, 2026 · @elisha Halperin

The biggest improvement is to replace the feed bin with a powder hopper on top. That removes one of the two bed drives, ends the 94 mm height limit and makes the machine about 125 mm narrower. Finish the current machine first: its bed parts are already bought, and most of the ideas below can be tested on it.

This is a first draft. The pictures are drawn to size, but they are not build CAD, and nothing here has been tested with powder.

## What it could look like

*Image: Outside of the rev 3 concept: warm white cabinet with a solid upper door, dark control panel, build bin and overflow drawer*

1. Powder lid. Pour here, nowhere else.
2. Solid door. A camera replaces the orange laser window.
3. Screen, emergency stop and power.
4. Build bin. Pull it out to get your parts.
5. Overflow drawer. It catches spare powder.
6. Status light. One bar shows heating, printing, cooling or done.

The colour rule is simple: anything orange is something you touch. The body is warm white with soft corners. It should look like Tenth, not like a Fuse, because Formlabs also holds design patents on its printers’ appearance.

## How it works inside

*Image: Cutaway of the rev 3 concept showing the hopper beside the laser, the roller, one build bin and one bed motor*

1. Hopper, about 2.6 litres. A full 115 mm build needs about 1.9 litres at today’s powder setting.
2. Dose slide. A flat plate with a slot carries one layer’s powder and drops it in front of the roller. The roller carriage pushes the slide, so it needs no extra motor.
3. Roller. Its travel falls from 360 mm to 212 mm.
4. Build bin, unchanged from the current design.
5. Heat lamps, each controlled on its own.
6. View camera, looking through the laser glass.
7. Laser and mirrors, turned to run front to back so the hopper fits beside them.
8. One bed motor, using the rev 2.2 drive.
9. Overflow drawer.
10. One closed electronics box, with all the mains wiring inside.
11. Thermal camera (later). It needs its own small window, because laser glass blocks heat radiation.

The machine would be 420 x 535 x 690 mm. Rev 2 is 545 x 535 x 690 mm.

## What each printer teaches us

| Printer | What it does well | What Tenth should take |
| --- | --- | --- |
| [Formlabs Fuse 1](https://formlabs.com/3d-printers/fuse-1/tech-specs/) | One hopper and one removable build chamber, so there is no feed piston. Touchscreen guidance and a live video feed. | Hopper, one bin, camera, guided steps |
| [Formlabs Fuse X1](https://formlabs.com/3d-printers/fuse-1/tech-specs/) | Thermal camera and 13 separate heating zones | Four lamp zones now, thermal camera later |
| [SLS4All Inova](https://hackaday.io/project/184506-sls4all-affordable-sls-3d-printer/details) | Four separately controlled surface heaters. Its MK2 protects the optics from dust and runs from a web browser. | Separate lamps, clean air over the glass, control from a laptop |
| [Micronics Micron](https://www.micronics3d.com/micron) | A 5 W blue laser and mirrors in a 19 kg machine, listed from $2,999 | Proof that a small, light SLS printer can be designed around a blue diode |
| Sintratec Kit | Sold as a kit built in named sections, such as door, base, lamp and electronics | Build in modules, and test each one before joining them |

Sintratec’s own estimate was about four days for one person to build the kit. One owner complained that many documents were in German and that few tools were included. I read this in search summaries, not on Sintratec’s site.

## What to change

| Change | Why | When |
| --- | --- | --- |
| Solid door and camera instead of the laser window | Saves about $220 and removes a see-through path for laser light | Before you order the window |
| Control each lamp on its own | Evens out hot and cold corners | Current machine |
| Clean air blown across the laser glass | Keeps dust off it, so the beam stays strong | Current machine |
| Guided steps on the screen | A student can run it without the manual | Current machine |
| Hopper and dose slide | One bin and one bed drive fewer, and taller prints | Bench test first |
| Narrower frame and new shell | Smaller, simpler and friendlier | Rev 3 |
| Thermal camera | Sees the whole bed instead of one spot | After the first good prints |

## What to leave out

- **Fibre laser.** The Fuse uses 10 to 30 W at 1070 nm. Our blue diode costs about $90.
- **Nitrogen.** Keep the port that is already in the design, but don’t build around it.
- **A larger bed.** Stay at 95 x 95 mm until prints are reliable. With a hopper, a larger bed no longer needs a larger feed bin.

## Patents to stay clear of

An open source release can still infringe a patent. This is my reading of the claims, not legal advice, so have a patent lawyer check the final design before release.

| Formlabs idea | Status | What to do |
| --- | --- | --- |
| [Rotating doser, trough and flipper](https://patents.google.com/patent/US11685118B2/en) | Granted, listed to 2041 | Don’t copy. The dose slide has no rotating doser, trough or flipper. |
| [Conveyor that fills an overflowing trough](https://patents.google.com/patent/US12565003B2/en) | Granted | Don’t copy. The powder falls straight down. |
| [Heaters on both sides of a moving recoater](https://patents.google.com/patent/US12285914B2/en) | Granted | Keep the lamps fixed. |
| [Spreading the next layer while the laser still runs](https://patents.google.com/patent/US20240278503A1/en) | Application; current status not checked | Finish the laser first, then spread. |
| Surface Armor, a lightly sintered shell around each part | Described as patent pending; I couldn’t find the patent | Don’t add it to the slicer until this is checked. |

SLS4All’s design is reported to have a non-commercial licence, and Micronics lists patents pending. Learn from both, but don’t copy their files.

## Using it in five steps

1. **Fill.** Open the lid and pour. The screen says how much this job needs.
2. **Print.** Send the job from the slicer and press start. The machine checks the door, bin and powder first.
3. **Cool.** The screen counts down, and the bin stays locked until it is safe to open.
4. **Unpack.** Lower the lever, pull out the bin and slide it into a clean-up box with glove holes and a sieve.
5. **Refill.** Sieved powder goes back into the bottle with some fresh powder.

The screen should show one instruction at a time, with a picture. Expert settings stay in the slicer.

## Building it in six modules

Each module gets its own bag of parts, guide and pass test, so a class can split the work.

| Module | Pass test |
| --- | --- |
| 1. Frame | Diagonals match, and it doesn’t rock |
| 2. Build bin | 200 layers move 20.00 ± 0.05 mm |
| 3. Spreader and hopper | Ten smooth layers with cold powder |
| 4. Heat | Holds temperature, and every cutoff works |
| 5. Laser | Burns a true square on card, and stops when the door opens |
| 6. Shell and screen | Door, drawers and emergency stop all respond |

The mains wiring sits in one closed box. In a school, a qualified adult should build and check it.

## Cost

Rev 3 should cost about $200 less than the current design, which is roughly $3,200. These are estimates from the parts list, not quotes.

| Item | Change |
| --- | --- |
| Laser window, with shipping | -$255 |
| Feed bin motor, nut and sensor | -$34 |
| Feed bin heaters | -$26 |
| Half of the roll-out parts | -$16 |
| Three more lamp relays | +$42 |
| View camera | about +$33 |
| Hopper and slide materials (a guess) | about +$30 |
| Thermal camera, later | +$75, plus its window (not priced) |

You’ve already bought your bed parts, so the feed bin savings are for future builders.

## Test the hopper first

The hopper is the biggest risk, because fine nylon powder can clump and stop flowing. Test it on the bench before changing the machine:

- [ ] Print a small hopper and dose slide.
- [ ] Weigh 50 doses in groups of ten. One dose should be about 0.7 g, and the groups should stay within 5%.
- [ ] Repeat with used powder, which may flow less well.
- [ ] Run a full 2 litres without the powder bridging over the slot.
- [ ] If it passes, cover the feed opening on the current machine and print from the hopper.

If it fails, keep the feed bin. The other changes still work without the hopper.

Cold powder is the second risk. Each dose needs roughly 200 joules to reach printing heat, which is about 7 seconds from a 30 W heater. That time must fit into each layer, or the lamps must supply it.

## Cooling after a print

Use a second build bin so the printer can start again while the first cake cools.

1. Ramp the heaters down slowly, then lift the bin out once the cake is safe to handle. Formlabs allows this [below 100 °C](https://formlabs.com/support/Cooling-a-build-chamber-before-cleaning-prints/) on the Fuse 1.
2. Put a lid on it and leave it on a heat-proof stand. No fan on the powder.
3. Unpack below 50 °C. Formlabs found [little difference between 50 °C and room temperature](https://formlabs.com/blog/fuse-cooldown-recommendations-optimize-sls-workflow/), and steady warping above 70 °C. Wait longer for long, thin parts.

Loose nylon powder conducts heat poorly, [about 0.1 W/mK](https://utw10945.utweb.utexas.edu/Manuscripts/2011/2011-32-Yuan.pdf), so finned or thicker walls should help less than a low, wide build. My rough estimate for a full 95 mm cake is at least 1.5 hours to reach 50 °C. A thermistor in a test cake will give the real figure.

I would drop the earlier idea of pulling air down through the cake. It is untested, would likely cool unevenly, and moves hot powder in air, which is a fire and dust risk.

## Still to solve

- Where the thermal camera can see the whole bed without overheating
- How to stop powder leaking around the dose slide
- A blue light filter for the view camera
- The laser controller program and a powder temperature sensor Klipper can read, both already missing today

## Decisions for you

1. Use a solid door and camera instead of the $235 laser window? I recommend yes.
2. Keep the 95 x 95 mm bed for rev 3? I recommend yes.
3. Is warm white with orange touch points the right look?
