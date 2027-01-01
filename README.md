<img src="docs/brand/tenth-slicer-icon.png" alt="Tenth Slicer icon: a block of sliced powder layers with a laser hatching the top one" width="96" align="right">

# Tenth Slicer

[![Tests](https://github.com/TenthDesign/SLS-Slicer/actions/workflows/tests.yml/badge.svg)](https://github.com/TenthDesign/SLS-Slicer/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/TenthDesign/SLS-Slicer?include_prereleases)](https://github.com/TenthDesign/SLS-Slicer/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Tenth is an open, affordable SLS (selective laser sintering) 3D printer for nylon powder. This repository holds its
slicer, Tenth Slicer, and the printer's design files.

Tenth Slicer turns 3D models (STL, OBJ, PLY or 3MF) into a print job for the printer: motor and heater moves for
Klipper, and laser paths for a separate laser controller. It comes as a desktop app for macOS, Windows and Linux, a
command-line tool and a Python library, built on the open-source [PySLM](https://pyslm.readthedocs.io) slicing library.

```text
load models -> pack the build -> slice into layers -> outlines + laser fill -> print job (Klipper + laser)
```

![Tenth Slicer with nine parts packed onto the plate, shown in 3D](docs/images/tenth-plate.png)

> **The printer isn't built yet.** Nothing here has run on a real printer. The Klipper files have only been checked
> offline. Print jobs keep the laser off unless you switch it on for that export, and the software handshake is not a
> safety system: the doors must cut the laser in hardware.

| Folder | What is in it |
| --- | --- |
| `src/`, `tests/`, `tools/`, `packaging/`, `install/`, `examples/` | Tenth Slicer |
| [`docs/PRINTER_JOBS.md`](docs/PRINTER_JOBS.md) | How a print runs, and the motor (Klipper) and laser files |
| [`docs/notes/`](docs/notes/README.md) | Design notes, every setting in plain words, how the app runs the printer |
| [`hardware/`](hardware/README.md) | Printer CAD, cut files, print files and the tuning guide |
| `design/front-end/` | Sources for the front end mockup |

## Get the app

**Download:** open the [latest release](https://github.com/TenthDesign/SLS-Slicer/releases/latest).

| Your computer | File |
| --- | --- |
| Mac with Apple Silicon (M1, M2, M3, M4…) | `Tenth-Slicer-macOS-AppleSilicon.dmg` |
| Mac with an Intel processor | `Tenth-Slicer-macOS-Intel.dmg` |
| Windows 10 or 11 (64-bit) | `XeroForm-Windows.zip` |
| Linux (x86-64) | `XeroForm-Linux.tar.gz` |

The Mac app needs macOS 15 (Sequoia) or newer.

**Easiest on a Mac:** paste this into Terminal. It downloads the right app for your Mac, checks it, puts it in
Applications and opens it. There's no security prompt, because a download made by Terminal isn't marked as coming
from the internet. Run it again any time to update.

```bash
curl -fsSL https://raw.githubusercontent.com/TenthDesign/SLS-Slicer/main/install/install-mac.sh | sh
```

**Or use the `.dmg`.** The app isn't signed by Apple yet, so macOS asks you to allow it once:

1. Open the `.dmg` and drag **Tenth Slicer** onto **Applications**. Wait for the copy to finish.
2. Open it from Applications. When macOS says it "could not verify" the app, click **Done**. Don't click
   **Move to Trash**: that deletes the app.
3. Open **System Settings ▸ Privacy & Security**, scroll down, click **Open Anyway** next to "Tenth Slicer was
   blocked", and confirm with your password. Since macOS 15, Control-click ▸ Open no longer skips this.

If there's no **Open Anyway** button, run this in Terminal, then open the app:

```bash
xattr -dr com.apple.quarantine "/Applications/Tenth Slicer.app"
```

**Windows:** run **XeroForm.exe** from the unzipped folder and choose **More info ▸ Run anyway** if Windows warns you.
Or install and update from PowerShell:

```powershell
irm https://raw.githubusercontent.com/TenthDesign/SLS-Slicer/main/install/install-windows.ps1 | iex
```

**Linux (x86-64):**

```bash
curl -fsSL https://raw.githubusercontent.com/TenthDesign/SLS-Slicer/main/install/install-linux.sh | sh
```

**From source** (any system with Python 3.11):

```bash
python3.11 -m venv .venv
.venv/bin/pip install -e ".[dev,gui]"
.venv/bin/xeroform-gui
```

The Python package and the `xeroform` command keep XeroForm's name.

## Use the desktop app

- **Parts:** add models or drop them on the window, and set copies per model. A warning icon marks a model with
  repairs or a likely units problem; hover it for details.
- **Plate:** every copy of every part in 3D, where it will be printed. Parts are packed as you add them. Drag a part
  to move it (it then stays there, and new copies are packed around it). Parts too close together or to the walls turn
  red, with the reason under the view, and a part outside the chamber stops the slice.
- **Pack all / Pack ticked:** look about 20 seconds for the tightest build by the parts' real shapes, tipping them
  over where that helps. A file with several free solids gets a row for each.
- **Orientation:** X/Y/Z angles or ±90° buttons, *Lay flat*, *Pick a face* and *Lowest height* (the fewest layers,
  the fastest and cheapest way to print a part).
- **Part settings:** give one part its own laser power, speed and hatch spacing.
- **Build settings:** grouped cards with a tooltip on each. The build volume starts as Tenth's, 95 x 95 x 115 mm.
- **Slice** (⌘R / Ctrl+R) runs in the background with progress and Cancel. Tiles show layers, build height, laser
  time, parts, packing, energy density and peak energy; the full report is under *Details*.
- **Layers** view: one layer from above with outlines, hatches, travel, scan order, a mm grid and a heat overlay.
  **Play laser** traces the layer in scan order; **Play layers** runs through the build like a flip-book.
- **Export print job** (⌘E / Ctrl+E) writes the folder for the printer (see [Print jobs](#print-jobs)). ⇧⌘E writes
  only the laser paths as `.cli`.
- **Projects** (`.xeroform`) save the parts, their orientation and own settings, every build setting, and where parts
  were placed by hand.
- **Undo and redo**, dark and light themes, and a daily update check (off under *Help*).

![The same build sliced: one layer from above, with outlines and laser fill](docs/images/tenth-layers.png)

### The heat estimate

The *Peak energy* tile and the heat overlay compare the laser energy each spot absorbs with the energy that melts one
layer of loose powder. About 1x just melts a layer, and the starting settings give about 6x. It is a rough 2D estimate
from placeholder powder values, not a temperature, so treat it as a comparison between settings until it's checked
against real prints.

## Print jobs

*Export print job* (or `xeroform --job FOLDER`) writes a folder with:

| File | What it is |
| --- | --- |
| `motion.gcode` | beds, roller and heat, for Klipper. It uses only `SLS_` commands, so it works with any board |
| `printer.cfg` | Klipper settings for the chosen board (BTT Octopus V1.1 or Manta M8P), made from the printer profile |
| `laser/` | mirror and laser moves: Tenth's own `.tls` format or GRBL-style G-code |
| `machine.json` | the printer profile, to edit and load again |
| `job.json` | what is in the job, with checksums |

A print runs like this:

1. Home, check the job fits the bins, wait for the feed bin to be filled.
2. Heat and soak, when temperatures are set.
3. 30 powder-only layers under the parts, then each layer: spread powder, wait 3 s for it to warm, hand the layer to
   the laser controller, wait for it to finish. Then 20 powder-only layers on top.
4. Cool slowly: every heater steps down 1 °C at a time, at 0.5 °C a minute, to 50 °C (about 4 hours from 170 °C).
5. Heaters off. Leave the bins shut until the powder is below 50 °C.

The laser is off (every power zero) unless the export switches it on, and it can only be switched on when Klipper
waits for the laser controller. Layer heights must be a whole number of motor steps. Details, settings and the wires
between the controllers are in [docs/PRINTER_JOBS.md](docs/PRINTER_JOBS.md); tuning is in
[hardware/TUNING.md](hardware/TUNING.md).

## Use the command line

```bash
xeroform model.stl -o model.cli --layer 0.1 --hatch-distance 0.2

# pack several parts and copies, and write a print job for Tenth (laser off)
xeroform bracket.stl gear.stl --copies 5 --build-volume 95 95 115 --job my-build

# the same for the Manta board, with real laser powers
xeroform bracket.stl --build-volume 95 95 115 --job my-build-2 --printer tenth-manta --laser-on

# an interactive layer preview to open in a browser
xeroform model.stl -o model.cli --preview model.html

# turn a model for the fewest layers, or by fixed angles (degrees about X, Y, Z)
xeroform model.stl -o model.cli --orient lowest
xeroform model.stl -o model.cli --rotate 90 0 0

# a model drawn in inches; print 3% bigger to make up for shrinkage; pull outlines in by half the laser spot
xeroform model.stl -o model.cli --scale 25.4 --shrink 3 3 3 --beam-offset 0.15

# a project saved in the app
xeroform build.xeroform -o build.cli
```

Run `xeroform --help` for every option. `python -m xeroform` works too.

### What the slicer does

- **Checks models:** repairs what is safe to fix (tiny holes, duplicate or inside-out faces) and lists it, refuses
  what it can't slice with a message saying why, and warns when the size suggests the wrong units.
- **Packs builds:** keeps the build as low as possible, packs by real shapes (a small part can sit inside a ring),
  keeps `--part-spacing` (3 mm) between parts and from the walls, and keeps every part liftable straight out.
- **Shrink fix:** grows each part about its own middle, so parts keep their place and their gap to the walls.
- **Scan order:** `nearest` (the default) cuts laser-off travel by 94-99% against PySLM's `raster` on test parts.
- **Reports** layers, build height, laser time (scanning only), fill energy density `P / (v × h)` in J/mm², packing
  density and the heat estimate.

## Use it from Python

```python
from xeroform import SliceConfig, slice_file, write_preview

layers = slice_file("model.stl", "model.cli", SliceConfig(layer_thickness=0.1, hatch_distance=0.2))
write_preview(layers, "model.html")
```

## How it's built

```text
src/xeroform/
  part.py         load, repair, check and place a mesh
  orient.py       rotations, lay flat, lowest build height
  slicing.py      part -> layers (the only PySLM -> Tenth Slicer translation)
  hatching.py     hatch and contour settings
  scan_order.py   order and direction of fill lines
  nesting.py      packing, and checks for parts placed by hand
  tightpack.py    Pack all: the tightest build by real shapes
  bodies.py       splitting a file into its solid bodies
  layers.py       the Layer / Contour / Hatch / ScanParams model
  laser.py        laser settings, path lengths, time estimate
  simulation.py   the heat estimate
  config.py       SliceConfig
  pipeline.py     runs the stages
  export/         the .cli writer
  job/            print jobs: printer profiles, boards, Klipper files, laser files
  preview.py      interactive HTML layer viewer
  summary.py      the text report shared by the command line and the app
  project.py      .xeroform project files
  gui/            desktop app
tests/            unit, pipeline, print job and headless GUI tests
packaging/        PyInstaller recipe and release notes
install/          one-line installers
```

PySLM is touched only in `slicing.py`, `hatching.py` and `part.py`, so the slicing backend can be swapped there.

## Development

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev,gui]"
.venv/bin/python -m pytest -q -p no:warnings      # GUI tests need QT_QPA_PLATFORM=offscreen on a server
.venv/bin/ruff check src tests tools packaging/xeroform_gui.py
.venv/bin/ruff format --check src tests tools packaging/xeroform_gui.py
```

Anything that changes `job/` output needs a test, because that output drives motors and a laser. Project rules are
in [CLAUDE.md](CLAUDE.md).

To publish a release, set `__version__` in `src/xeroform/__init__.py`, add it to [CHANGELOG.md](CHANGELOG.md), and
push a tag. GitHub Actions builds the app for macOS (Apple Silicon and Intel, `.dmg` and `.zip`), Windows and Linux,
checks each build starts and slices, and publishes them with `SHA256SUMS.txt`. A tag with a dash, like
`v0.2.0-beta.1`, is published as a pre-release:

```bash
git tag v0.1.1 && git push origin v0.1.1
```

## Status

Done: slicing, packing, orientation, scan order, mesh checks, the desktop app, print jobs for Klipper and two laser
formats, slow cooldown and warm-up waits, the heat estimate, and release builds with a Mac `.dmg`.

Open:

- **Hardware.** No Tenth has been built. Interlocks, E-stop, laser controller firmware, sensors and the full motion
  and heat cycle all need checking on the machine before motors or the laser run.
- **Laser values.** Power and speed are starting guesses until the laser is chosen and tuned on nylon.
- **Safety gaps found in review:** resuming after a bin is let down carries on without heat, Cancel and the door
  switches wait until warm-up ends, and the laser controller has no "abort this job" signal yet.
- **Code signing**, so the Mac and Windows warnings go away.

`trimesh` is capped below version 6 because PySLM 0.6 calls `Path.to_planar`, which trimesh has deprecated.

## Security

See [SECURITY.md](SECURITY.md) to report a vulnerability privately.

## License

Tenth Slicer is based on [XeroForm Slicer](https://github.com/oumarknt31/xeroform-slicer) by Oumar Kante and is
released under the [MIT License](LICENSE). The packaged apps include third-party libraries under their own licenses;
see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). No licence has been chosen for the `hardware/` design files yet,
so the MIT license covers the software only: treat `hardware/` as all rights reserved until one is added.
