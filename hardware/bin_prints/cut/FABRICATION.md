# Tenth bed core + CM-1: making the sheet and plate parts

Everything in this folder comes from `bin_prints/cut_parts.py`. To change a dimension, edit `bed_params.py` and run
`python cut_parts.py` again. The unified CAD (`../../assembly/`) uses the same outlines and holes, so a part that matches
these files also matches the model.

| File | What it is for |
|---|---|
| `Tenth_shop_pack.pdf` | Print this. Cover + drill chart, one cut layout per sheet, 1:1 drilling templates, filter-stack squares, CM-201 hole table |
| `sheets/*.dxf` | Each sheet with its parts laid out. Load into the Wazer or any CAM; pick layers by name |
| `parts/*.dxf` | One DXF per part at real size |
| `cut_list.csv` | Every part: stock, size, quantity, each hole with its position |
| `checks.txt` | Smallest hole-to-edge and hole-to-hole distance on every part (all pass) |

**48 pieces, 33 different parts, from 6 sheets** plus the CM-1 filter materials and the CM-201 base.

| Sheet (as ordered) | Parts | Used |
|---|---|---|
| 6061-T6 1/8 in, 12 × 24 in | 8 walls, 8 clamp bars | 73 % |
| 6061 1/4 in, 12 × 12 in | 8 frame strips, 2 piston tops | 47 % (a 300 × ~105 mm strip is left) |
| FR4/G10 3 mm, 300 × 300, sheet A | build bottom (2 layers), both piston bases | |
| FR4/G10 3 mm, 300 × 300, sheet B | feed bottom (2 layers) | |
| Silicone 1.5 mm, 300 × 300, sheet 1 | both frame gaskets, build wiper, build base gasket | |
| Silicone 1.5 mm, 300 × 300, sheet 2 | feed wiper, feed base gasket, 4 column washers | |

---

## 0. When the stock arrives

1. Measure each sheet's thickness at 4 places with calipers. Expect 3.18 (1/8), 6.35 (1/4), 3.0 (FR4), 1.5 (silicone).
   Write the numbers on the sheet. If the 1/4 plate is under 6.2 mm, tell me before drilling the piston tops: the blind
   holes are 5.0 deep.
2. Lay each sheet on a flat surface and look for bow. Use the flattest area for the piston tops and the walls.
3. Check the outside size is at least the layout size. The layouts keep 5 mm from every edge.
4. Leave the protective film on the aluminium. Mark on the film.

## 1. Print the pack

1. Print `Tenth_shop_pack.pdf` at **100 % / Actual size**, never "Fit to page". US Letter.
2. On every template page, measure the **50 mm bar** at the bottom. Within ±0.3 mm is good. If it's off, fix the
   printer setting; don't scale by hand.
3. The cut-layout pages are scaled (1:2 or so). They show where to cut, but don't measure from them.

## 2. Safety (read once)

