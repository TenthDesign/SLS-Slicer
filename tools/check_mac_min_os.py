"""Check that a built Mac app doesn't claim to run on an older macOS than its parts need.

    python tools/check_mac_min_os.py "dist/Tenth Slicer.app"

Every compiled part of the app records the oldest macOS it was built for. If the app's
Info.plist (LSMinimumSystemVersion) names an older one, macOS lets people open it there
and it fails with no useful message. This reads every Mach-O file in the bundle, prints
the newest requirement, and exits 1 if it is newer than the Info.plist's.

PySide6 and shiboken6 are the exception: their wheels are published for macOS 14 but
their files are stamped 26.0. They load on older systems (the release smoke test runs
them on macOS 15), so their stamp is reported but not held against the app.
"""

import os
import plistlib
import struct
import sys

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE  # big-endian on disk
LC_VERSION_MIN_MACOSX = 0x24
LC_BUILD_VERSION = 0x32
STAMPED_TOO_NEW = ("PySide6/", "shiboken6/")  # see above


def _version(packed: int) -> tuple[int, int]:
    return packed >> 16, (packed >> 8) & 0xFF


def _thin_min(data: bytes, start: int = 0) -> tuple[int, int] | None:
    """The minimum macOS of the 64-bit Mach-O image at `start`, or None if it has none."""
    if len(data) < start + 32 or struct.unpack_from("<I", data, start)[0] != MH_MAGIC_64:
        return None
    ncmds = struct.unpack_from("<I", data, start + 16)[0]
    off = start + 32
    for _ in range(ncmds):
        if off + 16 > len(data):
            break
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == LC_BUILD_VERSION:
            return _version(struct.unpack_from("<I", data, off + 12)[0])
        if cmd == LC_VERSION_MIN_MACOSX:
            return _version(struct.unpack_from("<I", data, off + 8)[0])
        if size <= 0:
            break
        off += size
    return None


def macho_min(path: str) -> tuple[int, int] | None:
    """The newest minimum macOS among the images in a Mach-O file (thin or universal)."""
    with open(path, "rb") as f:
        head = f.read(8)
        if len(head) < 8:
            return None
        if struct.unpack(">I", head[:4])[0] == FAT_MAGIC:
            count = struct.unpack(">I", head[4:8])[0]
            if count > 16:  # a Java class file shares the magic
                return None
            arches = [struct.unpack(">iiIII", f.read(20)) for _ in range(count)]
            found = []
            for _cpu, _sub, offset, _size, _align in arches:
                f.seek(offset)
                m = _thin_min(f.read(65536))
                if m:
                    found.append(m)
            return max(found) if found else None
        if struct.unpack("<I", head[:4])[0] != MH_MAGIC_64:
            return None
        f.seek(0)
        return _thin_min(f.read(65536))


def required_macos(app: str) -> tuple[tuple[int, int], str, list[tuple[tuple[int, int], str]]]:
    """(newest requirement, the file that sets it, stamped-too-new files) for a .app."""
    contents = os.path.join(app, "Contents")
    newest, where, skipped = (0, 0), "", []
    for root, _dirs, files in os.walk(contents):
        for name in files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                continue
            m = macho_min(path)
            if not m:
                continue
            rel = os.path.relpath(path, contents).replace(os.sep, "/")
            if any(part in rel for part in STAMPED_TOO_NEW):
                skipped.append((m, rel))
            elif m > newest:
                newest, where = m, rel
    return newest, where, skipped


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    app = argv[1]
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        claimed = f"{plistlib.load(f).get('LSMinimumSystemVersion', '10.0')}"
    claim = tuple(int(x) for x in (claimed.split(".") + ["0"])[:2])
    newest, where, skipped = required_macos(app)
    print(f"Info.plist says macOS {claimed} or newer")
    print(f"the app's parts need macOS {newest[0]}.{newest[1]} ({where})")
    for m, rel in sorted(set(skipped))[-1:]:
        print(f"not counted: {rel} is stamped {m[0]}.{m[1]} (its wheel is published for macOS 14)")
    if newest > claim:
        print(f"LSMinimumSystemVersion is too old: raise it to {newest[0]}.{newest[1]} in packaging/xeroform.spec")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
