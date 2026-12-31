"""One uploaded file per print: the Tenth job bundle, ``name.tenthjob``.

What it is
----------
A zip archive (deflate) holding exactly these members, in this order:

    manifest.json        what is in the job, and the SHA-256 of every other member
    machine.json         the printer profile the job was sliced for (MachineProfile.to_dict())
    process.json         layer and feed step, temperatures, and one row per powder layer
    layers/00001.vec     the laser moves of scanned layer 1, then 2, 3 ... with no gaps

The host (the print service on the Pi) opens it with ``Bundle.open``, which refuses anything that is not
exactly what ``write_bundle`` makes, then reads one scanned layer at a time with ``read_layer``.

Why one zip and not a folder of files
-------------------------------------
* Atomic upload. One file either arrived whole or it did not. A folder can half-arrive: a new motion file
  next to an old laser folder is a print that drives the beds for one job and the mirrors for another
  (the folder job from job/build.py has to warn "use motion.gcode and laser/ from the same job"). Here the
  manifest lists the SHA-256 of every other member, so parts of two jobs cannot be mixed.
* One checksum. ``Bundle.sha256`` is the SHA-256 of the whole file, the single number an uploader sends
  along to prove the transfer, the way Moonraker's upload endpoint takes a ``checksum`` (SHA-256) field
  and answers 422 on a mismatch.
* Streamable per layer. Each scanned layer is its own member, stored in print order with its size and
  CRC in the local header, so the host reads, checks and sends one layer at a time without unpacking the
  job or holding it in memory. Prusa's binary G-code does the same with independently checksummed blocks
  in a fixed order; a single CLI file, by contrast, has to be parsed from the top.
* Ordinary container. 3MF is an OPC zip (deflate or stored only) and Formlabs' .form job files unzip
  to a folder too; Python's standard library reads it, and ``unzip -l`` shows what is inside. No new dependency.

Why positions stay in mm, before galvo calibration
-------------------------------------------------
The ``.vec`` points are micrometres from the middle of the plate, not DAC units. The mirror calibration
(units per mm, centre, rotation, the grid correction from the card test) describes how the printer's
mirrors are aligned today; it changes when a mirror is bumped, refocused or replaced. If the job carried
DAC units, every recalibration would make every sliced job wrong. In mm, the host applies the newest
calibration at run time, and the same job also stays checkable against the printer's field
(``check_against``). The laser delays are applied at run time for the same reason.

One exception, from the existing job builder (job/build.py ``make_job``): ``flip_x``, ``flip_y`` and
``swap_xy`` are already applied to the points, so they are part of the job. ``check_against`` refuses a
printer whose mirrors are set the other way round.

.vec layout (little endian)
---------------------------
    b"TVEC", u16 version=1, u32 layer, i32 z_um, u32 runs
    per run: f32 power_W, f32 speed_mm_s, f32 jump_mm_s, u32 n_points, n_points x (i32 x_um, i32 y_um)
    trailer: u32 crc32 of every byte before it

A run jumps (laser off) to its first point and then marks to each of the others. When the manifest says
``laser_on: false`` every power is written as 0, so a laser-off job cannot fire the laser even on a host
that ignores the flag.

Safety of the reader
--------------------
The reader never extracts to disk, but it still refuses names that would escape a folder when extracted
("zip slip": ``..``, absolute paths, drive letters, backslashes, a NUL hidden in a name), duplicate
names, symlinks, encrypted members and any compression but deflate or stored. Sizes are capped per kind
of member, in total and per compression ratio (a zip bomb); declared sizes are checked before reading and
actual sizes while reading, because a header can lie. See ``Limits``.

It also reads the zip more strictly than Python's zipfile: every local header must agree with the index,
members must sit back to back from the first byte (no prefix, gaps or overlaps), and each member is
inflated here so its deflate stream has to end exactly where the zip says. With all that, a flipped bit
anywhere in a member's data is refused except in the few padding bits after a deflate stream's end code,
which no inflater reads; give ``Bundle.open`` the uploader's ``expected_sha256`` and those are caught too.

Status: written and tested on a desktop only. No print has run from one of these files, and nothing here
has been tried on the printer's Raspberry Pi.

Sources: Klipper prints one plain G-code file through virtual_sdcard (https://www.klipper3d.org/G-Codes),
Moonraker file upload with SHA-256 checksum (https://moonraker.readthedocs.io/en/latest/external_api/file_manager/),
Prusa binary G-code (https://github.com/prusa3d/libbgcode/blob/main/doc/specifications.md),
3MF core packaging (https://github.com/3MFConsortium/spec_core), Formlabs .form
(https://formlabs.com/support/What-is-a-FORM-file/), zip slip (https://security.snyk.io/research/zip-slip-vulnerability),
safe zip reading in Python (https://best.openssf.org/Secure-Coding-Guide-for-Python/04_neutralization/pyscg-0012/).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import stat
import struct
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from ..job.profile import HEATER_GROUPS, MAX_HEATER_TEMP, JobError, MachineProfile

FORMAT = "tenth-job-bundle"
VERSION = 1
EXTENSION = ".tenthjob"
MANIFEST = "manifest.json"
MACHINE = "machine.json"
PROCESS = "process.json"
LAYER_NAME = "layers/{:05d}.vec"
MAX_LAYER_NUMBER = 99_999  # five digits in the member name
MAX_POWDER_LAYERS = 200_000
VEC_MAGIC = b"TVEC"
VEC_VERSION = 1

MANIFEST_KEYS = (
    "format",
    "version",
    "id",
    "name",
    "made_by",
    "machine",
    "laser_on",
    "powder_layers",
    "laser_layers",
    "laser_seconds",
    "machine_sha256",
    "files",
)
PROCESS_KEYS = ("layer_mm", "feed_mm", "temps", "soak_minutes", "spread_wait", "cool_rate", "open_temp", "recoats")
TEMP_KEYS = HEATER_GROUPS  # ("piston", "walls", "lamps"), the profile's heater groups

_HEAD = struct.Struct("<4sHIiI")  # magic, version, layer, z_um, runs
_RUN = struct.Struct("<fffI")  # power, speed, jump, n_points
_CRC = struct.Struct("<I")
_LOCAL = struct.Struct("<4sHHHHHIIIHH")  # a zip local file header (PKWARE APPNOTE 4.3.7)
_POINT_BYTES = 8  # i32 x, i32 y
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # with one zlib, the same job always gives the same bytes and SHA-256
_COMPRESS_LEVEL = 6
_HEX64 = re.compile(r"[0-9a-f]{64}")
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CHUNK = 1 << 20


class BundleError(ValueError):
    """The job file is refused, or can't be written. The message says why in plain words."""