- Safety glasses for every cut and every hole. Clamp the work; never hold a part that is being drilled.
- Aluminium: a drop of cutting fluid (or WD-40) when drilling and tapping. Deburr every edge and hole.
- **FR4/G10 is glass fibre.** Cut and drill it wet, or with a vacuum nozzle right at the blade. Wear an N95 or P100
  mask, gloves and long sleeves. Wipe up with a wet rag, not a brush. **Never put FR4 in a laser cutter** (toxic fumes,
  and it doesn't cut cleanly).
- Ceramic blanket sheds fibres: cut it outdoors with an N95 on, then wrap it in foil tape.

## 3. Cut the blanks

Each layout page shows the **rip cuts** (orange, numbered, with the distance from the bottom edge). Do the rips
first, then cross-cut each strip into parts. Cut on the waste side of the line and file to the line.

**1/8 in sheet** (2 rows of 142.7 mm tall walls)
1. Rip 1 splits the sheet into the two rows.
2. **Cut ONE build wall first** (98.43 × 142.7) and check it: square, right size. There is only about a quarter of a
   sheet to spare, so learn on one part.
3. Cut the rest. Then clamp each bin's 4 walls together and file or sand the long edges as one, so all 4 are the
   same height within 0.1 mm. Uneven walls leak powder at the gaskets.
4. The 8 clamp bars come from the block at the end of row B (4 thin rows, 12.7 mm wide).

**1/4 in plate**
1. Rips 1 to 4, then cross-cuts. 1/4 in is heavy work for a jigsaw: use a bandsaw, a metal blade in a circular saw,
   or the Wazer for the outlines.
2. The Wazer can cut the outlines and the holes **6 mm and up** (`CUT_HOLE_*` layers). Drill every hole under 6 mm by
   hand (`DRILL_*`, `TAP_*`, `BLIND_*`): a Wazer pierce in 1/4 in plate is slow and wanders.
3. The leftover strip (about 300 × 105) fits the phase-2 galvo bracket flat (105 × 70) but **not** the 300 × 200
   optics plate.

**FR4 sheets**
1. Cut each pair of bottom-plate layers 1 mm oversize, clamp the pair together, and sand both to size at once. Then
   the edges line up exactly.
2. Score-and-snap doesn't work on 3 mm FR4. Use a fine carbide blade with water or a vacuum at the blade.

**Silicone**: a new knife blade against a steel ruler on a cutting mat, one firm pass per line. Punch holes with a
hollow (leather) punch; don't drill silicone.

## 4. Drill and tap (all parts)

1. Cut the template out on its outline, glue-stick it to the part, and line the edges up.
2. Centre-punch every crosshair through the paper.
3. Pilot every hole at 2.5 mm, then drill to the size in the legend. Use a drill press if you can.
4. Tapped holes (pink): drill the tap size, then tap with fluid and back off every half turn.
   M3 = 2.5 drill, M4 = 3.3 drill, M5 = 4.2 drill. The cover page has the US drill sizes.
5. Blind holes (purple, dotted circle) need a depth stop. Set it on the full-diameter depth, not the drill tip.

## 5. Notes part by part

**Frame strips (1/4 in).** Drill with the **top (deck) face up**. Each template marks the BORE EDGE and the "corner
end". The strips go round the bin like a pinwheel: each one covers one tie-rod corner. Both side strips are the same
part. Front and back are the same strip except for the dowel: the **back** gets a round 1/4 in hole, the **front** a
6.35 × 10 slot. The slot runs **across** the strip, toward the back dowel, so a small spacing error can't bind. Make it
by drilling two 1/4 in holes 3.65 mm apart and filing between them.

**FR4 bottom plates (2 layers each).** Follow `BUILD.md` section 3 for bonding. The holes go in this order:
1. Clamp the UPPER layer on the LOWER, edges flush, REAR marks together. Tape the **UPPER template** on top and drill the
   shared holes through both layers at once: tie rods 5.5 and columns 9.0.
2. Build bin only: the **CM-1 outlet** (3/4 in = 19.05). Drill a pilot through both layers, then step-drill each layer on
   its own. A step drill grabs if it goes through two layers at once.
3. Separate the layers. Tape the **LOWER template** on the lower layer and drill the holes that are in the lower layer
   only: guide sockets 8.2, SHF8 M5 taps, wiper-cap M3 taps, switch M3 taps. The upper (powder) layer has no screw
   holes, so powder can't get into a thread.

**Piston tops (1/4 in).** The templates are **seen from below**: tape them on the underside. Every blind hole is
drilled from the underside.
- 8 × M4 blind holes: 3.3 drill **5.0 mm deep**, then a taper tap and a bottoming tap. The plate is 6.35 thick, so only
  1.35 mm is left above each hole. Stop early rather than break through.
- **Build top: the air ring.** 29 × 3.0 mm through holes on a 56.75 mm square. Three positions at the rear are left out
  for the heater leads. Deburr the **top face dead flat** afterwards (a fine file, then sandpaper on a flat block):
  the felt sits on it and any burr cuts it.
- **Thermistor holes (my choice, check before drilling):** 3.0 mm × 3 deep from below. Build: (-7.09, 28.38), one of
  the left-out ring positions next to the lead exit. Feed: (-12.7, 28.4). Before drilling, hold your heater pad on the
  plate and check that its leads exit on that side.
- The air ring replaces the 9 × 9 grid (CM-101) in the November CM-1 report. The ring keeps the holes off the 50 × 50
  heater pad. Use these files, not the report's drawing.

**Clamp bars (1/8 in).** M4 clearance holes 4.5. Long bars have 3 holes, short bars 1.

**Silicone.**
- Wipers are 0.6 mm bigger than the bore on each side. That is the seal, so don't trim them to fit.
- Punch the M4 holes with a 3/16 in (4.76) punch.
- Column washers: 20 mm round, with a 7.14 (9/32 in) punch hole that stretches over the 8 mm column.
- The ordered silicone is 1.5 mm and the CAD assumes 1.6. That's fine.

**CM-1 filter stack** (the page after the templates has 1:1 squares). From the top down:
1. PTFE felt **88.9 × 88.9**, the full plate size. Seal its border to the solid aluminium with RTV silicone.
2. 400-mesh stainless **80 × 80**.
3. Drainage screen, **2 layers of aluminium window screen, 80 × 80**. Never fibreglass screen: it's PVC-coated.
4. The air-ring piston top.

The mesh and screens stop 4.5 mm inside the edge so the felt covers them. Under the top: the 50 × 50 heater pad, then
the **46 × 46** ceramic blanket wrapped in foil tape.

**CM-201 cooling-unit base.** At 400 × 220 it doesn't fit the spare on the 1/8 in sheet. Use 12 mm plywood (M4 wood
screws or T-nuts) or buy a second 1/8 in sheet. Hole positions are in the hole table in the PDF and in
`parts/CM201_*.dxf`.

## 6. Rods: cut the build columns 2.4 mm shorter

The filter stack (2.4 mm) sits on top of the build piston, so the felt, not the plate, is level with the deck at home.
With 172.2 mm columns the carriage would have to home 2.4 mm lower, and at the bottom of its 115 mm travel it would
hit the motor plate by 0.8 mm. The unified CAD found this.

- **Build-bin columns: 169.8 mm** (the same as the guide rods). Each 370 mm Prusa rod still gives two pieces.
- Feed-bin columns stay 172.2 mm. Guide rods stay 169.8 mm.
- `BUILD.md` still says 172.2 for every column. Follow this note for the build bin.

## 7. Two holes that aren't in these sheets

- **Cabinet back panel:** a 22 mm hole for the hose grommet. Its position is in `assembly/checks.txt` (search for
  "back panel").
- **Build bottom plate outlet:** already in the FR4 files (3/4 in at (-30, 30) from the bore centre).

## 8. Not in this order

- **MIC-6 deck** (430 × 300 × 1/4) with its two bore cut-outs, 4 dowel holes (6 mm press fit) and the 22 × 100
  overflow slot. It's in the unified CAD; ask if you want a DXF for it.
- The rev2 5052 sleeve and hood.
- Spring-contact boards (copper board): `bin_prints/CUT_spring_contact_boards.dxf`.

## 9. Before assembly

- Lay every part out on the cut list (`cut_list.csv`) and tick it off.
- Dry-fit one bin: walls in the pinwheel, frame strips on top, the bore jig in the bore. Then go on to `BUILD.md`.
