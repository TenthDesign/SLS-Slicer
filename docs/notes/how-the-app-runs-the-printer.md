# How the app runs the printer

Dec 28, 2026 · @elisha Halperin

The app prepares the job and sends it to the printer. A small computer inside the printer, the Raspberry Pi, then runs the print, so closing your Mac doesn’t ruin it.

This is a design. None of the printer-side software exists yet, and nothing here has been tested on hardware.

## Who does what

*Diagram: Who controls what (The app, the Pi and the two control boards)*

Tenth Slicer on your Mac · Packs, slices, sends the job, shows progress\
Raspberry Pi inside the printer · Runs the whole print, one layer at a time\
Octopus board (Klipper) · Moves motors and holds heat\
Teensy board · Steers mirrors and fires the laser\
signal wires\
Build bed, feed bed, roller · Lamps, wall and piston heaters\
Two mirrors · 10 W blue laser

- **Klipper** is free printer software that already knows how to run motors and heaters. It lives on the Pi and the Octopus.
- **Moonraker** is the add-on that lets an app talk to Klipper over the network.
- **The print service** is a new program we write for the Pi. It is the conductor: it tells each board when to go.
- **The Teensy firmware** is also new. Klipper can’t steer mirrors, so the Teensy does.
- **The safety switches** are not in the picture on purpose. They cut power with wires, so no software can overrule them.

## Adding a printer

The app walks through six steps and saves the result as a printer profile. Printing stays locked until all six pass.

1. **Pick your printer.** Tenth is ready-made: 95 x 95 x 115 mm, 10 W laser, two beds and one roller. For another printer, you type in the sizes.
2. **Find it.** The app looks for the Pi on your network. If it can’t find it, you type its address. Then it asks Klipper which boards are connected.
3. **Test the motors.** The app makes one tiny move at a time, such as build bed down 1 mm. You answer whether the right thing moved the right way.
4. **Test the heat.** Each heater turns on briefly by itself. Its own sensor must go up. If a different sensor goes up, two wires are swapped and the test stops.
5. **Aim the laser.** On card, with the door closed, the laser marks a 90 mm square and a 9 x 9 grid of dots. You measure them and type in the sizes. The app then corrects the size and any bending.
6. **Prove the safety.** You open the laser door, press the red button and unplug the Teensy’s USB cable. Each must turn the laser off.

The profile stores sizes, motor directions, heater limits, laser power limit, mirror correction and laser delays. Material settings are stored separately, so one powder profile can be reused.

## A whole print

| Stage | What happens | Moves on when |
| --- | --- | --- |
| Send | The app sends the sliced job, and the Pi checks that it arrived complete | The check matches |
| Check | Doors, sensors, beds, roller and laser board all report in | Everything is ready and you press Start at the printer |
| Warm up | Lamps, walls and pistons heat slowly, then hold for 30 minutes | Temperatures are steady |
| Mattress | 30 empty layers of powder, with no laser | All 30 are down |
| Print | Spread, laser, repeat | The last layer is done |
| Blanket | 20 empty layers on top | All 20 are down |
| Cool down | The laser is switched off for good, and heat drops 0.5 °C a minute | The powder is below 50 °C |
| Take out | The UNLOAD BUILD command parks the roller, lowers the bed and cuts that bin’s power | You lift the bin out |

Cooling from 170 to 50 °C at 0.5 °C a minute takes about 4 hours.

## One layer

| Step | Who | What happens |
| --- | --- | --- |
| 1 | Pi | Sends the next layer’s laser lines to the Teensy early, so they are waiting. The Teensy checks nothing got lost |
| 2 | Octopus | Drops the build bed 0.1 mm |
| 3 | Octopus | Raises the feed bed 0.115 mm |
| 4 | Octopus | Sweeps the roller across to spread powder, then brings it back to its parking spot |
| 5 | Octopus | Finishes every move, then turns on the “bed ready” wire |
| 6 | Pi | Waits 3 seconds and checks the surface temperature |
| 7 | Teensy | Draws the layer, but only if the Pi says go and the “bed ready” wire is on |
| 8 | Teensy | Turns the laser off and reports “layer done” |
| 9 | Pi | Saves the layer number, turns off “bed ready” and starts again |

