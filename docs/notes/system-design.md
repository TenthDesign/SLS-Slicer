# Tenth SLS PoC System Design (rev 2.1)

Dec 11, 2026 · @elisha Halperin

## Overview

Tenth is an SLS proof of concept with a 95 x 95 x 115 mm build volume. Rev 1 was the first full model, rev 2 made the bins and the overflow drawer come out by hand, and rev 2.1 (Nov 19) replaced the XY laser gantry with a galvo scanner. It follows the SLS4All approach: heated powder bed, roller recoater, 450 nm diode. The full machine is about $3,100 in parts plus about $70 shipping using donor and lab parts, and the powder bed alone (the bed-core order, built and tested first) is $187 (SLS\_PoC\_rev2\_Master\_Order.xlsx, prices checked Nov 25). The bins are built with hand tools: flat plates drilled from paper templates, printed Z carriages, FR4 bottoms cut by Wazer or saw.

*Image: Enclosed machine, front three-quarter view*

The rev1 CAD model had 392 bodies across 8 systems. It passes an interference check in five motion poses (recoater, laser and both pistons at their extremes).

| Spec | Value |
| --- | --- |
| Build area | 95.25 x 95.25 mm (the bin bore) |
| Z travel, build and feed | 115 mm each |
| Feed area | 146 x 95 mm, holds 1.76x the powder of a full 100 mm build |
| Layer height | 0.1 mm target |
| Materials | PA12 (hot zone up to 180 C) or TPU (lower temp) |
| Laser | 10 W optical, 450 nm diode, fixed, steered by a 40 kpps galvo through a glass window |
| Frame | 2020 extrusion, 545 x 535 x 690 mm plus feet |
| Power | 120 V AC for the lamps only, 24 V for motion and every heater (the walls have their own 24 V supply), 12 V for the laser |
| Controller | BTT Octopus V1.1 running Klipper, Raspberry Pi host |

What the donor Prusa MK3S and the lab cover:

| Donor or lab part | Where it goes |
| --- | --- |
| 2 Z motors with built-in TR8 screws | Feed and build bin drives (screws cut to 163 mm) |
| 6 x 8 mm rods (2 x 370, 2 x 330, 2 x 320) | All 8 bin rods: 172.2 mm columns and 169.8 mm guide rods |
| 4 LM8UU bearings | Z carriages |
| X, Y and E motors | Spares (the galvo replaced the laser axes); one backs up the recoater |
| 24 V 240 W PSU, belts, pulleys, idlers | Motion, piston heaters, fans; recoater drives |
| Lab NEMA17 40 mm motors, extrusion, Pi | Recoater traverse, frame, Klipper host |

Design rules used throughout:

- Nothing needs a mill. Plates are waterjet (Wazer) or hand cut and drilled from DXFs and 1:1 templates, brackets are printed, rods are cut to length. FR4/G10 is never laser cut: the fumes are toxic.
- Hot parts are kept off the cool ones: the deck sits on G10 standoffs, and each bin's drive hangs under an FR4 bottom plate. Belts, bearings and motors stay outside the hood.
- Everything that touches powder is sealed: a silicone wiper on each piston, gaskets at every joint, wipers on the piston columns.
- Each bin is a roll-out cartridge, so you can take out the build bin to dig out the part.

## Rev 2 at a glance

Rev 2 keeps every process part from rev1 and changes how you live with the machine: cartridges and the overflow bin come out by hand with no tools, and the frame is wrapped in a finished shell with the controls on the front. The CAD has 457 bodies, passes a clean interference check at 8 machine poses, and each drawer was swept along its whole removal path with nothing in the way. Current costs are in the Overview.

**Rev 2.1: galvo scanning.** The XY laser gantry is replaced by a galvo scanner: the laser is fixed and two mirrors steer the beam, so the spot moves at about 1,500-2,300 mm/s instead of 150-300 mm/s. That puts layer times in the range of commercial benchtop SLS, which a belt gantry can't reach. It also takes the gantry's 3 motors, 8 bearing blocks and belts away from above the hot zone. The trade is a new control board (Teensy 4.1 + 16-bit DAC) and new scan firmware, because Klipper can't drive galvos. See "Optics bay and laser" below and the galvo CAD package (SLS\_rev2.1\_galvo\_CAD).

*Image: Rev 2, closed: laser door with orange window, control column, light bar, full-width lower door*

| Area | Rev 1 | Rev 2 |
| --- | --- | --- |
| Cartridge mounting | Dropped 40 mm onto a U-shaped cradle (4 rails + 8 posts), 8 thumbscrews to the deck | Rolls on 4x 608 rollers along two 2020 rails; a lever turns an eccentric cam that lifts it 5 mm into the gasket; 2 dowels locate it |
| Deck support | Front and back supports crossed the front of the bay | Two end beams + one back beam on G10 standoffs; the front is open |
| Overflow bin | Sheet bin you reach in for | Printed drawer on two rails under the deck |
| Shell | Flat panels, exposed fans, loose e-stop, butt hinges | Radiused top, corner trims, plinth, slot grilles over every fan, internal fume filter |
| Controls | None on the machine | Control column: 3.5 in touchscreen, recessed e-stop, lit power button, USB-C, status light bar |
| Doors | Hinged panels, magnet catches | Concealed hinges; laser door solenoid-locked while the laser is armed; full-width push-to-open lower door |
| Cartridge housing | Open frame: rods, lead screw, carriage and motor exposed | Closed module: folded alu sleeve, printed front fascia with recessed grip and orange ID band, vented motor cover |

