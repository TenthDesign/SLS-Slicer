"""The one-file print job (.tenthjob): round trips, every refusal, lazy reads and check_against.

Everything here runs on a desktop with files on disk. Nothing has been read by the printer's Pi.
"""

import hashlib
import json
import os
import pathlib
import stat
import struct
import zipfile
import zlib

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


from xeroform.job.build import PrintJob, Recoat, Run, Scan
from xeroform.job.lasers import TenthWriter
from xeroform.job.profile import Bed, Heater, Laser, MachineProfile, Process, builtin_profile
from xeroform.machine import bundle as B
from xeroform.machine.bundle import (
    Bundle,
    BundleError,
    Limits,
    RecoatStep,
    ScanLayer,
    VecRun,
    decode_vec,
    encode_vec,
    file_sha256,
    write_bundle,
)

# ---------------------------------------------------------------------------------------------------------
# making jobs without the slicer
# ---------------------------------------------------------------------------------------------------------


def make_job(seed=0, base=3, scanned=6, cover=2, empty=(), laser_on=False, machine=None, runs=5, reach=40.0, t=0.1):
    """A PrintJob shaped like make_job's: base and cover layers of powder only, scans numbered 1..N."""
    machine = machine or builtin_profile()
    rng = np.random.default_rng(seed)
    bs, fs = machine.layer_steps(t)
    down, up = machine.build.full_step * bs, machine.feed.full_step * fs
    recoats, number = [], 0
    for n in range(1, base + scanned + cover + 1):
        i, scan = n - base, None
        if 1 <= i <= scanned and i not in empty:
            number += 1
            layer_runs = []
            for _ in range(int(rng.integers(1, runs + 1))):
                pts = rng.uniform(-reach, reach, (int(rng.integers(2, 12)), 2))
                power = float(rng.uniform(0.1, machine.laser.max_power))
                layer_runs.append(Run(pts, power, float(rng.uniform(50, machine.laser.max_speed)), 2500.0))
            scan = Scan(number, i * t, layer_runs, 1.5)
        recoats.append(Recoat(n, n * down, n * up, scan))
    return PrintJob("abc123def456", "part", down, up, laser_on, recoats), machine


def written(tmp_path, name="job.tenthjob", **kw):
    job, machine = make_job(**kw)
    return write_bundle(job, machine, tmp_path / name), job, machine


def f32(x):
    return float(np.float32(x))


# ---------------------------------------------------------------------------------------------------------
# rebuilding a bundle with changes, to test the reader
# ---------------------------------------------------------------------------------------------------------


def members(path):
    with zipfile.ZipFile(path) as zf:
        return [(i.filename, zf.read(i)) for i in zf.infolist()]


def repack(path, items, out=None, resign=True, method=zipfile.ZIP_DEFLATED):
    """Write `items` [(name, bytes)] as a zip. With resign, manifest.json's checksums are made to match, so
    the test reaches the check after the SHA-256 one."""
    items = list(items)
    if resign:
        names = [n for n, _ in items]
        if B.MANIFEST in names:
            k = names.index(B.MANIFEST)
            m = json.loads(items[k][1])
            m["files"] = {n: hashlib.sha256(d).hexdigest() for n, d in items if n != B.MANIFEST}
            if B.MACHINE in m["files"]:
                m["machine_sha256"] = m["files"][B.MACHINE]
            items[k] = (B.MANIFEST, json.dumps(m, indent=2).encode())
    out = out or path
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in items:
            if isinstance(name, str):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.filename = name  # keep the raw name: on Windows ZipInfo turns a backslash into "/"
            else:
                info = name
            zf.writestr(info, data, compress_type=method)
    return out


def change(path, name, fn, resign=True):
    """Replace member `name` with fn(old bytes); fn may return None to drop it."""
    items = []
    for n, d in members(path):
        if n == name:
            d = fn(d)
            if d is None:
                continue
        items.append((n, d))
    return repack(path, items, resign=resign)


def change_json(path, name, fn, resign=True):
    def edit(d):
        obj = json.loads(d)
        fn(obj)
        return json.dumps(obj, indent=2).encode()

    return change(path, name, edit, resign)


def vec_body(data):
    return bytearray(data[:-4])


def with_crc(body):
    return bytes(body) + struct.pack("<I", zlib.crc32(bytes(body)))


def central_entry(path, name):
    """Offset of `name`'s entry in the zip's central directory (PKWARE APPNOTE 4.3.12)."""
    raw = pathlib.Path(path).read_bytes()
    with zipfile.ZipFile(path) as zf:
        at = zf.start_dir
    while raw[at : at + 4] == b"PK\x01\x02":
        n, m, k = struct.unpack_from("<HHH", raw, at + 28)
        if raw[at + 46 : at + 46 + n] == name.encode():
            return at
        at += 46 + n + m + k
    raise KeyError(name)


def data_span(raw, info):
    name_len, extra_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
    start = info.header_offset + 30 + name_len + extra_len
    return start, start + info.compress_size


def refused(path, *words, limits=None, expected_sha256=None):
    with pytest.raises(BundleError) as e:
        Bundle.open(path, limits, expected_sha256=expected_sha256)
    msg = str(e.value)
    for w in words:
        assert w.lower() in msg.lower(), msg
    return msg


# ---------------------------------------------------------------------------------------------------------
# round trips
# ---------------------------------------------------------------------------------------------------------