The laser needs two separate yeses, one from the Pi and one from the wire. One confused program can’t fire it at a moving roller.

A layer should take about 20 seconds. The roller needs 12 seconds to cross and return at 60 mm/s, the wait is 3 seconds, and drawing 20 cm² of parts takes about 6. This is an estimate, not a measurement.

## How each part is controlled

### Laser and mirrors

- The app turns each layer into a list of lines. Each line has a start, an end, a speed and a power.
- The Teensy turns each position into two voltages between -5 and +5 V, one for each mirror. It applies the correction from the card test.
- The same loop sets the laser power, so the beam and the mirrors stay in step.
- The laser turns on slightly after the mirrors start and off slightly after they stop. Those are the laser delays.

### Beds

- **Screw: 2 mm per turn (TR8x2) on both beds.** A 0.1 mm layer is then exactly 10 full motor steps, and the 0.12 mm feed is 12.
- **Backlash: a spring nut, and one direction only.** During a print the build bed only moves down and the feed bed only up. Before layer one, each bed takes up its slack in that direction.
- **Smoothness:** 16 microsteps, spreadCycle mode and interpolation off, as [Klipper advises for accuracy](https://www.klipper3d.org/TMC_Drivers.html). No reduced holding current. No flexible coupler on the screw.
- Microsteps smooth the motion, but layers should not depend on them. At 16 microsteps each one has [about 10% of the holding torque](https://hackaday.com/2016/08/29/how-accurate-is-microstepping-really/).
- Each bed homes downwards to an optical slot sensor, so homing never pushes powder out. The system design homes upwards.
- The roller keeps its two parking switches, and the doors and levers keep theirs.

### Roller

- Two motors move the left and right ends together. Each side has its own parking switch, so the roller stays straight.
- It travels 360 mm, from its parking spot, over both beds and past the overflow slot.

### Heat

- Klipper switches each heater to hold its own temperature: lamps, two walls and two pistons.
- The lamps follow the infrared sensor that looks at the powder surface. That sensor must be compared with a second thermometer first, because its reading depends on the powder.
- The heat goes up in steps, and it comes down slowly at the end.

## The messages

| From and to | How | Example |
| --- | --- | --- |
| App to Pi | Your home network | “Here is the job”, “pause”, “what layer are you on?” |
| Pi to Octopus | [Moonraker](https://moonraker.readthedocs.io/en/latest/external_api/printer/) and Klipper | `LAYER DROP=0.1 FEED=0.115 SPEED=60` |
| Pi to Teensy | USB cable | “Layer 42, 3,120 lines, check number 8F21”, then “go” |
| Octopus to Teensy | One wire | On means the roller is parked |
| Teensy to Octopus | One wire | On means the laser is drawing |

The `LAYER` command and the USB messages are ours to define. The examples show the idea, not a finished format.

## When something goes wrong

**Wires protect you first, and software second.** The first four rows work even if every program has crashed.

| Problem | What stops it | Then |
| --- | --- | --- |
| Laser door opens | A switch cuts the laser’s power | The print pauses |
| Red button pressed | Cuts power to the lamps, motors and laser | The print is lost |
| A heater gets stuck on | Heat switches cut the walls at 180 °C and the hood at 200 °C | The print stops |
| Bin lever moves while hot | A switch cuts that bin’s wall heater | Klipper also turns off its motor |
| Pi or USB cable stops talking | The Teensy turns the laser off by itself in a fraction of a second | The print pauses |
| Mirrors stop while the laser is on | The Teensy turns the laser off | The print stops |
| Roller misses its parking switch | “Bed ready” never turns on, so the laser can’t fire | The print pauses and asks you |
| Surface too cold or too hot | The Pi holds the next layer | It continues when the heat is right, or cools down |
| Your Mac closes | Nothing. The Pi keeps printing | Reopen the app to see it |
| Power cut | Everything turns off | The print is lost, because the bed cools too fast |

A pause keeps the heat on and the laser off. After a few minutes the top layer may have changed too much, so the app should warn you before you continue.

A stuck mirror motor is a real gap. The Teensy knows where it told the mirror to go, not where the mirror is. If the mirror driver has a fault or position output, wire it to the Teensy.

## The full tuning cycle

Do these in order, because each step relies on the ones before it. The pass marks are proposed targets, not measured limits of Tenth. You need feeler gauges, a straightedge, calipers and a second thermometer.

| Step | What you do | Passes when |
| --- | --- | --- |
| 1. Safety switches | Open the laser door, press the red button, unplug the laser board | Each turns the laser off |
| 2. Home the beds | Home each empty bed 10 times, checking with feeler gauges | The same blade fits every time |
| 3. Bed travel | Move each bed 20 mm and measure with calipers | 20 mm within 0.05 mm |
| 4. Roller level | Shim both roller arms with a feeler gauge | Ends differ by under 0.05 mm |
| 5. Spreading | Spread cold layers, adjust feed amount and speed | 10 layers with no bare patch |
| 6. Heaters | Run Klipper’s automatic heater tuning, one heater at a time | Each holds within 2 °C |
| 7. Surface sensor | Compare it with a thermometer in the powder | Agree within 2 °C |
| 8. Laser focus | Burn lines at different heights | Line about 0.3 mm wide |
| 9. Size and shape | Burn a 90 mm square and dot grid on card | Square within 0.1 mm |
| 10. Laser delays | Burn corner patterns | No burnt dots, gaps or tails |
| 11. Surface temperature | Heat spread powder until it starts to cake, then back off | 30 layers stay loose and flat |
| 12. Laser heat | Print squares at different power and speed | One is solid, sharp and not yellow |
| 13. Strength | Print bars flat and upright, then break them | Upright bar doesn’t snap along layers |
| 14. Shrink fix | Print and measure a 50 mm cross with a post | All sizes within 0.2 mm |
| 15. Smallest gap | Print the gap test | Smallest clean slot, plus 1 mm, is your gap |

Steps 1 to 11 need no finished prints. Steps 12 to 15 each need a warm-up and a cooldown of several hours.

**Repeat only what changed.** New powder means steps 11 to 15. A moved laser or mirror means steps 8 to 10. A refitted bed means steps 2 to 4.

## What to build, in order

Steps 1 to 3 need no printer parts.

1. **A pretend printer.** A program that acts like the Pi and both boards, so the app can be built and tested now.
2. **The Print screen and the six setup steps** in the real app, working against the pretend printer.
3. **The print service** for the Pi, including pauses and faults.
4. **Klipper settings and commands** for Tenth: `LAYER`, warm-up, cooldown, `UNLOAD BUILD` and `UNLOAD FEED`.
5. **Teensy firmware**, tested on a measuring screen (an oscilloscope) with the laser unplugged.
6. **Moving test.** Full print cycle, cold, with no laser and no powder.
7. **Card test.** Laser on card, door closed, right eye protection for 450 nm.
8. **Heat test.** Full warm-up and cooldown with plain powder and no laser.
9. **First real print.** Small squares, then the gap test.

## Two traps in Klipper

- **It turns the heat off when idle.** After 10 minutes without a command, Klipper [turns off heaters and motors](https://www.klipper3d.org/Config_Reference.html#idle_timeout) by default. That would ruin a warm-up or cooldown, so Tenth’s settings must change it.
- **A command can’t stop halfway to check something.** Klipper [works out a whole macro before running it](https://www.klipper3d.org/Command_Templates.html). So the Pi’s print service waits for “layer done”, not the `LAYER` command. This differs from the system design doc, which has `LAYER` do the waiting.

## Still to decide

- Should both beds drop a little before the roller comes back, so it doesn’t rub the fresh layer?
- Which sensor will read the powder surface? Klipper’s settings guide has no entry for the MLX90614, so it needs a small add-on or a different sensor.
- Does the mirror driver have a fault or position output?