The U-shaped extrusions along the bottom of rev1 were that cradle: four short rails and eight 50 mm posts the cartridge sat on. Rev 2 replaces them with the long roll-out rails.

## Rev 2 cartridge removal

Each cartridge rides on four 608 skate bearings in printed forks, two per side, rolling on a pair of 2020 rails that run front to back under the deck. Under the cartridge an 8 mm cam shaft runs front to back with two eccentric discs (2.5 mm offset). With the orange lever up, the cams push the motor plate up 5 mm: the frame gasket presses on the deck and two 6 mm dowel pins in the deck drop into holes in the bin frame, so it always returns to the same spot. Lever down, the cams drop, the rollers sit back on the rails, and the dowels clear by 1 mm.

Each cartridge is a closed module, not an open frame. A 1.5 mm aluminium sleeve, folded into a U with two bends, covers the sides and back from just under the bin frame down over the motor plate edge. A printed ASA fascia closes the front, with a recessed finger grip near the bottom and an orange ID band near the top. A printed, vented cover encloses the motor under the plate. Only the powder path is actually sealed: the frame gasket, piston wiper and base gasket. The housing keeps fingers out of the lead screw and keeps dust and stray powder off the bearings, and it is what you carry. The rollers and the two cam contact pads stay exposed underneath, like drawer runners. Fitting both housings meant moving the feed bin 6 mm left (to x -165) and the hood end 6 mm with it.

*Image: Build cartridge rolled out: closed housing, recessed grip, vented motor cover*

*Image: Cartridge bay with the skin hidden: both housed cartridges on their rails, build cartridge rolled forward, levers down*

Unloading takes a macro and four hand steps:

1. `UNLOAD BUILD` (or FEED) lowers that piston so the powder top sits 14 mm below the deck, parks the recoater over the other bin, and cuts heater power to that cartridge and disables its Z motor, so no current flows when the spring contacts open.
2. Open the lower door (push to release).
3. Flip that cartridge's lever down.
4. Pull the recessed grip on the front: the whole housed module rolls out; there is nothing to unplug, because the spring contacts let go as the lever drops, and slide the transit lid on.

The overflow bin is a printed drawer on two rails just under the deck, beside the build bin; it pulls straight out through the lower door with no lever. Going back in is the reverse: roll in until it stops, then lever up: the lift closes the spring contacts.

## Cartridge spring contacts

Each cartridge connects through 28 spring pins instead of a plug: rolling it in and lifting the lever makes every connection, with no wires to handle.

1. A 44 x 44 mm pad board (blank PCB, copper scored into a 6 x 6 grid of pads on a 5.08 mm pitch) is screwed face up, on 4 M3 heat-set inserts, to a tab printed on the rear of the motor plate, the coolest part of the cartridge.
2. A pin board, with P75 spring pins in R75-2W sockets (1.35 mm holes, collars soldered to the islands, wires on the socket tails), hangs under a printed pin carrier on the machine directly above it, pins pointing down. An M4 jack screw in the carrier sets the height. The carrier is still to be designed.
3. Lever down: the cartridge sits 5 mm low and the pin tips are about 3.5 mm clear, so it rolls in and out touching nothing.
4. Lever up: the cam lifts it 5 mm. The deck dowels locate it in the first 1 mm, then the pads press straight up into the pins (about 1.5 mm of compression). Nothing slides, so powder isn't smeared across the pads.

Pin map, seen from above, rear row first. Both cartridges use the same map.

| Row | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 (rear) | W+ | W+ | W+ | W+ | P+ | P+ |
| 2 | W− | W− | W− | W− | P− | P− |
| 3 | A1 | A1 | A2 | A2 | B1 | B1 |
| 4 | B2 | B2 | HM | HM | TW | TW |
| 5 | TP | TP | PE | spare | spare | spare |
| 6 (front) | PE | spare | spare | spare | spare | spare |

W+ and W− are the wall heater's + and −, P+ and P− the piston heater's, A1/A2 and B1/B2 the two Z motor coils, HM the home switch, TW the wall thermistor, TP the piston thermistor, and PE the earth bond to the cartridge metal (static from nylon powder). Each heater has its own return because the Octopus heater outputs and the wall MOSFET modules both switch the − side: a shared return would let either one switch on both heaters. The 8 spares take the cooling-test thermistors later.