def test_round_trip_of_a_multi_layer_job(tmp_path):
    path, job, machine = written(tmp_path, base=4, scanned=8, cover=3, empty=(3,))
    with Bundle.open(path) as b:
        m = b.manifest
        assert (m["format"], m["version"], m["id"], m["name"]) == ("tenth-job-bundle", 1, job.id, "part")
        assert m["made_by"].startswith("Tenth Slicer ") and m["machine"] == machine.name
        assert (b.powder_layers, b.laser_layers, b.laser_on) == (15, 7, False)
        assert m["laser_seconds"] == pytest.approx(7 * 1.5)
        assert b.machine == machine
        assert (b.layer_mm, b.feed_mm) == pytest.approx((0.1, 0.12))
        assert len(b.recoats) == len(job.recoats)
        for got, want in zip(b.recoats, job.recoats):
            assert isinstance(got, RecoatStep) and got.number == want.number
            assert abs(got.build_down_mm - want.build_down) <= 1e-3 and abs(got.feed_up_mm - want.feed_up) <= 1e-3
            assert got.scan == (want.scan.number if want.scan else None)
        for scan in job.scans:
            got = b.read_layer(scan.number)
            assert got.number == scan.number
            assert abs(got.z - scan.z) <= 1e-3  # 1 um
            assert len(got.runs) == len(scan.runs)
            for want, run in zip(scan.runs, got.runs):
                assert run.points.shape == want.points.shape and run.points.dtype == float
                assert np.abs(run.points - want.points).max() <= 0.5e-3 + 1e-9  # rounded to the nearest um
                assert run.power == 0.0  # laser off: every power written as 0
                assert (run.speed, run.jump) == (f32(want.speed), f32(want.jump))
        assert [layer.number for layer in b.iter_layers()] == list(range(1, 8))


def test_round_trip_with_the_laser_explicitly_armed_keeps_every_power(tmp_path):
    path, job, _ = written(tmp_path, laser_on=True, seed=3)
    with Bundle.open(path) as b:
        assert b.laser_on is True
        for scan in job.scans:
            for want, run in zip(scan.runs, b.read_layer(scan.number).runs):
                assert run.power == f32(want.power) and run.power > 0
                assert (run.speed, run.jump) == (f32(want.speed), f32(want.jump))


@pytest.mark.parametrize("seed", range(12))
def test_random_jobs_round_trip(tmp_path, seed):
    rng = np.random.default_rng(1000 + seed)
    kw = dict(
        seed=seed,
        base=int(rng.integers(0, 6)),
        scanned=int(rng.integers(0, 15)),
        cover=int(rng.integers(0, 6)),
        laser_on=bool(seed % 2),
        runs=int(rng.integers(1, 20)),
        reach=47.5,  # all the way to the edge of the 95 mm field
    )
    if kw["base"] + kw["scanned"] + kw["cover"] == 0:
        kw["cover"] = 1
    path, job, _ = written(tmp_path, **kw)
    with Bundle.open(path) as b:
        assert b.laser_layers == len(job.scans) and b.powder_layers == len(job.recoats)
        for scan, got in zip(job.scans, b.iter_layers()):
            for want, run in zip(scan.runs, got.runs):
                assert np.abs(run.points - want.points).max() <= 0.5e-3 + 1e-9
                assert run.power == (f32(want.power) if job.laser_on else 0.0)
        assert max(b.extent_mm) <= 47.5


def test_a_powder_only_job_has_no_layer_files(tmp_path):
    path, job, _ = written(tmp_path, base=5, scanned=0, cover=5)
    with Bundle.open(path) as b:
        assert (b.powder_layers, b.laser_layers) == (10, 0)
        assert [n for n, _ in members(path)] == ["manifest.json", "machine.json", "process.json"]
        assert all(r.scan is None for r in b.recoats)
        with pytest.raises(BundleError, match="no laser layer 1"):
            b.read_layer(1)


def test_vec_encode_decode_and_its_crc():
    layer = ScanLayer(7, 1.234, [VecRun(np.array([[0.0, 0.0], [1.0005, -2.5]]), 3.0, 500.0, 2000.0)])
    data = encode_vec(layer)
    assert data[:4] == b"TVEC" and len(data) == 18 + 16 + 2 * 8 + 4
    back = decode_vec(data)
    assert (back.number, back.z) == (7, 1.234)
    assert np.abs(back.runs[0].points - layer.runs[0].points).max() <= 0.5e-3
    for i in range(len(data)):
        bad = bytearray(data)
        bad[i] ^= 0x20
        with pytest.raises(BundleError):
            decode_vec(bytes(bad))


def test_the_same_job_gives_the_same_bytes_and_one_checksum(tmp_path):
    a, _, _ = written(tmp_path, "a.tenthjob", seed=5)
    b, _, _ = written(tmp_path, "b.tenthjob", seed=5)
    assert pathlib.Path(a).read_bytes() == pathlib.Path(b).read_bytes()
    with Bundle.open(a) as bundle:
        assert bundle.sha256 == file_sha256(a) == hashlib.sha256(pathlib.Path(a).read_bytes()).hexdigest()


def test_members_are_in_print_order_with_sizes_in_the_local_headers(tmp_path):
    """What makes the file streamable: a reader walking local headers from the top meets each layer in
    order, with its size and CRC already known (no trailing data descriptors)."""
    path, job, _ = written(tmp_path, scanned=5)
    raw = pathlib.Path(path).read_bytes()
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
    assert [i.filename for i in infos] == ["manifest.json", "machine.json", "process.json"] + [
        f"layers/{k:05d}.vec" for k in range(1, 6)
    ]
    for info in infos:
        sig, _, flags, method, _, _, crc, csize, usize = struct.unpack_from("<4sHHHHHIII", raw, info.header_offset)
        assert sig == b"PK\x03\x04" and not flags & 0x08 and method == zipfile.ZIP_DEFLATED
        assert (crc, csize, usize) == (info.CRC, info.compress_size, info.file_size)


# ---------------------------------------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------------------------------------


def test_writing_never_overwrites_and_needs_the_extension(tmp_path):
    path, job, machine = written(tmp_path)
    with pytest.raises(BundleError, match="already exists"):
        write_bundle(job, machine, path)
    assert write_bundle(job, machine, path, overwrite=True) == path
    with pytest.raises(BundleError, match=r"\.tenthjob"):
        write_bundle(job, machine, tmp_path / "job.zip")