@dataclass(frozen=True)
class Limits:
    """Caps the reader enforces before and while reading. The reader holds one layer at a time, so peak
    memory is about two layers' worth (stored and unpacked) plus the small JSON members.

    A real Tenth job is far smaller: at most about 1,150 powder layers, and a layer that hatches the whole
    95 mm field at 0.1 mm is about 30 kB unpacked. 64 MB leaves room for about two million short runs.
    """

    max_file_bytes: int = 2 * 1024**3  # the archive on disk
    max_json_bytes: int = 16 * 1024**2  # each of manifest.json, machine.json, process.json, uncompressed
    max_layer_bytes: int = 64 * 1024**2  # each .vec, uncompressed
    max_total_bytes: int = 4 * 1024**3  # every member together, uncompressed
    max_members: int = MAX_LAYER_NUMBER + 3
    max_ratio: float = 100.0  # uncompressed / compressed, checked for members over ratio_floor_bytes
    ratio_floor_bytes: int = 1024**2  # small members can't hurt, whatever their ratio


@dataclass
class VecRun:
    """One run: jump (laser off) to points[0], then mark to each following point."""

    points: np.ndarray  # (N, 2) float, mm from the middle of the plate, before galvo calibration
    power: float  # W, 0 when the job's laser is off
    speed: float  # mm/s while marking
    jump: float  # mm/s while jumping


@dataclass
class ScanLayer:
    number: int  # scanned layer, 1..laser_layers
    z: float  # mm, height in the parts
    runs: list[VecRun] = field(default_factory=list)


@dataclass(frozen=True)
class RecoatStep:
    """One layer of powder. Totals since the start of the job, so rounding never adds up."""

    number: int  # 1..powder_layers
    build_down_mm: float  # how far the build piston is below the deck, in total
    feed_up_mm: float  # how far the feed piston has risen, in total
    scan: int | None  # scanned layer to draw after spreading, or None for powder only


@dataclass(frozen=True)
class _LayerStats:
    """What the reader saw in every layer, kept so check_against needs no second pass."""

    max_power: float = 0.0
    max_speed: float = 0.0
    max_jump: float = 0.0
    max_abs_x_um: int = 0
    max_abs_y_um: int = 0
    runs: int = 0
    points: int = 0


# ---------------------------------------------------------------------------------------------------------
# .vec encoding
# ---------------------------------------------------------------------------------------------------------


def encode_vec(layer: ScanLayer) -> bytes:
    """Pack one scanned layer. Points are rounded to the nearest micrometre."""
    try:
        parts = [_HEAD.pack(VEC_MAGIC, VEC_VERSION, int(layer.number), _um(layer.z, "z"), len(layer.runs))]
        for i, run in enumerate(layer.runs, 1):
            pts = np.asarray(run.points, dtype=float)
            if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 2:
                raise BundleError(f"Layer {layer.number}, run {i}: a run needs at least two (x, y) points.")
            if not np.isfinite(pts).all():
                raise BundleError(f"Layer {layer.number}, run {i}: a point is not a normal number.")
            um = np.rint(pts * 1000.0)
            if np.abs(um).max() >= 2**31:
                raise BundleError(f"Layer {layer.number}, run {i}: a point is too far from the middle of the plate.")
            for what, v in (("power", run.power), ("speed", run.speed), ("jump speed", run.jump)):
                if not (_number(v) and abs(v) < 3e38):
                    raise BundleError(f"Layer {layer.number}, run {i}: the {what} is not a normal number.")
            parts.append(_RUN.pack(float(run.power), float(run.speed), float(run.jump), len(pts)))
            parts.append(um.astype("<i4").tobytes())
    except struct.error as e:
        raise BundleError(f"Layer {layer.number} can't be packed: {e}") from e
    body = b"".join(parts)
    return body + _CRC.pack(zlib.crc32(body))


def _parse_vec(data: bytes, where: str) -> tuple[int, int, list[tuple[float, float, float, np.ndarray]]]:
    """Check framing and CRC of one .vec; return (layer, z_um, [(power, speed, jump, int32 (N, 2) um)])."""
    if len(data) < _HEAD.size + _CRC.size:
        raise BundleError(f"{where} is too short to be a laser layer.")
    body = memoryview(data)[: -_CRC.size]
    (crc,) = _CRC.unpack_from(data, len(data) - _CRC.size)
    if zlib.crc32(body) != crc:
        raise BundleError(f"{where} fails its CRC check: the layer is damaged.")
    magic, version, number, z_um, nruns = _HEAD.unpack_from(body, 0)
    if magic != VEC_MAGIC:
        raise BundleError(f"{where} is not a Tenth laser layer (wrong magic).")
    if version != VEC_VERSION:
        raise BundleError(f"{where} is laser layer format version {version}; this reader knows version {VEC_VERSION}.")
    pos = _HEAD.size
    if nruns * _RUN.size > len(body) - pos:
        raise BundleError(f"{where} says it has {nruns} runs, more than its size can hold.")
    runs = []
    for i in range(1, nruns + 1):
        if pos + _RUN.size > len(body):
            raise BundleError(f"{where} ends in the middle of run {i}.")
        power, speed, jump, n = _RUN.unpack_from(body, pos)
        pos += _RUN.size
        if n * _POINT_BYTES > len(body) - pos:
            raise BundleError(f"{where}, run {i} says it has {n} points, more than the layer holds.")
        if n:
            pts = np.frombuffer(body, dtype="<i4", count=2 * n, offset=pos).reshape(n, 2)
        else:
            pts = np.empty((0, 2), dtype="<i4")
        pos += n * _POINT_BYTES
        runs.append((power, speed, jump, pts))
    if pos != len(body):
        raise BundleError(f"{where} has {len(body) - pos} extra bytes after its last run.")
    return number, z_um, runs