- **Everything on a cartridge is 24 V.** The wall pads changed from 120 V to 24 V so mains never reaches a cartridge. They run on their own 24 V 350 W supply and two MOSFET modules; the SSRs drop to one, for the lamps.
- **Current:** each pin is counted at 1.5 A, so each wall heater (up to 5 A) gets 4 pins each way and each piston heater (about 1.3 A) gets 2 each way.
- **Lever switch:** a spare V-153 on the machine, pressed only in the last 0.5 mm of the lift, opens as soon as the lever starts down, before the pins let go. Its NO contact sits in series with the wall MOSFET module's signal, so it cuts that cartridge's wall heater in hardware. A second V-153 beside it, on a Klipper endstop input, tells Klipper to disable the Z motor. One switch can't do both, because the Octopus heater outputs switch the − side. That uses all 10 switches in the pack: 2 home, 2 park, 2 door, 4 lever. The UNLOAD macro is still the rule; the switch is the backup.
- **Lever force:** at roughly 1-1.5 N per pin the contacts push down about 30-40 N per cartridge. Check the lever still stays up (over-centre or a detent).
- **Files:** `bin_prints/spring_contacts.py` makes the DXF and a 1:1 drilling template. Measure a pin's stroke, set STROKE and run it again. At the default 2.3 mm stroke (P75-H2: 16.5 mm free, 14.2 mm pushed in) the pins work 1.49 mm compressed (about 2/3 of the stroke) and clear the pads by 3.51 mm with the lever down. Generic P75-A2 pins push in to 13.8 mm instead ([Adafruit](https://www.adafruit.com/products/2428)). Load them straight along their axis: side load is the most common cause of early pogo-pin failure ([Promax](https://promaxpogopin.com/blog/pogo-pin/pogo-pin-design/)).

*Image: Service pose: both doors open, build cartridge and overflow bin pulled out*

## Rev 2 enclosure and controls

The shell is 3 mm ACM panels over the 2020 frame, with printed ASA corner trims, a radiused top, and a black plinth that hides the levelling feet. Nothing functional is loose: fans sit behind slot grilles with printed shrouds, and the fume line runs to a HEPA + carbon filter box inside the left side.

*Image: Control column: touchscreen, recessed e-stop in its guard ring, power button, USB-C*

- **Laser door (upper):** orange OD5+ acrylic window, recessed pull, concealed hinges that open about 105 degrees. A 12 V solenoid lock holds it shut while the laser is armed, and an interlock switch in series with the laser relay coil cuts the laser in hardware if it opens.
- **Lower door:** one full-width panel under the laser door and the control column, push-to-open with a magnet catch. Its interlock pauses the motors. Both cartridges and the bin come out through it.
- **Control column:** right of the laser door. Touchscreen running KlipperScreen, e-stop recessed in a guard ring so it can't be bumped, lit power button, USB-C for jobs.
- **Light bar:** a WS2812 strip behind an opal diffuser between the doors, for machine state (heating, printing, done, fault).
- **Rear:** IEC C20 16 A inlet, the 15 A breaker, and USB and Ethernet pass-throughs in a printed bezel. The lit front button switches the contactor.

The hinge base blocks are placeholders sized for a typical thin-panel concealed hinge. Match them to the hinge you buy before cutting the door panels.

## Sealed powder module

The simplest bed that is sealed and still moves powder is a square box of flat plates with a wiper-sealed piston inside and a closed bottom plate. Four 1/8 in 6061 walls stand in a pinwheel between a frame of four 1/4 in strips on top and an FR4 bottom plate, squeezed by four M5 tie rods and sealed with silicone. Powder can only leave through the top opening, which the recoater feeds and the hood covers. Nothing slides through a wall, so there is no slot to leak. The pictures in this section still show the rev1 tube bins; the flat-plate build is in the Powder Bin Assembly Guide and bin\_prints.

*Image: Section through feed (left) and build (right) cartridges, hood, lamps and laser gantry*

Parts per cartridge, top to bottom:

1. Deck plate. 6.35 mm MIC-6 cast plate (flat as delivered), 430 x 300 mm. Openings are cut exactly to the bin bore so there is no ledge for powder to sit on. An overflow slot sits at the far end, and two 6 mm dowels per bin locate the frames.
2. Frame + gasket. Four 6.35 mm 6061 strips round the bore, built upside down on glass so their top face is flat. A 1.5 mm silicone gasket seals it to the deck when the cam lifts the bin 5 mm.
3. Walls. 3.175 mm 6061, 142.7 mm tall, in a pinwheel: build bore 95.25 x 95.25 mm, feed 146.05 x 95.25 mm. Silicone fillets seal the inside corners.
4. Piston. A 6.35 mm 6061 top plate (88.9 mm square for the build bin), a 1.5 mm silicone wiper 0.6 mm oversize per side under 1/8 in clamp bars, an optional 24 V pad, a folded ceramic blanket filler, and a 3 mm FR4 base plate. Printed TPU wipers do the cold tests.
5. Bottom plate + gasket. Two layers of 3 mm FR4/G10 (6 mm) close the box and keep the heat out of the drive. The two 8 mm piston columns pass through wipers in printed caps, so any powder that gets past the piston stays inside.
6. Z drive below the bottom plate (next section), ending in the motor plate and the spring-contact pad board. The whole stack is one removable cartridge.