def test_a_failed_write_leaves_nothing_behind(tmp_path, monkeypatch):
    job, machine = make_job()
    calls = []
    real = zipfile.ZipFile.writestr

    def failing(self, *a, **k):
        calls.append(1)
        if len(calls) == 3:
            raise OSError("disk full")
        return real(self, *a, **k)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", failing)
    with pytest.raises(OSError, match="disk full"):
        write_bundle(job, machine, tmp_path / "job.tenthjob")
    assert os.listdir(tmp_path) == []


def test_a_job_the_printer_would_refuse_is_never_written(tmp_path):
    job, machine = make_job()
    job.scans[0].runs[0].points[0] = [60.0, 0.0]  # outside the 95 mm field
    with pytest.raises(BundleError, match="printer would refuse it.*outside"):
        write_bundle(job, machine, tmp_path / "job.tenthjob")
    job, machine = make_job()
    job.scans[1].runs[0].speed = float("nan")
    with pytest.raises(BundleError, match="not a normal number"):
        write_bundle(job, machine, tmp_path / "job.tenthjob")
    job, machine = make_job()
    job.scans[0].runs[0].points = np.array([[1.0, 1.0]])  # one point: nothing to mark
    with pytest.raises(BundleError, match="at least two"):
        write_bundle(job, machine, tmp_path / "job.tenthjob")
    assert os.listdir(tmp_path) == []


def test_a_laser_off_job_never_carries_power_even_if_the_slicer_set_some(tmp_path):
    path, job, _ = written(tmp_path, laser_on=False)
    assert all(run.power > 0 for scan in job.scans for run in scan.runs)  # the slice has real powers
    with Bundle.open(path) as b:
        assert all(run.power == 0.0 for layer in b.iter_layers() for run in layer.runs)


def test_size_of_a_sample_job_against_the_text_laser_file(tmp_path):
    """A 20 mm square part, 100 scanned layers of 0.1 mm hatching plus a contour, 30 base and 20 cover."""
    machine = builtin_profile()
    s, hatch = 10.0, 0.1
    square = np.array([[-s, -s], [s, -s], [s, s], [-s, s], [-s, -s]])
    ys = np.arange(-s + hatch / 2, s, hatch)
    recoats, n_scan = [], 0
    for n in range(1, 151):
        i, scan = n - 30, None
        if 1 <= i <= 100:
            n_scan += 1
            runs = [Run(square, 4.0, 400.0, 2500.0)]
            runs += [
                Run(np.array([[-s, y], [s, y]] if k % 2 == 0 else [[s, y], [-s, y]]), 5.0, 500.0, 2500.0)
                for k, y in enumerate(ys)
            ]
            scan = Scan(n_scan, i * 0.1, runs, 1.0)
        recoats.append(Recoat(n, n * 0.1, n * 0.12, scan))
    job = PrintJob("sample000001", "sample", 0.1, 0.12, False, recoats)
    path = write_bundle(job, machine, tmp_path / "sample.tenthjob")
    TenthWriter().write(job, str(tmp_path), machine.laser)
    size, text = os.path.getsize(path), os.path.getsize(tmp_path / "job.tls")
    print(f"\nsample job: {size} bytes as .tenthjob, {text} bytes as job.tls text ({size / text:.0%})")
    with Bundle.open(path) as b:
        assert b.laser_layers == 100 and len(b.read_layer(50).runs) == 1 + len(ys)
    assert size < text


def test_a_real_make_job_build_round_trips(tmp_path):
    """Only where the slicer's own dependencies are installed."""
    pytest.importorskip("scipy")
    from xeroform.config import SliceConfig
    from xeroform.job import make_job as real_make_job
    from xeroform.layers import Contour, Hatch, Layer, ScanParams

    sq = np.array([[-5, -5], [5, -5], [5, 5], [-5, 5], [-5, -5]], dtype=float)
    fill = np.array([[[-5, 0], [5, 0]], [[5, 1], [-5, 1]]], dtype=float)
    layers = [Layer(i * 0.1, [Contour(sq, ScanParams(4, 400))], [Hatch(fill, ScanParams(5, 500))]) for i in (1, 2, 3)]
    machine = builtin_profile()
    job = real_make_job(layers, SliceConfig(), machine, "part")
    with Bundle.open(write_bundle(job, machine, tmp_path / "real.tenthjob")) as b:
        assert (b.powder_layers, b.laser_layers) == (len(job.recoats), 3)
        assert b.check_against(machine) == []


# ---------------------------------------------------------------------------------------------------------
# every corruption is refused, with a clear message
# ---------------------------------------------------------------------------------------------------------