def decode_vec(data: bytes, where: str = "laser layer") -> ScanLayer:
    """Unpack one .vec (framing and CRC checked, nothing else). Positions come back in mm."""
    number, z_um, runs = _parse_vec(data, where)
    return ScanLayer(
        number,
        z_um / 1000.0,
        [VecRun(pts.astype(float) / 1000.0, power, speed, jump) for power, speed, jump, pts in runs],
    )


# ---------------------------------------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------------------------------------


def write_bundle(job, machine: MachineProfile, path, *, overwrite: bool = False) -> str:
    """Write `job` (a xeroform.job.PrintJob) for `machine` as one ``.tenthjob`` file. Returns its full path.

    Written to a temporary file next to it, checked with the same ``Bundle.open`` the printer runs, then
    renamed: a file at the final name is always complete and has passed the printer's checks. A failure
    leaves nothing behind. When ``job.laser_on`` is False every power is written as 0.
    """
    path = os.path.abspath(os.fspath(path))
    if not path.endswith(EXTENSION):
        raise BundleError(f"A Tenth job file's name ends in {EXTENSION}, not {os.path.basename(path)!r}.")
    if os.path.exists(path) and not overwrite:
        raise BundleError(f"{path} already exists. Pick a new name.")
    try:
        machine.validate()
    except JobError as e:
        raise BundleError(f"The printer profile is not valid: {e}") from e
    members = _members(job, machine)
    folder, base = os.path.split(path)
    tmp = os.path.join(folder, f".{base}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            with zipfile.ZipFile(f, "w") as zf:
                for name, data in members:
                    zf.writestr(_zip_info(name), data, compresslevel=_COMPRESS_LEVEL)
            f.flush()
            os.fsync(f.fileno())
        try:
            Bundle.open(tmp).close()
        except BundleError as e:
            raise BundleError(f"The job can't be written: the printer would refuse it. {e}") from e
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    _fsync_folder(folder)
    return path


def _members(job, machine: MachineProfile) -> list[tuple[str, bytes]]:
    from .. import __version__

    scans = [r.scan for r in job.recoats if r.scan is not None]
    rows = [
        [int(r.number), _um(r.build_down, "build_down"), _um(r.feed_up, "feed_up"), r.scan.number if r.scan else 0]
        for r in job.recoats
    ]
    layers = []
    for s in scans:
        if not isinstance(s.number, int) or not 1 <= s.number <= MAX_LAYER_NUMBER:
            raise BundleError(f"Laser layer number {s.number!r} must be a whole number from 1 to {MAX_LAYER_NUMBER}.")
        runs = [VecRun(r.points, r.power if job.laser_on else 0.0, r.speed, r.jump) for r in s.runs]
        layers.append((LAYER_NAME.format(s.number), encode_vec(ScanLayer(s.number, s.z, runs))))
    p = machine.process
    process = {
        "layer_mm": round(float(job.layer), 6),
        "feed_mm": round(float(job.feed_layer), 6),
        "temps": {"piston": p.piston_temp, "walls": p.wall_temp, "lamps": p.lamp_temp},
        "soak_minutes": p.soak_minutes,
        "spread_wait": p.spread_wait,
        "cool_rate": p.cool_rate,
        "open_temp": p.open_temp,
        "recoats": "@ROWS@",
    }
    text = json.dumps(process, indent=2, allow_nan=False)
    process_bytes = text.replace('"@ROWS@"', "[\n" + ",\n".join(f"    {json.dumps(r)}" for r in rows) + "\n  ]")
    process_bytes = (process_bytes + "\n").encode("utf-8")
    machine_bytes = (json.dumps(machine.to_dict(), indent=2, allow_nan=False) + "\n").encode("utf-8")
    seconds = sum(float(s.seconds) for s in scans)
    files = {MACHINE: _sha(machine_bytes), PROCESS: _sha(process_bytes), **{n: _sha(d) for n, d in layers}}
    manifest = {
        "format": FORMAT,
        "version": VERSION,
        "id": job.id,
        "name": job.name,
        "made_by": f"Tenth Slicer {__version__}",
        "machine": machine.name,
        "laser_on": bool(job.laser_on),
        "powder_layers": len(job.recoats),
        "laser_layers": len(scans),
        "laser_seconds": round(seconds, 1) if math.isfinite(seconds) else seconds,
        "machine_sha256": files[MACHINE],
        "files": files,
    }
    try:
        manifest_bytes = (json.dumps(manifest, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except ValueError as e:
        raise BundleError(f"The job has a value that isn't a normal number: {e}") from e
    return [(MANIFEST, manifest_bytes), (MACHINE, machine_bytes), (PROCESS, process_bytes), *layers]


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # unix, on every OS, so the bytes don't depend on where it was sliced
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    return info


def _fsync_folder(folder: str) -> None:
    """Make the rename itself survive a power cut, where the OS allows it (not on Windows)."""
    with contextlib.suppress(OSError, AttributeError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------------------------------------


class Bundle:
    """An opened, fully checked job file. Use ``Bundle.open(path)``; close it (or use ``with``) when done.

    Opening reads every member once to check it, one layer at a time, and keeps none of the laser data;
    ``read_layer`` reads that one layer again (and checks its SHA-256 again) when the print needs it.
    One Bundle shares one file handle: read it from one thread at a time.
    """

    def __init__(self, path: str, file, zf: zipfile.ZipFile, sha256: str, limits: Limits):
        self.path = path
        self.sha256 = sha256  # of the whole file: the one number to compare after an upload
        self.limits = limits
        self._file = file
        self._zip = zf
        self._infos: dict[str, zipfile.ZipInfo] = {}
        self._data_at: dict[str, int] = {}  # where each member's stored bytes start, from its local header
        self.manifest: dict = {}
        self.machine: MachineProfile | None = None
        self.process: dict = {}
        self.recoats: list[RecoatStep] = []
        self._stats = _LayerStats()

    # ----- the public face -----

    @classmethod
    def open(cls, path, limits: Limits | None = None, *, expected_sha256: str | None = None) -> Bundle:
        """Open and check a job file. Raises BundleError, with the reason, for anything that isn't right.

        `expected_sha256` is the checksum the uploader sent with the file. Give it whenever there is one:
        it is the only check that also covers the few bits of a zip nothing reads (timestamps, the padding
        at the end of a deflate stream).
        """
        limits = limits or Limits()
        path = os.fspath(path)
        try:
            size = os.stat(path).st_size
            # unbuffered, kept open for lazy layer reads (close() closes it): every read_layer goes to the
            # file itself, so a layer changed on disk after opening fails its SHA-256 instead of being
            # served from a stale buffer
            f = open(path, "rb", buffering=0)
        except OSError as e:
            raise BundleError(f"Could not open {path}: {e.strerror or e}") from e
        try:
            if size > limits.max_file_bytes:
                raise BundleError(f"The job file is {size} bytes; the limit is {limits.max_file_bytes}.")
            digest = hashlib.sha256()
            while chunk := f.read(_CHUNK):
                digest.update(chunk)
            f.seek(0)
            if expected_sha256 is not None and digest.hexdigest() != str(expected_sha256).strip().lower():
                raise BundleError(
                    "The job file doesn't match the checksum it was sent with: it was damaged on the way. Send it again."
                )
            try:
                zf = zipfile.ZipFile(f)
            except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError, ValueError, struct.error) as e:
                raise BundleError(f"This is not a Tenth job file: it isn't a readable zip archive ({e}).") from e
            except NotImplementedError as e:
                raise BundleError(f"The job file uses a zip feature this reader refuses ({e}).") from e
            bundle = cls(path, f, zf, digest.hexdigest(), limits)
            bundle._verify()
            return bundle
        except BundleError:
            f.close()
            raise
        except Exception as e:  # anything else a damaged archive can provoke is still a refusal, not a crash
            f.close()
            raise BundleError(f"The job file is damaged ({type(e).__name__}: {e}).") from e

    def close(self) -> None:
        self._zip.close()
        self._file.close()

    def __enter__(self) -> Bundle:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def name(self) -> str:
        return self.manifest["name"]

    @property
    def laser_on(self) -> bool:
        return self.manifest["laser_on"]

    @property
    def powder_layers(self) -> int:
        return self.manifest["powder_layers"]

    @property
    def laser_layers(self) -> int:
        return self.manifest["laser_layers"]

    @property
    def layer_mm(self) -> float:
        return self.process["layer_mm"]

    @property
    def feed_mm(self) -> float:
        return self.process["feed_mm"]

    @property
    def extent_mm(self) -> tuple[float, float]:
        """Furthest any laser point goes from the middle of the plate, in x and in y."""
        return self._stats.max_abs_x_um / 1000.0, self._stats.max_abs_y_um / 1000.0

    def read_layer(self, number: int) -> ScanLayer:
        """Read scanned layer `number` (1..laser_layers) from the file, checking its SHA-256 again."""
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= self.laser_layers:
            raise BundleError(f"There is no laser layer {number!r} in this job (it has {self.laser_layers}).")
        name = LAYER_NAME.format(number)
        data = self._read(self._infos[name], self.limits.max_layer_bytes)
        if _sha(data) != self.manifest["files"][name]:
            raise BundleError(f"{name} has changed since the job was opened. Open the job again.")
        return decode_vec(data, name)

    def iter_layers(self) -> Iterator[ScanLayer]:
        for n in range(1, self.laser_layers + 1):
            yield self.read_layer(n)

    def check_against(self, machine: MachineProfile) -> list[str]:
        """Can this job run on `machine`, the printer it was uploaded to? Returns the problems; [] means yes.

        Checks what the job depends on: the laser field and mirror directions, laser power and speed
        limits, the layer and feed steps (whole motor steps), the bed and feed travel, and the heaters.
        Galvo calibration and laser delays are not compared: the host applies the printer's own at run
        time, so a recalibrated printer runs the same file.
        """
        try:
            machine.validate()
        except JobError as e:
            return [f"The printer's profile is not valid: {e}"]
        out = _step_problems(machine, self.layer_mm, self.feed_mm, exact_feed=False)
        out += _travel_problems(machine, self.recoats)
        out += _heat_problems(machine, self.process["temps"])
        out += _laser_problems(machine, self.laser_on, self._stats)
        made_for = self.machine.laser
        for flag in ("flip_x", "flip_y", "swap_xy"):
            if getattr(machine.laser, flag) != getattr(made_for, flag):
                out.append(
                    f"The job was sliced for mirrors with {flag} {getattr(made_for, flag)}, and this printer has "
                    f"{getattr(machine.laser, flag)}. Slice it again for this printer."
                )
        return out

    # ----- checks -----

    def _verify(self) -> None:
        lim = self.limits
        infos = self._zip.infolist()
        if len(infos) > lim.max_members:
            raise BundleError(f"The job file has {len(infos)} members; the limit is {lim.max_members}.")
        names = []
        for info in infos:
            why = _unsafe_name(info)
            if why:
                raise BundleError(f"The job file has an unsafe member name {info.orig_filename!r}: {why}. Refused.")
            names.append(info.filename)
        seen = set()
        for n in names:
            if n in seen:
                raise BundleError(f"{n} appears twice in the job file. Refused.")
            seen.add(n)
        self._infos = {i.filename: i for i in infos}
        for need in (MANIFEST, MACHINE, PROCESS):
            if need not in self._infos:
                raise BundleError(f"This is not a complete Tenth job file: {need} is missing.")
        total = 0
        for info in infos:  # before reading anything, the manifest included
            self._check_member(info)
            total += info.file_size
        if total > lim.max_total_bytes:
            raise BundleError(f"The job unpacks to {total} bytes; the limit is {lim.max_total_bytes}.")
        self._map_local_headers(infos)

        self.manifest = m = _check_manifest(self._json(MANIFEST))
        layer_names = [LAYER_NAME.format(k) for k in range(1, m["laser_layers"] + 1)]
        expected = [MANIFEST, MACHINE, PROCESS, *layer_names]
        missing = [n for n in expected if n not in seen]
        if missing:
            more = f" and {len(missing) - 3} more" if len(missing) > 3 else ""
            raise BundleError(f"The job file is missing {', '.join(missing[:3])}{more}.")
        extra = [n for n in names if n not in set(expected)]
        if extra:
            raise BundleError(f"The job file has a member that isn't part of a job: {extra[0]!r}. Refused.")
        if names != expected:
            raise BundleError("The job file's members are out of order: the layers must follow in print order.")
        if set(m["files"]) != set(expected[1:]):
            raise BundleError("manifest.json lists files that don't match what is in the job file.")

        machine_bytes = self._member_bytes(MACHINE, lim.max_json_bytes)
        if _sha(machine_bytes) != m["machine_sha256"]:
            raise BundleError(
                "machine.json is not the printer profile this job was sliced for (machine_sha256 doesn't match)."
            )
        self._check_sha(MACHINE, machine_bytes)
        try:
            self.machine = MachineProfile.from_dict(_loads(machine_bytes, MACHINE))
        except JobError as e:
            raise BundleError(f"machine.json is not a valid printer profile: {e}") from e

        process_bytes = self._member_bytes(PROCESS, lim.max_json_bytes)
        self._check_sha(PROCESS, process_bytes)
        self.process = _check_process(_loads(process_bytes, PROCESS), m)
        self.recoats = [
            RecoatStep(n, down / 1000.0, up / 1000.0, scan or None) for n, down, up, scan in self.process["recoats"]
        ]
        own = _step_problems(self.machine, self.process["layer_mm"], self.process["feed_mm"], exact_feed=True)
        own += _travel_problems(self.machine, self.recoats)
        own += _heat_problems(self.machine, self.process["temps"])
        if m["laser_on"] and not self.machine.laser.handshake:
            own.append("The laser is on, but the printer profile doesn't wait for the laser controller (handshake).")
        if own:
            raise BundleError("The job doesn't fit the printer profile inside it: " + " ".join(own))

        self._stats = self._verify_layers(layer_names)

    def _verify_layers(self, layer_names: list[str]) -> _LayerStats:
        m, laser = self.manifest, self.machine.laser
        layer_um = self.process["layer_mm"] * 1000.0
        recoat_of = {r.scan: r.number for r in self.recoats if r.scan}
        half_um = laser.field * 500.0 + 0.5  # positions are rounded to the nearest micrometre
        max_power = float(np.float32(laser.max_power))  # f32 rounding is monotonic: p <= max -> f32(p) <= f32(max)
        max_speed = float(np.float32(laser.max_speed))
        first = None  # (recoat number, z_um) of scanned layer 1
        prev_z = None
        st = dict(max_power=0.0, max_speed=0.0, max_jump=0.0, max_abs_x_um=0, max_abs_y_um=0, runs=0, points=0)
        for k, name in enumerate(layer_names, 1):
            data = self._member_bytes(name, self.limits.max_layer_bytes)
            self._check_sha(name, data)
            number, z_um, runs = _parse_vec(data, name)
            if number != k:
                raise BundleError(f"{name} says it is laser layer {number}.")
            if z_um <= 0 or (prev_z is not None and z_um <= prev_z):
                raise BundleError(f"{name} is at z {z_um} um, which is not above the layer before it.")
            if first is None:
                first = (recoat_of[k], z_um)
            else:
                dn = recoat_of[k] - first[0]
                if abs((z_um - first[1]) - dn * layer_um) > 1.0 + 0.0005 * dn:
                    raise BundleError(
                        f"{name} is at z {z_um} um, which doesn't match the powder layer it is drawn on "
                        f"(powder layer {recoat_of[k]})."
                    )
            prev_z = z_um
            if not runs:
                raise BundleError(f"{name} has no laser runs.")
            for i, (power, speed, jump, pts) in enumerate(runs, 1):
                where = f"{name}, run {i}"
                if len(pts) < 2:
                    raise BundleError(f"{where} has fewer than two points; a run needs a start and an end.")
                if not math.isfinite(power) or power < 0 or power > max_power:
                    raise BundleError(f"{where}: laser power {power:g} W is outside 0 to {laser.max_power:g} W.")
                if not m["laser_on"] and power != 0.0:
                    raise BundleError(f"{where}: the job says the laser is off, but this run has {power:g} W.")
                for what, v in (("speed", speed), ("jump speed", jump)):
                    if not math.isfinite(v) or v <= 0 or v > max_speed:
                        raise BundleError(f"{where}: the {what} {v:g} mm/s is outside 0 to {laser.max_speed:g}.")
                ax, ay = int(np.abs(pts[:, 0].astype(np.int64)).max()), int(np.abs(pts[:, 1].astype(np.int64)).max())
                if max(ax, ay) > half_um:
                    raise BundleError(f"{where} reaches outside the {laser.field:g} mm area the laser can scan.")
                st["max_power"] = max(st["max_power"], power)
                st["max_speed"] = max(st["max_speed"], speed)
                st["max_jump"] = max(st["max_jump"], jump)
                st["max_abs_x_um"] = max(st["max_abs_x_um"], ax)
                st["max_abs_y_um"] = max(st["max_abs_y_um"], ay)
                st["points"] += len(pts)
            st["runs"] += len(runs)
        return _LayerStats(**st)

    def _check_member(self, info: zipfile.ZipInfo) -> None:
        lim, name = self.limits, info.filename
        if info.flag_bits & 0x1:
            raise BundleError(f"{name} is encrypted. Refused.")
        if info.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            raise BundleError(f"{name} uses compression method {info.compress_type}; only deflate is used. Refused.")
        mode = info.external_attr >> 16
        if info.create_system == 3 and stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise BundleError(f"{name} is a link or a special file, not a plain file. Refused.")
        cap = lim.max_layer_bytes if name.startswith("layers/") else lim.max_json_bytes
        if info.file_size > cap:
            raise BundleError(f"{name} unpacks to {info.file_size} bytes; the limit is {cap}. Refused.")
        if info.compress_size > info.file_size + info.file_size // 100 + 1024:
            raise BundleError(f"{name} is stored larger than it unpacks: the file is damaged. Refused.")
        if info.file_size > lim.ratio_floor_bytes and (
            info.compress_size == 0 or info.file_size / info.compress_size > lim.max_ratio
        ):
            ratio = info.file_size / max(1, info.compress_size)
            raise BundleError(f"{name} unpacks {ratio:.0f} times larger than it is stored: a zip bomb. Refused.")

    def _map_local_headers(self, infos: list[zipfile.ZipInfo]) -> None:
        """Check each member's local header against the central directory, and that members don't overlap.

        Python's zipfile trusts the central directory; a crafted file can disagree with itself, point two
        entries at the same bytes (the overlapping kind of zip bomb), or hide bytes between members. None of
        that happens in a file write_bundle made: its members sit back to back from the first byte.
        """
        end = 0
        for info in infos:
            name = info.filename
            if info.header_offset < end:
                raise BundleError(f"{name} overlaps the member before it. Refused.")
            if info.header_offset > end:
                raise BundleError(f"There are stray bytes before {name} in the job file. Refused.")
            self._file.seek(info.header_offset)
            head = self._file.read(_LOCAL.size)
            if len(head) != _LOCAL.size:
                raise BundleError(f"{name} is damaged inside the job file (its header is cut off).")
            sig, _, flags, method, _, _, crc, csize, usize, nlen, elen = _LOCAL.unpack(head)
            stored_name = self._file.read(nlen)
            try:
                stored_name = stored_name.decode("utf-8" if flags & 0x800 else "cp437")
            except UnicodeDecodeError:
                stored_name = None
            if sig != b"PK\x03\x04" or stored_name != info.orig_filename:
                raise BundleError(f"{name} is damaged inside the job file (its local header doesn't match).")
            if (method, crc, csize, usize) != (info.compress_type, info.CRC, info.compress_size, info.file_size):
                raise BundleError(f"{name} is damaged inside the job file (its local header disagrees with the index).")
            if (flags ^ info.flag_bits) & 0x1:
                raise BundleError(f"{name} is encrypted. Refused.")
            start = info.header_offset + _LOCAL.size + nlen + elen
            end = start + info.compress_size
            self._data_at[name] = start
        if end != getattr(self._zip, "start_dir", end):
            raise BundleError("The job file's members don't end where its index starts: the file is damaged.")

    def _read(self, info: zipfile.ZipInfo, cap: int) -> bytes:
        """The member's bytes, inflated here rather than by zipfile: the deflate stream must end exactly where
        the zip says it does (zipfile stops reading once it has enough bytes, so it misses a flipped final
        block bit or end code), and the output may never pass `cap`, whatever the header claims."""
        name = info.filename
        if info.file_size > cap:
            raise BundleError(f"{name} unpacks to {info.file_size} bytes; the limit is {cap}. Refused.")
        self._file.seek(self._data_at[name])
        raw = self._file.read(info.compress_size)
        if len(raw) != info.compress_size:
            raise BundleError(f"{name} is damaged inside the job file (it is cut off).")
        if info.compress_type == zipfile.ZIP_STORED:
            data = raw
        else:
            inflate = zlib.decompressobj(-15)
            try:
                data = inflate.decompress(raw, cap + 1)
            except zlib.error as e:
                raise BundleError(f"{name} is damaged inside the job file ({e}).") from e
            if len(data) > cap:
                raise BundleError(f"{name} is larger than the {cap} byte limit. Refused.")
            if not inflate.eof or inflate.unused_data or inflate.unconsumed_tail:
                raise BundleError(f"{name} is damaged inside the job file (its compressed data doesn't end cleanly).")
        if len(data) != info.file_size:
            raise BundleError(f"{name} is damaged inside the job file (its size doesn't match the zip header).")
        if zlib.crc32(data) != info.CRC:
            raise BundleError(f"{name} is damaged inside the job file (bad CRC-32).")
        return data

    def _member_bytes(self, name: str, cap: int) -> bytes:
        return self._read(self._infos[name], cap)

    def _json(self, name: str):
        return _loads(self._member_bytes(name, self.limits.max_json_bytes), name)

    def _check_sha(self, name: str, data: bytes) -> None:
        if _sha(data) != self.manifest["files"][name]:
            raise BundleError(f"{name} has been changed or damaged: its SHA-256 doesn't match manifest.json.")


# ---------------------------------------------------------------------------------------------------------
# checks shared by Bundle.open (against the profile inside) and check_against (another printer)
# ---------------------------------------------------------------------------------------------------------


def _check_manifest(m) -> dict:
    if not isinstance(m, dict):
        raise BundleError("manifest.json must be a group of settings.")
    if m.get("format") != FORMAT:
        raise BundleError("This is not a Tenth job file (manifest.json has the wrong format).")
    if m.get("version") != VERSION:
        raise BundleError(
            f"This job file is version {m.get('version')!r}; this printer reads version {VERSION}. "
            "Update the printer, or slice it again."
        )
    _exact_keys(m, MANIFEST_KEYS, MANIFEST)
    if not isinstance(m["id"], str) or not _JOB_ID.fullmatch(m["id"]):
        raise BundleError("manifest.json: id must be 1 to 64 letters, digits, - or _.")
    for key, longest in (("name", 200), ("machine", 200), ("made_by", 100)):
        v = m[key]
        if not isinstance(v, str) or not v or len(v) > longest or _control(v):
            raise BundleError(f"manifest.json: {key} must be text of 1 to {longest} characters.")
    if not m["made_by"].startswith("Tenth Slicer"):
        raise BundleError("manifest.json: this job wasn't made by Tenth Slicer.")
    if not isinstance(m["laser_on"], bool):
        raise BundleError("manifest.json: laser_on must be true or false.")
    if not _whole(m["powder_layers"]) or not 1 <= m["powder_layers"] <= MAX_POWDER_LAYERS:
        raise BundleError(f"manifest.json: powder_layers must be from 1 to {MAX_POWDER_LAYERS}.")
    top = min(m["powder_layers"], MAX_LAYER_NUMBER)
    if not _whole(m["laser_layers"]) or not 0 <= m["laser_layers"] <= top:
        raise BundleError(f"manifest.json: laser_layers must be from 0 to {top}.")
    if not _number(m["laser_seconds"]) or m["laser_seconds"] < 0:
        raise BundleError("manifest.json: laser_seconds must be a number of at least 0.")
    if not isinstance(m["machine_sha256"], str) or not _HEX64.fullmatch(m["machine_sha256"]):
        raise BundleError("manifest.json: machine_sha256 must be 64 lowercase hex digits.")
    files = m["files"]
    if not isinstance(files, dict) or not all(isinstance(v, str) and _HEX64.fullmatch(v) for v in files.values()):
        raise BundleError("manifest.json: files must map each member to its SHA-256 (64 lowercase hex digits).")
    if files.get(MACHINE) != m["machine_sha256"]:
        raise BundleError("manifest.json: machine_sha256 and the SHA-256 listed for machine.json differ.")
    return m


def _check_process(p, m: dict) -> dict:
    if not isinstance(p, dict):
        raise BundleError("process.json must be a group of settings.")
    _exact_keys(p, PROCESS_KEYS, PROCESS)
    for key in ("layer_mm", "feed_mm"):
        if not _number(p[key]) or not 0 < p[key] <= 10:
            raise BundleError(f"process.json: {key} must be above 0 and at most 10 mm.")
    temps = p["temps"]
    if not isinstance(temps, dict):
        raise BundleError("process.json: temps must be a group of settings.")
    _exact_keys(temps, TEMP_KEYS, "process.json temps")
    for key, v in temps.items():
        if not _number(v) or not 0 <= v <= MAX_HEATER_TEMP:
            raise BundleError(f"process.json: temps.{key} must be from 0 to {MAX_HEATER_TEMP:g} C.")
    for key in ("soak_minutes", "spread_wait", "open_temp"):
        if not _number(p[key]) or p[key] < 0:
            raise BundleError(f"process.json: {key} can't be below 0.")
    if not _number(p["cool_rate"]) or not (p["cool_rate"] == 0 or p["cool_rate"] >= 0.1):
        raise BundleError("process.json: cool_rate must be 0 or at least 0.1 C a minute.")
    rows = p["recoats"]
    if not isinstance(rows, list) or len(rows) != m["powder_layers"]:
        got = len(rows) if isinstance(rows, list) else "no"
        raise BundleError(f"process.json has {got} powder layers; manifest.json says {m['powder_layers']}.")
    layer_um, feed_um = p["layer_mm"] * 1000.0, p["feed_mm"] * 1000.0
    down = up = 0
    want_scan = 1
    for i, row in enumerate(rows, 1):
        if not (isinstance(row, list) and len(row) == 4 and all(_whole(v) for v in row)):
            raise BundleError(f"process.json: powder layer {i} must be 4 whole numbers [number, down, up, scan].")
        n, d, u, s = row
        if n != i:
            raise BundleError(f"process.json: powder layer {i} is numbered {n}; they count 1, 2, 3 with no gaps.")
        if d <= down:
            raise BundleError(f"process.json: at powder layer {i} the build bed doesn't go further down ({d} um).")
        if u <= up:
            raise BundleError(f"process.json: at powder layer {i} the feed bed doesn't go further up ({u} um).")
        tol = 1.0 + 0.0005 * i  # totals are whole um; layer_mm is rounded to 1 nm
        if abs(d - i * layer_um) > tol:
            raise BundleError(f"process.json: powder layer {i} is {d} um down, not {i} layers of {p['layer_mm']:g} mm.")
        if abs(u - i * feed_um) > tol:
            raise BundleError(f"process.json: powder layer {i} feeds {u} um, not {i} feeds of {p['feed_mm']:g} mm.")
        if s != 0:
            if s != want_scan:
                raise BundleError(
                    f"process.json: powder layer {i} draws laser layer {s}, but the next one is {want_scan}. "
                    "Laser layers count 1, 2, 3 with no gaps."
                )
            want_scan += 1
        down, up = d, u
    if want_scan - 1 != m["laser_layers"]:
        raise BundleError(f"process.json draws {want_scan - 1} laser layers; manifest.json says {m['laser_layers']}.")
    return p


def _step_problems(machine: MachineProfile, layer_mm: float, feed_mm: float, exact_feed: bool) -> list[str]:
    try:
        build_steps, feed_steps = machine.layer_steps(layer_mm)
    except JobError as e:
        return [str(e)]
    full = machine.feed.full_step
    steps = feed_mm / full
    if abs(steps - round(steps)) > 1e-6 or round(steps) < 1:
        return [f"The job feeds {feed_mm:g} mm a layer, which isn't a whole number of motor steps ({full:g} mm)."]
    if exact_feed and round(steps) != feed_steps:
        return [f"The job feeds {feed_mm:g} mm a layer; the profile inside it gives {feed_steps * full:g} mm."]
    return []


def _travel_problems(machine: MachineProfile, recoats: list[RecoatStep]) -> list[str]:
    if not recoats:
        return []
    last, p, out = recoats[-1], machine.process, []
    if last.build_down_mm > p.build_level + 0.001:
        out.append(f"The job needs {last.build_down_mm:g} mm of build bed travel; this printer has {p.build_level:g}.")
    room = machine.feed.travel - p.feed_start
    if last.feed_up_mm > room + 0.001:
        out.append(f"The job needs {last.feed_up_mm:g} mm of feed bed travel; this printer has {room:g}.")
    return out


def _heat_problems(machine: MachineProfile, temps: dict) -> list[str]:
    out = []
    for group in TEMP_KEYS:
        target = temps[group]
        if target <= 0:
            continue
        mine = [h for h in machine.heaters if h.group == group]
        if not mine or any(h.sensor is None for h in mine):
            out.append(f"The job heats the {group} to {target:g} C, and this printer has no sensor for them.")
        for h in mine:
            if target > h.max_temp - 5:
                out.append(f"The job heats {h.name} to {target:g} C, too close to its {h.max_temp:g} C limit.")
    return out


def _laser_problems(machine: MachineProfile, laser_on: bool, st: _LayerStats) -> list[str]:
    laser, out = machine.laser, []
    if laser_on and not laser.handshake:
        out.append("The job's laser is on, and this printer doesn't wait for its laser controller (handshake).")
    half_um = laser.field * 500.0 + 0.5
    if max(st.max_abs_x_um, st.max_abs_y_um) > half_um:
        reach = max(st.max_abs_x_um, st.max_abs_y_um) / 500.0
        out.append(f"The job needs a {reach:g} mm laser field; this printer's is {laser.field:g} mm.")
    if laser_on and st.max_power > float(np.float32(laser.max_power)):
        out.append(f"The job uses {st.max_power:g} W; this printer's laser gives {laser.max_power:g} W.")
    top = max(st.max_speed, st.max_jump)
    if top > float(np.float32(laser.max_speed)):
        out.append(f"The job moves the mirrors at {top:g} mm/s; this printer's limit is {laser.max_speed:g}.")
    return out


# ---------------------------------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------------------------------


def _unsafe_name(info: zipfile.ZipInfo) -> str | None:
    """Why a member name could escape a folder if someone extracted the job ("zip slip"), or None."""
    name = info.filename
    if "\\" in info.orig_filename:  # checked first: on Windows zipfile turns a backslash into "/" in .filename
        return "it uses a backslash"
    if info.orig_filename != name:
        return "it has a hidden character (NUL) in it"
    if not name:
        return "it is empty"
    if _control(name):
        return "it has control characters"
    if "\\" in name:
        return "it uses a backslash"
    if name.startswith("/"):
        return "it is an absolute path"
    if ":" in name:
        return "it names a drive or a stream"
    parts = name.split("/")
    if ".." in parts:
        return "it climbs out of the job folder"
    if "." in parts or "" in parts[:-1]:
        return "it has an empty or '.' folder in it"
    return None


def _exact_keys(d: dict, keys: tuple[str, ...], where: str) -> None:
    missing = [k for k in keys if k not in d]
    if missing:
        raise BundleError(f"{where} is missing {', '.join(missing)}.")
    unknown = sorted(set(d) - set(keys))
    if unknown:
        raise BundleError(f"{where} has unknown fields: {', '.join(unknown)}.")


def _loads(data: bytes, where: str):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise BundleError(f"{where} has the key {k!r} twice.")
            out[k] = v
        return out

    def constant(word):
        raise BundleError(f"{where} has {word}, which is not a number.")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except BundleError:
        raise
    except UnicodeDecodeError as e:
        raise BundleError(f"{where} is not UTF-8 text.") from e
    except RecursionError as e:
        raise BundleError(f"{where} is nested too deeply.") from e
    except ValueError as e:
        raise BundleError(f"{where} is not valid JSON: {e}") from e


def _um(mm, what: str) -> int:
    if not _number(mm) or abs(mm) >= 2_000_000:
        raise BundleError(f"The job's {what} ({mm!r}) is not a normal number of mm.")
    return int(round(float(mm) * 1000.0))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _number(v) -> bool:
    return isinstance(v, (int, float, np.floating, np.integer)) and not isinstance(v, bool) and math.isfinite(v)


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _control(s: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in s)


def file_sha256(path) -> str:
    """SHA-256 of a whole file, for an uploader to send with the job (same number as ``Bundle.sha256``)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "EXTENSION",
    "FORMAT",
    "VERSION",
    "Bundle",
    "BundleError",
    "Limits",
    "RecoatStep",
    "ScanLayer",
    "VecRun",
    "decode_vec",
    "encode_vec",
    "file_sha256",
    "write_bundle",
]