*Image: Build piston head, exploded: top plate, felt seal, clamp ring, heater, insulation, standoffs, base plate*

One layer, in order:

1. Build piston drops 0.1 mm.
2. Feed piston rises 0.115 mm. That is 1.76x the layer's volume, so the roller always pushes excess.
3. The roller sweeps from the park position across the feed, over the build, and past the overflow slot. Excess falls into the overflow drawer beside the build bin.
4. Roller returns to park, then the laser scans the layer.

After a print:

1. Let the cake cool slowly with the heaters ramped down.
2. Run UNLOAD BUILD, open the lower door and put the build bin's lever down.
3. Roll the bin out and slide the transit lid on. The overflow drawer pulls out separately.
4. Push the piston up to lift the cake out for depowdering, P100 mask and gloves on.

## Z piston drives

Each piston rides on two 8 mm guide rods with LM8UU bearings. A Prusa Z motor with its built-in TR8 screw sits underneath and pushes it up through two 8 mm columns. The guide rods set position; the wiper only seals. That avoids fighting between the bin walls and the bearings.

*Image: Deck, both cartridges and Z drives*

- Carriage: printed PETG (100 %, 5 walls) with two LM8UU zip-tied in tall bosses, printed pinch clamps for the columns, and the Prusa brass TR8 nut underneath on 4 M3 nuts in side slots (no heat-set inserts).
- Guide rods: 2 x 8 mm, 169.8 mm long, held by SHF8 flanges screwed (M5 x 8) into the tapped lower FR4 layer, tips seated 2 mm into sockets in that layer, and by pinch clamps in the printed motor plate. The upper layer carries only the tie-rod and column holes, so powder can't reach a screw.
- Columns: 2 x 8 mm, 172.2 mm long (sized for the 6 mm FR4 bottom), from the carriage clamps to SHF8 flanges under the piston base. Build at x = ±25 mm, feed at x = ±40 mm.
- Lead screw: cut the Prusa screw to 163 mm so its tip never reaches the bottom plate.
- Homing: a V-153 under the bottom plate triggers when the piston top is flush with the deck (7.9 mm above the frame top). After that the pistons only move relative to home. CAD check: no collisions over the 115 mm stroke for either bin.
- Connector: none to plug. 28 spring pins on the machine press onto a pad board behind each cartridge's motor plate during the cam lift (see Cartridge spring contacts).

Resolution check: the Prusa screw advances 8 mm per turn. A 0.1 mm layer is 2.5 full steps, or 40 microsteps at 1/16. That works for a proof of concept. TR8x2 screws ($10 a set) would give 10 full steps per layer, and the carriage takes either nut.

## Recoater

A 16 mm stainless roller spreads each layer. It always counter-rotates, and that needs no extra motor: a 20T pulley (8 mm bore) on the roller axle rides under a GT2 belt that is anchored at both ends of the deck. The roller's surface moves 1.26x faster than the carriage (it was 1.57x with a 16T pulley, but no 16T pulley comes with an 8 mm bore), opposite to free rolling, in both directions.

*Image: Recoater on its rails over the deck*

- **Roller:** 304 stainless tube, 16 mm OD x 8 mm ID x 125 mm, locked to an 8 mm axle (326 mm) with retaining compound and two collars. It spans the full 95 mm width with 15 mm spare each side.
- **Arms:** a 6 mm aluminium plate each side, just outside the deck edge, carrying a 688ZZ bearing for the axle and two SCS8UU blocks on an 8 mm rail.
- **Rails:** 2 x 8 mm rods, 468 mm, on SK8 supports bolted to their own 2020 beams at y = +/-170 mm. They are separate from the hot deck, outside the hood.
- **Spin drive:** a bent bracket on the back arm holds two smooth idlers above the pulley. The fixed belt runs under them and over the pulley top (S-wrap), giving roughly 5 teeth of engagement.
- **Traverse:** one NEMA17 40 mm per side (lab stock; a Prusa motor is the spare), each with its own GT2 loop. Klipper runs them as a dual-motor axis, and homing each side to its own switch squares the roller automatically.
- **Stroke:** park at x = -244 mm to x = +116 mm (360 mm), fully clearing the feed opening and the overflow slot.
- **Height:** the axle bore in the arm is drawn as a slot, so the roller-to-deck gap can be shimmed to zero before the first layer.

Heat: the roller works inside the hood, but its axle leaves through a 14 mm gap at the bottom of each hood side wall. That gap is closed by a fibreglass cloth flap the axle pushes through. Bearings, belts and motors all stay in the cooler zone outside.

## Hood and thermal system

The hood is a 42 mm tall insulated box that sits on the deck over the feed, build and overflow. It holds the heat in with three layers: a 1.5 mm aluminium inner shell, 12 mm ceramic fibre board, and a 1 mm black outer skin. The laser looks in through a 6 x 6 x 1/8 in (152.4 mm) borosilicate window in the top.

