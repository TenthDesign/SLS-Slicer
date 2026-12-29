# Unified CAD: Tenth bed core + CM-1 cooling module

**Open `Tenth_bed_CM-1_unified.step`** in Fusion 360, Onshape, SolidWorks or FreeCAD. It is one assembly with every
part named and coloured, in the machine frame. It replaces the separate CM-1 cartridge, piston and cooling-unit STEPs
and the bin_prints Z-drive check model.

| File | What |
|---|---|
| `Tenth_bed_CM-1_unified.step` | Pistons at home (felt / piston top level with the deck) |
| `Tenth_bed_CM-1_unified_lowest.step` | Both pistons at the bottom of their 115 mm travel |
| `preview_iso.png`, `preview_rear.png` | Front-right and rear views (cabinet frame hidden) |
| `preview_section.png` | Cut through both bins at y = 30 (the outlet centre line), build piston 60 mm down |
| `checks.txt` | Every overlap between parts at both poses, with the reason it is allowed, plus key clearances |
| `unified_assembly.py` | Builds all of the above: `python unified_assembly.py` (CadQuery, about 2 min) |

## What's in it (7 groups, about 100 parts)

- **build bin, feed bin:** FR4 bottom (2 layers), base gasket, 4 walls (pinwheel), 4 frame strips, frame gasket,
  tie rods + nuts, and the fixed Z-drive parts: guide rods + flanges, motor plate, motor, lead screw, wiper caps,
  home-switch bracket.
- **build / feed piston + Z carriage:** carriage, columns + flanges, piston base, spacer nuts, clamp bars, silicone
  wiper, piston top (air ring on the build piston), screws, heater pad, ceramic blanket. On the build piston, the
  CM-1 filter stack: screen, 400-mesh, PTFE felt.
- **deck:** MIC-6 430 × 300 with both bores, the overflow slot and the 4 dowels.
- **CM-1 outlet, hose and CM-200 cooling unit:** bulkhead + elbow under the build bin, the hot hose out through a
  grommet in the cabinet back panel, and the whole cooling unit on the table behind the printer.
- **reference:** the 2020 cabinet frame (posts and two rings), for position only.

## Where the parts come from

Nothing is drawn twice. Flat parts are the **same outlines and holes as the cut files** (`bin_prints/cut_parts.py`),
extruded to stock thickness. Printed parts come from `bin_prints/bin_prints.py`, CM-1 parts from
`cooling_CM-1/cad/build_cad.py`, and every height from `bin_prints/bed_params.py`. Change a number there, run the
script again, and the CAD and the cut files stay in step.

## Frame

x to the right, y to the back, z = 0 on the top face of the bin frame strips. Deck top z = 7.95. Bore centres:
build (85, 0), feed (-100, 0). Table (plinth bottom) z = -418.

## What the checks found

- **Fixed in the model: build columns are 169.8 mm, not 172.2.** The 2.4 mm filter stack raises the build piston, so
  with 172.2 mm columns the carriage hits the motor plate by 0.8 mm at full travel. Feed columns stay 172.2.
- Every other overlap is intended. The wiper's 0.6 mm seal against the bore, threads, pressed dowels and rods, and the
  hose on its barbs are each listed with the reason in `checks.txt`.
- Simplified: the heater pads and blanket are plain blocks. The felt is modelled flat; in reality it bows slightly
  over the mesh. The CM-1 outlet fittings still sit at the old 6.35 mm plate thickness, which is 0.35 mm off and harmless.
