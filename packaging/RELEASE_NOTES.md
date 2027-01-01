Tenth Slicer, the slicer for the Tenth SLS printer. It is based on
[XeroForm Slicer](https://github.com/oumarknt31/xeroform-slicer) by Oumar Kante. See
[CHANGELOG.md](https://github.com/TenthDesign/SLS-Slicer/blob/main/CHANGELOG.md) for what changed.

**This is the first release, and the Tenth printer isn't built yet.** Nothing here has run on a real printer. Print jobs keep the
laser off unless you switch it on for that export. The heat estimate is rough and its numbers aren't reliable yet.

## Mac

| Your Mac | File |
|---|---|
| Apple Silicon (M1, M2, M3, M4…) | `Tenth-Slicer-macOS-AppleSilicon.dmg` |
| Intel | `Tenth-Slicer-macOS-Intel.dmg` |

To check which Mac you have, open the Apple menu ▸ **About This Mac**: a "Chip" line means Apple Silicon, a
"Processor" line means Intel. The app needs macOS 15 (Sequoia) or newer.

1. Open the `.dmg` and drag **Tenth Slicer** onto **Applications**. Wait for the copy to finish.
2. The app isn't signed yet, so the first time macOS says it "could not verify" it. Click **Done**, not
   **Move to Trash**, which deletes the app.
3. Open **System Settings ▸ Privacy & Security**, scroll down to "Tenth Slicer was blocked", click **Open Anyway** and
   confirm. macOS won't ask again.

If there is no **Open Anyway** button, run this in Terminal, then open the app:

```bash
xattr -dr com.apple.quarantine "/Applications/Tenth Slicer.app"
```

## Windows and Linux

`XeroForm-Windows.zip`: unzip it, run **XeroForm.exe**, and if "Windows protected your PC" appears click
**More info** ▸ **Run anyway**.

`XeroForm-Linux.tar.gz`: `tar xzf XeroForm-Linux.tar.gz && XeroForm/XeroForm`

`SHA256SUMS.txt` lists the checksum of every file.

## Get started

Drop an STL, OBJ, PLY or 3MF model on the window (or click **Add models**), press **Slice**, then look through the
layers, the 3D stack and the build layout. **Export print job** writes the motor file for Klipper, the laser file and
the Klipper settings. Laser power and speed are starting guesses to tune.