*Image: IR lamp ring around the window, seen from below with the hood hidden; the laser beam passes through the middle*

| Heat source | Spec | Driven by | Sensor |
| --- | --- | --- | --- |
| 4 IR lamps around the window | R7s 78 mm, 150 W, 120 V (600 W total), polished reflectors | SSR 1 | MLX90614 surface IR + chamber thermistor |
| Build bin walls | 4 silicone pads, 24 V | MOSFET module 1 | Wall thermistor |
| Feed bin walls | 4 silicone pads, 24 V | MOSFET module 2 | Wall thermistor |
| Build piston | Silicone pad, 24 V | Octopus HE0 | Thermistor in piston |
| Feed piston | Silicone pad, 24 V | Octopus HE1 | Thermistor in piston |

- **Lamp layout:** two lamps run along X at y = +/-68 mm, and two run along Y at x = +/-68 mm. All four sit outside the laser's 95 mm field, so the beam never passes through a lamp or reflector.
- **Surface temperature:** an MLX90614 sits outside the front hood wall, looking at the powder through a 10 mm sight tube. That keeps it under its 125 C limit while the powder is hotter.
- **Hardware cutoffs:** KSD301 bimetal switches, independent of firmware: 180 C on each bin wall, in series with that wall's 24 V + line, and 200 C on the hood, in series with the lamps' AC live.
- **Insulation:** 12 mm foil-faced ceramic fibre blanket wraps both bins between the frame strips and the bottom plate.
- **Thermal breaks:** the deck sits on ten G10 standoffs, so the frame and rail beams stay cool.
- **Ports:** a purge inlet on the feed-end wall (for nitrogen later) and a fume exhaust on the overflow-end wall, hosed to a HEPA and carbon filter box on the back.

Cooling is just as important. The laser bay, the lower bay and the electronics bay each have their own fans, covered in the frame section below.

## Optics bay and laser (rev 2.1: galvo)

The laser is a 10 W optical, 450 nm diode. SLS4All's Inova MK1 uses the same class of laser for PA12, so the wavelength is proven ([All3DP](https://all3dp.com/4/can-this-open-source-sub-10k-sls-printer-bring-polymer-powder-tech-to-the-masses/)). **Since rev 2.1 the laser doesn't move.** It sits on a 6.35 mm aluminium optics plate above the hood, and a 40 kpps galvo scanner (the DT-40 class SLS4All also uses) steers the beam. Beam path: laser > 3x beam expander > f 250 mm plano-convex lens > X mirror > Y mirror > borosilicate window > powder. The picture below still shows the rev1 gantry; the rev 2.1 model and renders are in `SLS_rev2.1_galvo_CAD`.

*Image: Rev 2.1 side view: galvo 220 mm above the powder, scan cone to the 95 mm field corners through the hood window*

*Rev 2.1 galvo module, side view. The rev1 gantry picture below is kept for reference.*

*Image: Optics bay: XY gantry and diode laser over the hood window*

