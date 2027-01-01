# Changelog

## Unreleased

- New look: one blue accent, neutral surfaces and hairlines in place of the glass panels and apricot, and
  grey parts so that blue always means selected.
- Parts are drawn with their sharp edges and keep their real shape (thin frames no longer turn into blocks).
- Move parts in X, Y and Z with drag arrows or the keyboard; right-click a part to duplicate, remove or drop it.
- Parts with no place in the chamber wait beside the plate instead of disappearing.
- Build settings show a short summary; every control is behind "Show advanced settings".
- Arranging large models is several times faster.
- Advanced settings have a Spacing section (gap between parts, gap between laser lines) and a tightest packing
  option. A packed build packs itself again when the gap changes.

## 0.1.0 (2026-12-31)

First Tenth Slicer release. The Mac app also comes as a .dmg.

- The heat estimate gives energy against what melts one layer (about 5.8x at the
  starting settings), not a temperature. The old peak of ~820 °C came from
  putting a whole layer's energy into one sheet of loose powder with no latent
  heat, plus a coarse grid. The overlay is no longer drawn upside down.
- Shrink fix grows each part about its own middle, so parts keep their place
  and their gap to the walls, and the grown size is what has to fit.
- A part placed by hand partly outside the chamber stops the slice.
- Klipper: a pause left from an earlier job is cleared at the start; unloading
  is refused while a job is paused for a scan; a bin let down stops the job
  first; laser_done has a pull-down; RESUME moves the beds slowly; a profile
  with no heater sensors still gives a printer.cfg Klipper starts with.
- Profiles refuse heater limits above 250 °C or not a number, odd heater names,
  odd laser delays, and switching the laser on without the handshake. Scan
  times count the laser controller's delays.
- The window says Tenth Slicer, and settings it has no field for (units,
  contour counts) are kept when a project is saved.

- Print jobs now cool down slowly: after the last layer every heater steps down
  1 °C at a time, at 0.5 °C a minute, to 50 °C (`process.cool_rate`, `open_temp`).
- A 3 s wait after spreading each layer with parts, so the fresh powder warms
  before the laser starts (`process.spread_wait`).
- 30 powder-only layers under the parts and 20 over them, up from 10 and 5.
  One feed bin then holds 89 mm of parts at 0.1 mm layers.
- Fixed: the macOS release build looked for XeroForm.app, but the app is now
  Tenth Slicer.app.
- **Fixed: parts printed one layer short.** Layers are now cut through their
  middle, so a 10 mm part gets 100 layers of 0.1 mm, not 99.
- *Calibration* settings: a laser spot offset, and a separate shrink fix for X,
  Y and Z (`--beam-offset` and `--shrink` on the command line). All off by default.
- *Export print job* writes a folder with the motor file for Klipper, the laser
  file for a separate laser controller, and the Klipper settings for the printer.
  Printers are small JSON profiles; two boards and two laser formats are built in.
  Layer heights that aren't whole motor steps are refused. The laser is off unless
  switched on for that export. See docs/PRINTER_JOBS.md.
- A model file is split into its free solid bodies, one row each, also when they
  sit inside a box or shell. Solids that touch stay together.
- *Pack all* and *Pack ticked* find the tightest build by the parts' real shapes,
  tipping them over where that helps (*Tip parts over to fit more*). Unticked
  parts stay where they are. Parts never lock together or land in a closed hollow.
- A new look: soft pastels, light by default, with a matching dark theme. Every
  part has its own colour, the same in the list and on the plate.
- Leaner window: the selected part's tools and the build settings are two tabs,
  and the numbers of a slice appear once there is a slice.
- A body too big for the printer is named once and left out; the others are
  still laid out (the app used to retry for ever).
- Scrolling the settings no longer changes the number under the mouse.
- The build volume starts as the Tenth printer's, 95 x 95 x 115 mm.

## Before Tenth Slicer

Tenth Slicer started from XeroForm Slicer by Oumar Kante. Its releases were:

### XeroForm 0.4.0 (2026-10-18)

- The plate in 3D: every copy of every part where it will be printed. Drag a
  part to move it, click a face to lay the part flat on it (*Pick a face*), and
  *Arrange* to pack everything again. Parts too close together or to the walls
  turn red, with the reason under the view.
- Packing goes by the parts' real shapes, not their bounding boxes: parts sit
  inside rings and cups and in the corners of brackets. Builds of irregular
  parts come out up to a third lower. Parts placed by hand stay put and new
  copies are packed around them.
- Parts can have their own laser power, speed and hatch spacing (*Part
  settings*).
- Undo and redo for every change to the parts and settings.
- XeroForm says when a newer version is out, with the command that updates it
  (once a day; can be turned off under *Help*).
- Shells that touch or overlap are sliced as one solid instead of as a tangle
  of outlines; cavities modelled as inside-out shells stay hollow.
- The command line slices a saved project: `xeroform build.xeroform -o build.cli`.
- Projects save the parts' own settings and the places of parts placed by hand.

### XeroForm 0.3.0 (2026-10-18)

- Orient parts in the app: X/Y/Z angles, ±90° turns, *Lay flat* (rests the
  part on its largest flat face, then the next), *Lowest height* (fewest
  layers) and *Reset*, with a 3D preview and live size and layer count.
- `--orient lowest` and `--rotate X Y Z` on the command line.
- Orientation is saved in project files.

### XeroForm 0.2.0 (2026-10-17)

- The Python package is now `xeroform` (`import xeroform`, `python -m xeroform`).
  The `slicerkit` commands and `.slicerkit` project files are no longer
  supported; re-save old projects as `.xeroform`.
- The header shows the project's folder name instead of its full path.
- The Linux installer registers the app icon with the desktop.
- Screenshots in the README, security policy and bug report template.

### XeroForm 0.1.1 (2026-10-17)

- The one-line installers wait for you to quit a running XeroForm before
  updating, instead of closing it and losing unsaved work.
- Updates replace the app in one step, so a failed update leaves the old
  version working.
- Installers verify each download against `SHA256SUMS.txt` and no longer use
  the rate-limited GitHub API.
- The Mac installer picks the Apple Silicon build even when Terminal runs under
  Rosetta. The Linux installer refuses unsupported processors and adds an icon.
- Release files have stable names, for example `XeroForm-Windows.zip`.
- MIT license, third-party notices (also inside the app), this changelog.
- Screen-reader names for icon-only buttons; slightly larger small labels.

### XeroForm 0.1.0 (2026-10-17)

First release: slicing, laser settings, scan order, nesting, HTML preview,
command line and the XeroForm desktop app for macOS, Windows and Linux.