def test_a_flipped_byte_in_each_member_is_refused(tmp_path):
    """Every byte of every member's stored data, one bit flipped. Only the padding bits after the end of a
    deflate stream are read by nothing at all; a flip there must leave the job exactly as it was, and the
    upload checksum (expected_sha256) catches it too."""
    path, _, _ = written(tmp_path, scanned=3)
    raw = pathlib.Path(path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
    assert len(infos) == 6
    rng = np.random.default_rng(7)
    target = tmp_path / "bad.tenthjob"
    for info in infos:
        start, end = data_span(raw, info)
        for at in range(start, end):
            bad = bytearray(raw)
            bad[at] ^= 1 << int(rng.integers(0, 8))
            target.write_bytes(bad)
            refused(target, "checksum", expected_sha256=sha)
            if at < end - 1:
                refused(target, info.filename)
            else:
                try:
                    Bundle.open(target).close()  # padding: nothing changed that anyone reads
                except BundleError as e:
                    assert info.filename in str(e)


def test_with_the_upload_checksum_any_flipped_bit_is_refused(tmp_path):
    path, _, _ = written(tmp_path, scanned=3)
    raw = pathlib.Path(path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    with Bundle.open(path, expected_sha256=sha.upper()) as b:  # hex case doesn't matter
        assert b.sha256 == sha
    rng = np.random.default_rng(99)
    target = tmp_path / "bad.tenthjob"
    for at in rng.integers(0, len(raw), 300):
        bad = bytearray(raw)
        bad[at] ^= 1 << int(rng.integers(0, 8))
        target.write_bytes(bad)
        refused(target, "checksum it was sent with", expected_sha256=sha)


@pytest.mark.parametrize("name", ["machine.json", "process.json", "layers/00002.vec"])
def test_a_changed_member_fails_its_sha256(tmp_path, name):
    path, _, _ = written(tmp_path, scanned=3)

    def edit(d):
        if name.endswith(".vec"):
            body = vec_body(d)
            body[-1] ^= 0x01
            return with_crc(body)  # valid CRC, so only the SHA-256 can catch it
        return d.replace(b"\n", b"\n ", 1)  # still valid JSON

    change(path, name, edit, resign=False)
    refused(path, name, "SHA-256" if name != "machine.json" else "machine_sha256")


def test_a_changed_manifest_checksum_is_refused(tmp_path):
    path, _, _ = written(tmp_path)

    def edit(m):
        m["files"]["layers/00001.vec"] = "0" * 64

    change_json(path, "manifest.json", edit, resign=False)
    refused(path, "layers/00001.vec", "SHA-256")


def test_a_missing_member_is_refused(tmp_path):
    path, _, _ = written(tmp_path, scanned=4)
    for gone in ["layers/00002.vec", "machine.json", "process.json", "manifest.json", "layers/00004.vec"]:
        p = repack(path, [(n, d) for n, d in members(path) if n != gone], out=tmp_path / "x.tenthjob", resign=False)
        refused(p, gone, "missing")


@pytest.mark.parametrize("extra", ["notes.txt", "layers/00099.vec", "layers/", "Manifest.json"])
def test_an_extra_member_is_refused(tmp_path, extra):
    path, _, _ = written(tmp_path)
    repack(path, [*members(path), (extra, b"x")], resign=False)
    refused(path, "isn't part of a job", extra)


@pytest.mark.parametrize(
    "bad",
    [
        "../manifest.json",
        "../../etc/cron.d/evil",
        "/etc/passwd",
        "layers/../../x.vec",
        "layers/../manifest.json",
        "C:/Windows/x.vec",
        "C:x",
        "layers\\00001.vec",
        "layers/./00001.vec",
        "layers//00001.vec",
        "./manifest.json",
        "layers/0001\x01.vec",
    ],
)
def test_path_traversal_names_are_refused(tmp_path, bad):
    path, _, _ = written(tmp_path)
    repack(path, [*members(path), (bad, b"x")], resign=False)
    refused(path, "unsafe")
    # also when the bad name replaces a real member
    items = [(bad if n == "layers/00001.vec" else n, d) for n, d in members(path) if n != bad]
    repack(path, items, resign=False)
    refused(path, "unsafe")


def test_a_hidden_nul_in_a_name_is_refused(tmp_path):
    """zipfile cuts a name at a NUL, so 'layers/0<NUL>001.vec' would read as 'layers/0'. Refused."""
    path, _, _ = written(tmp_path)
    raw = bytearray(pathlib.Path(path).read_bytes())
    entry = central_entry(path, "layers/00001.vec")
    raw[entry + 46 + 8] = 0
    pathlib.Path(path).write_bytes(bytes(raw))
    refused(path, "unsafe", "NUL")


def test_duplicate_members_are_refused(tmp_path):
    path, _, _ = written(tmp_path)
    items = members(path)
    with pytest.warns(UserWarning):
        repack(path, [*items, items[3]], resign=False)
    refused(path, "twice")


def test_members_out_of_order_are_refused(tmp_path):
    path, _, _ = written(tmp_path, scanned=3)
    items = members(path)
    items[3], items[4] = items[4], items[3]
    repack(path, items, resign=False)
    refused(path, "out of order")
    items = members(path)
    items[0], items[1] = items[1], items[0]
    repack(path, items, resign=False)
    refused(path, "out of order")


def test_an_oversized_member_is_refused(tmp_path):
    path, _, _ = written(tmp_path, runs=30)
    big = max(os.path.getsize(path), 1)
    refused(path, "layers/", "limit", limits=Limits(max_layer_bytes=200))
    sizes = {n: len(d) for n, d in members(path)}
    assert sizes["machine.json"] > sizes["manifest.json"]
    refused(path, "machine.json", "limit", limits=Limits(max_json_bytes=sizes["machine.json"] - 1))
    refused(path, "unpacks to", limits=Limits(max_total_bytes=1000))
    refused(path, "job file is", limits=Limits(max_file_bytes=big - 1))
    refused(path, "members", limits=Limits(max_members=4))
    with Bundle.open(path, Limits(max_file_bytes=big)):
        pass


def test_a_zip_bomb_is_refused_before_it_is_unpacked(tmp_path, monkeypatch):
    path, _, _ = written(tmp_path)
    items = members(path)
    bomb = b"\0" * (24 * 1024 * 1024)  # 24 MB of zeros packs to about 24 kB
    items = [(n, bomb if n == "layers/00001.vec" else d) for n, d in items]
    repack(path, items, resign=True)
    reads = []
    real = Bundle._read
    monkeypatch.setattr(
        Bundle, "_read", lambda self, info, cap: (reads.append(info.filename), real(self, info, cap))[1]
    )
    refused(path, "zip bomb", "layers/00001.vec")
    assert reads == []  # refused from the header, before any member was unpacked


@pytest.mark.parametrize("field, value", [(24, 10), (24, 10**6), (20, 3), (16, 0)])
def test_a_lying_size_or_crc_in_the_index_is_refused(tmp_path, field, value):
    """The central directory says one thing (uncompressed size, compressed size, CRC-32) and the local
    header and the data another. The reader believes neither on its own."""
    path, _, _ = written(tmp_path)
    raw = bytearray(pathlib.Path(path).read_bytes())
    struct.pack_into("<I", raw, central_entry(path, "process.json") + field, value)
    pathlib.Path(path).write_bytes(bytes(raw))
    refused(path, "process.json")


def test_a_size_that_lies_in_both_headers_cannot_unpack_past_the_cap(tmp_path):
    """Both headers claim a small size; the deflate data holds far more. The reader stops at the cap."""
    path, _, _ = written(tmp_path)
    items = members(path)
    repack(path, [(n, (d + b" " * 200_000) if n == "process.json" else d) for n, d in items])
    raw = bytearray(pathlib.Path(path).read_bytes())
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo("process.json")
    small = len(dict(items)["process.json"])
    struct.pack_into("<I", raw, info.header_offset + 22, small)  # local header: uncompressed size
    struct.pack_into("<I", raw, central_entry(path, "process.json") + 24, small)
    pathlib.Path(path).write_bytes(bytes(raw))
    others = max(len(dict(items)[n]) for n in ("manifest.json", "machine.json"))
    refused(path, "process.json", "limit", limits=Limits(max_json_bytes=max(small, others) + 10))
    refused(path, "process.json", "damaged")


def test_stray_bytes_and_overlapping_members_are_refused(tmp_path):
    path, _, _ = written(tmp_path)
    raw = pathlib.Path(path).read_bytes()
    (tmp_path / "prefixed.tenthjob").write_bytes(b"#!/bin/sh\necho hi\n" + raw)  # zipfile copes; we refuse
    refused(tmp_path / "prefixed.tenthjob", "stray bytes")
    bad = bytearray(raw)
    with zipfile.ZipFile(path) as zf:
        first = zf.getinfo("manifest.json")
    entry = central_entry(path, "machine.json")
    struct.pack_into("<I", bad, entry + 42, first.header_offset)  # machine.json points at manifest.json's bytes
    (tmp_path / "overlap.tenthjob").write_bytes(bytes(bad))
    refused(tmp_path / "overlap.tenthjob", "machine.json")


def test_a_wrong_crc_in_a_vec_is_refused(tmp_path):
    path, _, _ = written(tmp_path)

    def edit(d):
        return d[:-4] + struct.pack("<I", (struct.unpack("<I", d[-4:])[0] ^ 1))

    change(path, "layers/00002.vec", edit)  # resigned: the SHA-256 matches, only the CRC is wrong
    refused(path, "layers/00002.vec", "CRC")


def rows_edit(path, fn):
    def edit(p):
        fn(p["recoats"])

    change_json(path, "process.json", edit)


def test_gaps_in_scan_numbers_are_refused(tmp_path):
    path, _, _ = written(tmp_path, base=2, scanned=5, cover=1)
    rows_edit(path, lambda rows: rows[4].__setitem__(3, 4))  # powder layer 5 should draw laser layer 3
    refused(path, "laser layer 4", "next one is 3")


@pytest.mark.parametrize(
    "fn, words",
    [
        (lambda rows: rows[3].__setitem__(3, 1), ["laser layer 1", "next one is 2"]),  # the same layer twice
        (lambda rows: rows[-1].__setitem__(3, 6), ["draws 6 laser layers"]),  # a layer that doesn't exist
        (lambda rows: rows[-1].__setitem__(3, 9), ["laser layer 9", "next one is 6"]),
        (lambda rows: rows[2].__setitem__(3, 0), ["process.json"]),  # one layer never drawn
        (lambda rows: rows[0].__setitem__(3, -1), ["laser layer -1"]),
        (lambda rows: rows[0].__setitem__(3, True), ["4 whole numbers"]),
        (lambda rows: rows[0].__setitem__(0, 2), ["numbered 2"]),
        (lambda rows: rows.pop(), ["powder layers"]),
        (lambda rows: rows[1].append(0), ["4 whole numbers"]),
        (lambda rows: rows[1].__setitem__(1, 150.5), ["4 whole numbers"]),
    ],
)
def test_recoats_reference_only_real_layers_once_each(tmp_path, fn, words):
    path, _, _ = written(tmp_path, base=2, scanned=5, cover=1)
    rows_edit(path, fn)
    refused(path, *words)


@pytest.mark.parametrize(
    "fn, words",
    [
        (lambda rows: rows[4].__setitem__(1, rows[3][1] - 100), ["build bed", "further down"]),
        (lambda rows: rows[4].__setitem__(1, rows[3][1]), ["build bed", "further down"]),
        (lambda rows: rows[0].__setitem__(1, 0), ["build bed"]),
        (lambda rows: rows[4].__setitem__(2, rows[3][2] - 1), ["feed bed", "further up"]),
        (lambda rows: rows[6].__setitem__(1, rows[6][1] + 30), ["not 7 layers"]),  # drift
        (lambda rows: rows[6].__setitem__(2, rows[6][2] + 30), ["not 7 feeds"]),
    ],
)
def test_bed_totals_must_keep_moving_the_right_way(tmp_path, fn, words):
    path, _, _ = written(tmp_path, base=2, scanned=5, cover=1)
    rows_edit(path, fn)
    refused(path, *words)


def test_laser_off_with_nonzero_power_is_refused(tmp_path):
    path, _, _ = written(tmp_path)

    def edit(d):
        body = vec_body(d)
        struct.pack_into("<f", body, 18, 5.0)  # the first run's power
        return with_crc(body)

    change(path, "layers/00001.vec", edit)
    refused(path, "laser is off", "5 W")


def test_a_swapped_machine_json_is_refused(tmp_path):
    path, _, _ = written(tmp_path)
    other = json.dumps(builtin_profile("tenth-manta").to_dict(), indent=2).encode()
    change(path, "machine.json", lambda d: other, resign=False)
    refused(path, "machine.json", "machine_sha256")

    # only the files list updated, machine_sha256 left alone: still caught
    path, _, _ = written(tmp_path, "b.tenthjob")

    def files_only(m):
        m["files"]["machine.json"] = hashlib.sha256(other).hexdigest()

    change(path, "machine.json", lambda d: other, resign=False)
    change_json(path, "manifest.json", files_only, resign=False)
    refused(path, "machine_sha256")

    # fully re-signed with a printer whose screws are different: the job doesn't fit the profile inside it
    path, _, _ = written(tmp_path, "c.tenthjob")
    odd = MachineProfile(build=Bed(lead=8.0))
    change(path, "machine.json", lambda d: json.dumps(odd.to_dict()).encode())
    refused(path, "doesn't fit the printer profile", "whole number of motor steps")

    path, _, _ = written(tmp_path, "d.tenthjob")
    change(path, "machine.json", lambda d: b'{"format": "tenth-machine", "version": 1, "board": "nope"}')
    refused(path, "not a valid printer profile")


@pytest.mark.parametrize(
    "fn, words",
    [
        (lambda m: m.update(format="tenth-job"), ["not a Tenth job file"]),
        (lambda m: m.update(version=2), ["version 2"]),
        (lambda m: m.update(surprise=1), ["unknown fields", "surprise"]),
        (lambda m: m.pop("laser_seconds"), ["missing laser_seconds"]),
        (lambda m: m.update(laser_on="yes"), ["laser_on"]),
        (lambda m: m.update(laser_on=1), ["laser_on"]),
        (lambda m: m.update(laser_layers=5), ["missing layers/00005.vec"]),
        (lambda m: m.update(laser_layers=3), ["isn't part of a job"]),
        (lambda m: m.update(powder_layers=12), ["powder layers"]),
        (lambda m: m.update(powder_layers=True), ["powder_layers"]),
        (lambda m: m.update(id="../x"), ["id"]),
        (lambda m: m.update(name="a\nG28"), ["name"]),
        (lambda m: m.update(made_by="Other Slicer"), ["Tenth Slicer"]),
        (lambda m: m.update(laser_seconds=-1), ["laser_seconds"]),
        (lambda m: m.update(machine_sha256="ABC"), ["machine_sha256"]),
        (lambda m: m.update(files=[]), ["files"]),
        (lambda m: m["files"].update({"extra.txt": "0" * 64}), ["files"]),
    ],
)
def test_manifest_problems_are_refused(tmp_path, fn, words):
    path, _, _ = written(tmp_path, scanned=4)
    change_json(path, "manifest.json", fn, resign=False)
    refused(path, *words)


@pytest.mark.parametrize(
    "text, words",
    [
        (b'{"format": "tenth-job-bundle", "format": "tenth-job-bundle"}', ["twice"]),
        (b'{"laser_seconds": NaN}', ["NaN"]),
        (b"[" * 100_000, ["nested too deeply"]),
        (b"\xff\xfe", ["UTF-8"]),
        (b"not json", ["not valid JSON"]),
        (b"[]", ["group of settings"]),
    ],
)
def test_broken_json_is_refused(tmp_path, text, words):
    path, _, _ = written(tmp_path)
    change(path, "manifest.json", lambda d: text, resign=False)
    refused(path, *words)


def test_process_json_problems_are_refused(tmp_path):
    cases = [
        (
            lambda p: p.update(layer_mm=0.105, recoats=[[n, n * 105, u, sc] for n, _, u, sc in p["recoats"]]),
            ["motor steps"],
        ),
        (
            lambda p: p.update(feed_mm=0.125, recoats=[[n, d, n * 125, sc] for n, d, _, sc in p["recoats"]]),
            ["feeds 0.125"],
        ),
        (
            lambda p: p.update(feed_mm=0.13, recoats=[[n, d, n * 130, sc] for n, d, _, sc in p["recoats"]]),
            ["gives 0.12"],
        ),
        (lambda p: p.update(cool_rate=0.05), ["cool_rate"]),
        (lambda p: p.update(spread_wait=-1), ["spread_wait"]),
        (lambda p: p["temps"].update(piston=999), ["temps.piston"]),
        (lambda p: p["temps"].pop("lamps"), ["missing lamps"]),
        (lambda p: p.update(extra=1), ["unknown fields"]),
        (lambda p: p.update(recoats={}), ["powder layers"]),
    ]
    for k, (fn, words) in enumerate(cases):
        path, _, _ = written(tmp_path, f"p{k}.tenthjob")
        change_json(path, "process.json", fn)
        refused(path, *words)


def test_heat_the_profile_cannot_give_is_refused(tmp_path):
    # the lamps have no sensor in the built-in profile, so heating them is refused
    path, _, _ = written(tmp_path)
    change_json(path, "process.json", lambda p: p["temps"].update(lamps=100))
    refused(path, "lamps", "no sensor")


def vec_case(path, name, fn):
    change(path, name, lambda d: with_crc(fn(vec_body(d))))


@pytest.mark.parametrize(
    "fn, words",
    [
        (lambda b: b.__setitem__(slice(0, 4), b"XVEC") or b, ["wrong magic"]),
        (lambda b: struct.pack_into("<H", b, 4, 2) or b, ["version 2"]),
        (lambda b: struct.pack_into("<I", b, 6, 3) or b, ["says it is laser layer 3"]),
        (lambda b: struct.pack_into("<i", b, 10, 0) or b, ["not above"]),
        (lambda b: struct.pack_into("<i", b, 10, 150) or b, ["doesn't match the powder layer"]),
        (lambda b: struct.pack_into("<I", b, 14, 10**9) or b, ["runs"]),
        (lambda b: struct.pack_into("<I", b, 14, 0) or b, ["extra bytes"]),
        (lambda b: struct.pack_into("<I", b, 18 + 12, 10**8) or b, ["points"]),
        (lambda b: b + b"\0\0\0\0", ["extra bytes"]),
        (lambda b: struct.pack_into("<f", b, 18 + 4, 0.0) or b, ["speed 0"]),
        (lambda b: struct.pack_into("<f", b, 18 + 4, float("nan")) or b, ["speed nan"]),
        (lambda b: struct.pack_into("<f", b, 18 + 8, 4000.0) or b, ["jump speed 4000"]),
        (lambda b: struct.pack_into("<i", b, 18 + 16, 47_502) or b, ["outside the 95 mm"]),
        (lambda b: struct.pack_into("<i", b, 18 + 20, -(2**31)) or b, ["outside the 95 mm"]),
        (lambda b: b[:20], ["ends in the middle", "more than"]),
    ],
)
def test_bad_vec_contents_are_refused(tmp_path, fn, words):
    path, _, _ = written(tmp_path)
    vec_case(path, "layers/00002.vec", fn)
    msg = refused(path, "layers/00002.vec")
    assert any(w.lower() in msg.lower() for w in words), msg


def test_power_limits_with_the_laser_armed(tmp_path):
    for value, words in ((10.5, "outside 0 to 10 W"), (-1.0, "outside 0 to 10 W"), (float("inf"), "inf")):
        path, _, _ = written(tmp_path, f"armed{value}.tenthjob", laser_on=True)
        vec_case(path, "layers/00001.vec", lambda b, v=value: struct.pack_into("<f", b, 18, v) or b)
        refused(path, "layers/00001.vec", words)


def test_a_one_point_run_is_refused(tmp_path):
    path, _, _ = written(tmp_path)
    layer = decode_vec(dict(members(path))["layers/00001.vec"])
    layer.runs[0] = VecRun(np.array([[1.0, 2.0]]), 0.0, 100.0, 2500.0)
    data = bytearray(B._HEAD.pack(b"TVEC", 1, 1, round(layer.z * 1000), len(layer.runs)))
    for r in layer.runs:
        data += B._RUN.pack(r.power, r.speed, r.jump, len(r.points))
        data += np.rint(r.points * 1000).astype("<i4").tobytes()
    change(path, "layers/00001.vec", lambda d: with_crc(data))
    refused(path, "fewer than two points")


@pytest.mark.parametrize("content", [b"", b"PK\x03\x04 not really", b"hello world" * 100])
def test_files_that_are_not_zips_are_refused(tmp_path, content):
    p = tmp_path / "x.tenthjob"
    p.write_bytes(content)
    refused(p, "not a Tenth job file")


def test_a_truncated_or_missing_file_is_refused(tmp_path):
    path, _, _ = written(tmp_path)
    raw = pathlib.Path(path).read_bytes()
    for cut in (len(raw) - 1, len(raw) // 2, 100):
        (tmp_path / "cut.tenthjob").write_bytes(raw[:cut])
        refused(tmp_path / "cut.tenthjob")
    refused(tmp_path / "nothing-here.tenthjob", "could not open")


def test_encrypted_other_compression_and_links_are_refused(tmp_path):
    path, _, _ = written(tmp_path)
    repack(path, members(path), method=zipfile.ZIP_LZMA, resign=False)
    refused(path, "compression method")

    path, _, _ = written(tmp_path, "b.tenthjob")
    items = members(path)
    link = zipfile.ZipInfo("layers/00001.vec", date_time=(1980, 1, 1, 0, 0, 0))
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    repack(path, [(link if n == "layers/00001.vec" else n, d) for n, d in items], resign=False)
    refused(path, "link")

    path, _, _ = written(tmp_path, "c.tenthjob")
    raw = bytearray(pathlib.Path(path).read_bytes())
    entry = central_entry(path, "manifest.json")
    struct.pack_into("<H", raw, entry + 8, struct.unpack_from("<H", raw, entry + 8)[0] | 0x1)
    pathlib.Path(path).write_bytes(bytes(raw))
    refused(path, "encrypted")


def test_random_byte_flips_never_crash_and_never_change_what_is_read(tmp_path):
    """Property: flip any byte of the file. The reader either refuses with BundleError, or (the byte was in a
    field nothing reads, like a timestamp) opens it and reads back exactly the original job."""
    path, _, _ = written(tmp_path, scanned=4, runs=4)
    raw = pathlib.Path(path).read_bytes()
    with Bundle.open(path) as b:
        good = [
            (layer.z, [(r.points.copy(), r.power, r.speed, r.jump) for r in layer.runs]) for layer in b.iter_layers()
        ]
        good_recoats = list(b.recoats)
    rng = np.random.default_rng(1234)
    target = tmp_path / "flip.tenthjob"
    opened = 0
    for at in rng.integers(0, len(raw), 400):
        bad = bytearray(raw)
        bad[at] ^= 1 << int(rng.integers(0, 8))
        target.write_bytes(bad)
        try:
            b = Bundle.open(target)
        except BundleError:
            continue
        opened += 1
        with b:
            assert b.recoats == good_recoats
            for (z, runs), layer in zip(good, b.iter_layers()):
                assert layer.z == z
                for (pts, power, speed, jump), r in zip(runs, layer.runs):
                    assert np.array_equal(pts, r.points) and (power, speed, jump) == (r.power, r.speed, r.jump)
    assert opened < 400  # most flips must be caught


# ---------------------------------------------------------------------------------------------------------
# lazy reads
# ---------------------------------------------------------------------------------------------------------


def test_reading_a_layer_opens_only_that_layer(tmp_path):
    path, _, _ = written(tmp_path, scanned=6)
    with Bundle.open(path) as b:
        opened = []
        real = b._read
        b._read = lambda info, cap: (opened.append(info.filename), real(info, cap))[1]
        layer = b.read_layer(4)
        assert opened == ["layers/00004.vec"] and layer.number == 4
        assert not any(isinstance(v, np.ndarray) for v in vars(b).values())  # opening kept no laser data
        for bad in (0, 7, -1, True, "1", 1.0):
            with pytest.raises(BundleError, match="no laser layer"):
                b.read_layer(bad)
        assert opened == ["layers/00004.vec"]


def test_a_layer_changed_on_disk_after_opening_is_caught(tmp_path):
    path, _, _ = written(tmp_path, scanned=3)
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo("layers/00002.vec")
    with Bundle.open(path) as b:
        with open(path, "r+b") as f:
            f.seek(info.header_offset + 26)
            name_len, extra_len = struct.unpack("<HH", f.read(4))
            at = info.header_offset + 30 + name_len + extra_len + info.compress_size // 2
            f.seek(at)
            byte = f.read(1)[0]
            f.seek(at)
            f.write(bytes([byte ^ 0xFF]))
        assert b.read_layer(1).number == 1  # the other layers are untouched
        with pytest.raises(BundleError, match="layers/00002.vec"):
            b.read_layer(2)


# ---------------------------------------------------------------------------------------------------------
# check_against: can this job run on the printer it was uploaded to?
# ---------------------------------------------------------------------------------------------------------


def test_the_printer_it_was_made_for_fits(tmp_path):
    path, _, machine = written(tmp_path, laser_on=True)
    with Bundle.open(path) as b:
        assert b.check_against(machine) == []
        assert b.check_against(builtin_profile("tenth-manta")) == []  # another board, same mechanics
        assert b.check_against(MachineProfile(laser=Laser(field=120.0, max_power=20.0))) == []  # bigger is fine
        # recalibrated mirrors and retuned delays: the same file still runs, no re-slice
        assert b.check_against(MachineProfile(laser=Laser(laser_on_delay=120, jump_delay=300, corner_delay=50))) == []


@pytest.mark.parametrize(
    "printer, words",
    [
        (MachineProfile(laser=Laser(field=60.0)), ["laser field", "60"]),
        (MachineProfile(laser=Laser(flip_x=True)), ["flip_x"]),
        (MachineProfile(laser=Laser(swap_xy=True)), ["swap_xy"]),
        (MachineProfile(laser=Laser(max_power=2.0)), ["2 W"]),
        (MachineProfile(laser=Laser(max_speed=1000.0)), ["limit is 1000"]),
        (MachineProfile(laser=Laser(handshake=False)), ["handshake"]),
        (MachineProfile(process=Process(build_level=0.5)), ["build bed travel"]),
        (MachineProfile(feed=Bed(travel=1.5)), ["feed bed travel"]),
        (MachineProfile(build=Bed(lead=8.0)), ["whole number of motor steps"]),
        (MachineProfile(feed=Bed(lead=5.0)), ["feeds 0.12 mm"]),
    ],
)
def test_a_smaller_or_different_printer_is_caught(tmp_path, printer, words):
    path, _, _ = written(tmp_path, laser_on=True, reach=40.0)
    with Bundle.open(path) as b:
        problems = b.check_against(printer)
        assert len(problems) >= 1
        text = " ".join(problems)
        for w in words:
            assert w in text, text


def test_heat_is_checked_against_the_new_printer(tmp_path):
    heated = MachineProfile(process=Process(piston_temp=150.0, wall_temp=140.0))
    path, _, _ = written(tmp_path, machine=heated)
    cool_heaters = [
        Heater("build_piston", "HE0", "T0", "piston", "build", max_temp=150.0),
        Heater("feed_piston", "HE1", "T1", "piston", "feed", max_temp=150.0),
        Heater("build_walls", "HE3", None, "walls", "build"),
        Heater("feed_walls", "BED", "T3", "walls", "feed"),
        Heater("lamps", "HE2", None, "lamps"),
    ]
    with Bundle.open(path) as b:
        assert b.process["temps"] == {"piston": 150.0, "walls": 140.0, "lamps": 0.0}
        assert b.check_against(heated) == []
        text = " ".join(b.check_against(MachineProfile(heaters=cool_heaters)))
        assert "build_piston" in text and "150 C limit" in text and "no sensor" in text


def test_check_against_a_broken_profile_says_so(tmp_path):
    path, _, _ = written(tmp_path)
    broken = builtin_profile()
    broken.laser.field = -1
    with Bundle.open(path) as b:
        assert b.check_against(broken)[0].startswith("The printer's profile is not valid")


def test_powers_are_compared_only_when_the_laser_is_on(tmp_path):
    path, _, _ = written(tmp_path, laser_on=False)
    with Bundle.open(path) as b:
        assert b.check_against(MachineProfile(laser=Laser(max_power=0.5))) == []


def test_a_layer_rewritten_cleanly_after_opening_fails_its_sha256(tmp_path):
    """The worst case: someone rewrites layer 2 in place with new, self-consistent bytes (its own CRC and
    the zip's CRC-32 fixed). Only the manifest's SHA-256, checked again at read time, can catch that."""
    path, _, _ = written(tmp_path, scanned=3)
    repack(path, members(path), method=zipfile.ZIP_STORED)  # stored, so bytes can be edited in place
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo("layers/00002.vec")
        old = zf.read(info)
    body = vec_body(old)
    struct.pack_into("<i", body, 18 + 16, struct.unpack_from("<i", body, 18 + 16)[0] + 1)  # move one point 1 um
    new = with_crc(body)
    with Bundle.open(path) as b:
        raw = bytearray(pathlib.Path(path).read_bytes())
        start, end = data_span(raw, info)
        raw[start:end] = new
        crc = zlib.crc32(new)
        struct.pack_into("<I", raw, info.header_offset + 14, crc)
        struct.pack_into("<I", raw, central_entry(path, "layers/00002.vec") + 16, crc)
        with open(path, "r+b") as f:  # in place, so the open handle sees it
            f.write(raw)
        with pytest.raises(BundleError, match="layers/00002.vec has changed since the job was opened"):
            b.read_layer(2)
        assert b.read_layer(3).number == 3