- **Working distance:** the Y mirror sits 220 mm above the powder. The field corners need 17° optical (8.5° mechanical) swing, well inside the galvo's ±12°. From the lens, the beam travels 250 mm to the field centre and 260 mm to a corner. Focus is set halfway, at 255 mm, which leaves ±5 mm against a \~±4.8 mm depth of focus. That is fine for a \~300 µm spot without an f-theta lens; the extreme corners run a slightly larger spot.
- **Mounting:** the optics plate (300 x 200 mm, cut from 1/4 in 6061) bolts to two 2020 beams spanning the frame, their top faces 179 mm above the deck. The galvo sits in a bent 6061 bracket with a 40 x 40 mm heatsink, X motor pointing up so it stays out of the scan cone. Printed PETG-CF saddles hold the laser, expander and lens on one beam line, 35 mm above the plate.
- **Speed and resolution:** expect 1,500-2,300 mm/s scanning (SLS4All measured \~2,350 mm/s; at 10 W the laser's power, not the mirrors, sets the useful speed). A 16-bit DAC over the 95 mm field gives \~1.5 µm steps, far finer than the \~300 µm spot.
- **Drift:** the galvo block must stay under 50 °C at its case. Position drift is about 8 µm per °C at this distance, so the block is heatsunk and kept on the cool side of the window.
- **Window:** borosilicate 3.3 passes 450 nm well and handles the heat. Keep it clean, because soot on the glass absorbs the beam and can crack it.
- **Cooling:** the module's own 40 mm fan, plus an 80 mm intake (filtered) on the left panel and an 80 mm exhaust on the right, both in the optics bay. The bay is sealed from the hood by the window, so laser air never mixes with hot chamber air.

**Control:** Klipper can't drive galvos, so a Teensy 4.1 does. The Pi slices each layer into vectors and streams them to the Teensy. The Teensy writes mirror positions through a 16-bit dual DAC trimmed to ±5 V, and it switches the laser PWM from the same loop so the beam stays in step with the mirrors. Klipper keeps the heat, pistons and recoater, and the two boards swap a layer-start / layer-done signal. The laser relay still runs through the door interlock and E-stop in hardware. The scan firmware and slicer are the largest new work in rev 2.1; SLS4All, OPAL and GalvOS are the starting points. A commercial controller (XY2-100) stays an option later.

## Frame, enclosure, airflow and safety

The frame is a 2020 box, 545 x 535 x 690 mm, built from about 14.9 m of extrusion: 4 x 690, 4 x 535 (rev2 roll-out rails), 12 x 505 and 8 x 495 mm. The rev1 cradle's 8 x 50 mm posts are gone. It has four levels: the bottom ring, a mid level at the deck (deck beams and recoater rail beams), the optics level that carries the galvo plate 179 mm above the deck, and the top ring.

*Image: Machine with panels and doors removed*

- Deck support: rev2 uses two end beams and one back beam on ten G10 standoffs, so the front is open for the bins. (Rev1 used two beams at y = ±140 mm.)
- Cartridge removal: each bin rolls on four 608 bearings along two 2020 rails under the deck. Lever down, it drops 5 mm and rolls out the lower door (see Rev 2 cartridge removal).
- Panels: 3 mm ACM (aluminium composite) on the sides, back and top, cut from DXF. The upper door frames a strip of OD5+ orange laser-safety acrylic for watching the optics bay. The lower door covers the bins and electronics.

| Air path | In | Out | Why |
| --- | --- | --- | --- |
| Optics bay | 80 mm fan + filter, left panel | 80 mm fan, right panel | Keeps the laser diode under about 40 C; filter keeps dust off the window |
| Lower bay | 80 mm fan + filter, back panel low | 80 mm fan, back panel high | Pulls heat off the Z motors and bin wraps |
| Electronics | 60 mm fan | Right panel vent | Drivers, SSRs, PSUs |
| Hood fumes | Purge port (filtered air or N2) | 3/4 in hose to HEPA + carbon box | Takes off PA12 fumes and fines |

Safety, built in:

- Upper door interlock breaks the laser's 12 V supply through a relay. Software cannot override it. Class 4 lasers need interlocked covers, and diffuse reflections are hazardous too ([OSHA](https://www.osha.gov/otm/section-3-health-hazards/chapter-6)).
- E-stop on the control column drops the 25 A contactor, which cuts AC to the lamp SSR and every PSU: 24 V motion, 24 V walls (LRS-350-24), 12 V laser and the galvo supply.
- KSD301 thermal cutoffs, independent of firmware: 180 °C on each bin wall in that wall's 24 V + line, 200 °C on the hood in the lamps' AC live. A MOSFET or SSR that fails shorted can't overheat anything past them. The KSD301 is rated for AC only (10 A 250 V), so on the 24 V walls a trip is treated as a fault and the cutoff is replaced. The piston pads (10-30 W) rely on 3 A fuses and Klipper's verify\_heater.
- Lever switches cut each bin's wall heater in hardware and tell Klipper to disable its Z motor before the spring pins open. UNLOAD first is still the rule.
- Laser-safety window rated OD5+ up to 532 nm, plus OD5+ 450 nm goggles (EN 207) in the order. A rough check for 10 W into a 7 mm pupil gives OD about 4 for a 0.25 s exposure, so OD5 is the floor and OD6+ is better ([EN 207 marking](https://www.lasermet.com/?p=1181)).
- Hood fume extraction runs whenever the heaters are on, through HEPA + carbon ([MIT EHS](https://ehs.mit.edu/wp-content/uploads/EHS_0240.pdf)).
- Fine powder: PA12 dust is explosible (Formlabs Nylon 12: minimum explosible concentration 40 g/m³, Kst 70 bar·m/s, [Formlabs](https://formlabs.com/support/Powder-flammability-and-combustion-of-selected-Formlabs-SLS-powders/)). Earth the bins and frame, never use compressed air, a broom or an ordinary shop vac, and wear a P100 (P3) mask, gloves and glasses when loading or depowdering ([EOS PA 2200 SDS](https://www.eos.info/var/assets/11_safety-data-sheets/Polymer%20Safety%20Data%20Sheets/PA2200%20Safety%20data%20sheet%20EN.pdf), [OSHA](https://www.osha.gov/publications/shib073105)).
- FR4/G10 parts are cut by Wazer or saw, wet or under a vacuum, never laser cut ([G10 SDS](https://www.gptindustries.com/wp-content/uploads/2022/01/G10-Safety-Data-Sheet.pdf)).

## Electronics, firmware and software

One BTT Octopus V1.1 ($64) runs everything through Klipper on a Raspberry Pi. Since the galvo, it uses 4 of its 8 driver slots (2 Z, 2 recoater) and all 5 thermistor inputs. A Teensy 4.1 drives the galvo and the laser. Everything mounts on a 3 mm aluminium plate inside the right side of the lower bay.

*Image: Electronics plate: Octopus, Pi, two PSUs, three SSRs, laser relay*

| Octopus output | Connected to |
| --- | --- |
| Drivers 0-1 | Feed Z, build Z (through the spring contacts) |
| Drivers 2-3 | Recoater left, recoater right |
| Drivers 4-7 | Spare (the galvo has its own drivers) |
| HE0, HE1 (24 V) | Build and feed piston heater pads, each on its own P+ and P− pins |
| HE2, HE3, BED | SSR control: lamps. MOSFET modules: build walls, feed walls, each through its cartridge's lever switch |
| T0-T3, TB | Piston x2, wall x2, chamber thermistors |
| Endstop inputs | 2 Z homes, 2 recoater parks, 2 lever switches, lower door (pause) |
| Spare 3.3 V GPIO | Layer start / layer done handshake with the Teensy, laser door solenoid relay |
| Fan outputs | Bay fans |
| Pi I2C | MLX90614 surface sensor |

Two things to prove early, before relying on them:

- Galvo timing: the Teensy must switch the laser PWM in step with the mirrors. Burn hatch lines and a 90 mm square on card through the window before trusting it. SLS4All, OPAL and GalvOS are the starting points; an XY2-100 controller is the fallback.
- Surface IR: I could not confirm a Klipper driver for the MLX90614. Plan to read it on the Pi over I2C and feed it to Klipper as a host-side sensor, or swap in a thermocouple, which Klipper does support.

Software still to write (next phase):

1. A slicer script (Python, trimesh) that slices an STL into layers and writes hatch vectors for the Teensy, with laser power, speed and hatch spacing as settings.
2. The Teensy scan firmware: vectors in over USB, mirror positions out through the 16-bit DAC, laser PWM from the same loop.
3. A LAYER macro: drop build 0.1 mm, raise feed 0.115 mm, sweep the roller, return, then hand the layer to the Teensy and wait for layer done.
4. A preheat macro that ramps lamps and walls to setpoint and holds before the first layer, and a cooldown ramp at the end.
5. UNLOAD BUILD and UNLOAD FEED, plus a lever-switch handler that cuts that bin's heaters and disables its Z motor if the lever drops first.

## Files delivered

The current files are SLS\_PoC\_rev2\_Master\_Order.xlsx (parts, prices checked Nov 25), bin\_prints (bin STLs, spring-contact boards, the airflow piston top, BUILD.md), SLS\_rev2.1\_galvo\_CAD, and the rev2 package for the frame, deck, hood and panels. The rev1 package below stays for reference only: never cut parts from its DXFs.

| Folder or file | What it is | Use it for |
| --- | --- | --- |
| step/SLS\_PoC\_rev1\_FULL.step | Whole machine, coloured, every part named | Open in Fusion 360 for review and your own renders |
| step/SYS\_\*.step | One assembly per system | Working on one system at a time |
| step\_parts/ | Single fabricated parts | Re-dimensioning, adding tapped holes |
| dxf/ | 32 flat parts (plates, gaskets, felt, panels) | Upload to SendCutSend or your waterjet |
| stl\_print/ | 11 printed parts | Slice and print |
| renders/ | 10 build-guide renders | Build guide, pitch deck, CIJE board |
| cad/ | Python CadQuery source | Change any parameter in core.py and rebuild |
| SLS\_PoC\_BOM\_rev1.xlsx | Summary, BOM, fab parts, printed parts, rod cut plan | Ordering and budgeting |

Rev 2 ships as its own package next to rev1, which stays untouched: `SLS_PoC_rev2_package.zip` (155 files: full and per-system STEP, 36 cut parts including the new ACM door, top and column panels and flat patterns for the two housing sleeves, 28 print STLs, 7 renders, the CAD source) and `SLS_PoC_BOM_rev2.xlsx`, which adds a Rev2 changes tab.

The model is fully parametric. To change a dimension, edit core.py, then run build.py, interfere.py (clash check), export\_all.py and render.py. Bought parts (motors, bearings, SK8, pulleys, lamps, boards) are modeled at datasheet dimensions. Treat them as fit checks, not manufacturer CAD.

## Open questions and next steps

The design is complete enough to order parts once these are confirmed. Each one is a single parameter or BOM line to change.

Confirm before buying:

- [ ] Prusa model. MK3S is assumed: Z motors with integrated TR8x8 screws, rods of 370/330/320 mm. Measure motor length and screw pitch.
- [ ] Extrusion in the lab: 2020 is assumed. Check profile and how much is on hand (about 14.9 m needed).
- [ ] Spring pins: measure the stroke of the pins that arrive and rerun spring\_contacts.py.
- [ ] Heater pads: the listings give no wattage. Meter every pad (W = 576 / R) and check the feed walls stay under 5 A.
- [ ] Laser module: 12 V, TTL/PWM, with a lens that can be set to collimated output for the expander.
- [ ] Powder. PA12 is on the Optional tab but not chosen. Choose the material and supplier, and get its SDS.

Risks to test early, cheapest first:

1. Wiper drag and contacts. Build one bin, run the Z motor through the spring contacts with powder in it, and watch for stalls and for contact readings that climb.
2. Cold recoat. Spread layers at room temperature and check that 0.1 mm layers are flat and the roller doesn't pick up powder.
3. Galvo timing. Burn hatch patterns on card through the window.
4. Heat soak. Bring the empty hood to temperature and log motor, bearing, contact-board and laser-bay temperatures.

Next steps:

1. Order the bed core ($187) and build and cold-test both bins (Assembly guide, stage 3).
2. Design the machine-side pin carrier and the mount for the two lever switches per bin.
3. Order the long-lead parts: laser, galvo set, MIC-6 deck plate.
4. Write the slicer, the Teensy scan firmware and the Klipper macros.
5. Photograph each stage next to its render as the build record.

## Sources

- [All3DP: SLS4All Inova MK1 (10 W 450 nm diode, open design)](https://all3dp.com/4/can-this-open-source-sub-10k-sls-printer-bring-polymer-powder-tech-to-the-masses/)
- [3DPrinting.com: SLS4All electronics (GATE1 galvo board)](https://3dprinting.com/news/sls4all-3d-printer-now-available)
- [Klipper forum: PWM update limits for lasers](https://klipper.discourse.group/t/pwm-scaled-to-toolhead-speed/25166)
- [Klipper docs: Using PWM Tools](https://www.klipper3d.org/Using_PWM_Tools.html)
- [SendCutSend: MIC-6 cast plate sizes](https://sendcutsend.com/materials/mic-6-cast-aluminum/)
- [Phillips Safety: Near VIS orange laser acrylic](https://phillips-safety.com/shop/laser/laser-safety-windows/acrylic-laser-window/near-vis-laser-protective-acrylic-sheet-orange/)
- [MLX90614 datasheet (sensor 125 C limit)](https://media.melexis.com/-/media/files/documents/datasheets/mlx90614-datasheet-melexis.pdf)
- Prices: see the Link and Note columns in SLS\_PoC\_rev2\_Master\_Order.xlsx.

* [OSHA Technical Manual: laser hazards](https://www.osha.gov/otm/section-3-health-hazards/chapter-6)
* [Lasermet: EN 207 goggle markings](https://www.lasermet.com/?p=1181)
* [Formlabs: flammability of its SLS powders](https://formlabs.com/support/Powder-flammability-and-combustion-of-selected-Formlabs-SLS-powders/)
* [EOS PA 2200 safety data sheet](https://www.eos.info/var/assets/11_safety-data-sheets/Polymer%20Safety%20Data%20Sheets/PA2200%20Safety%20data%20sheet%20EN.pdf)
* [Formlabs Nylon 12 White SDS](https://media.formlabs.com/m/3e03fcbef1f52585/original/-ENEU-Safety-Data-Sheet-Nylon-12-White.pdf)
* [OSHA: combustible dust bulletin](https://www.osha.gov/publications/shib073105)
* [MIT EHS: 3D printer safety](https://ehs.mit.edu/wp-content/uploads/EHS_0240.pdf)
* [G10 safety data sheet](https://www.gptindustries.com/wp-content/uploads/2022/01/G10-Safety-Data-Sheet.pdf)
* [Adafruit: P75 pogo pin dimensions](https://www.adafruit.com/products/2428)
* [Promax: pogo pin design](https://promaxpogopin.com/blog/pogo-pin/pogo-pin-design/)

- [Langir: KSD301 datasheet (AC ratings, mounting)](https://www.langir.com/wp-content/uploads/2019/03/snap-action-thermostat.pdf)
- [Omron: relay technical pages (DC arcing)](https://media.digikey.com/pdf/Other%20Related%20Documents/Omron%20Other%20Doc/Relay%20Technical%20Pages.pdf)
- [onsemi AND90158: MOSFET failure modes](https://www.onsemi.com/download/application-notes/pdf/and90158-d.pdf)
- [Klipper config reference: verify\_heater](https://www.klipper3d.org/Config_Reference.html)
- [Voron electrical guide: hot-plug, SSRs, crimps](https://docs.vorondesign.com/build/electrical/)
- [Mean Well: enclosed PSU installation (wire sizes, earth)](https://www.meanwell.com/Upload/PDF/Enclosed_Type_EN.pdf)
- [Newson Gale: static bonding standards](https://newson-gale.com/static-electricity/industry-standards-guidelines/)

## Revision history

| Date | What changed |
| --- | --- |
| Dec 11, 2026 | Each heater gets its own + and − spring pins (28 pins per bin). Final check against the parts list and the CAD. |
| Nov 30, 2026 | Columns 172.2 mm, pin stroke 2.3 mm, FR4 bottom holes split between the two layers, pad board on a tab of the motor plate. |
| Nov 25, 2026 | Flat-plate bins with FR4 bottoms, spring contacts, all bin heaters 24 V, printed Z carriage on LM8UU, 20T spin pulley, roll-out rails, safety notes with sources. |
| Nov 19, 2026 | Rev 2.1: galvo scanner instead of the XY gantry. |
| Nov 15, 2026 | Rev 1 and rev 2 design. |
