"""Print jobs: the neutral job, printer profiles, and the Klipper and laser files."""

import json
import re
import zlib

import numpy as np
import pytest

from xeroform.__main__ import main
from xeroform.config import SliceConfig
from xeroform.job import BUILTIN_PROFILES, JobError, MachineProfile, builtin_profile, make_job, printer_cfg, write_job
from xeroform.job.boards import BOARDS
from xeroform.layers import Contour, Hatch, Layer, ScanParams


def layers(count=3, size=10.0, t=0.1, empty=()):
    s = size / 2
    square = np.array([[-s, -s], [s, -s], [s, s], [-s, s], [-s, -s]])
    fill = np.array([[[-s, 0], [s, 0]], [[s, 1], [-s, 1]]])
    return [
        Layer(i * t)
        if i in empty
        else Layer(i * t, [Contour(square, ScanParams(4, 400))], [Hatch(fill, ScanParams(5, 500))])
        for i in range(1, count + 1)
    ]


def job_for(machine=None, laser_on=False, **kw):
    machine = machine or builtin_profile()
    return make_job(layers(**kw), SliceConfig(), machine, "part", laser_on), machine


def test_every_bed_move_is_a_whole_number_of_full_steps():
    job, m = job_for(count=20)
    assert (job.layer, job.feed_layer) == pytest.approx((0.1, 0.12))
    for bed, totals in ((m.build, [r.build_down for r in job.recoats]), (m.feed, [r.feed_up for r in job.recoats])):
        steps = np.diff([0, *totals]) / bed.full_step
        assert np.allclose(steps, np.round(steps), atol=1e-6) and (steps > 0).all()


@pytest.mark.parametrize("t, lead, hint", [(0.105, 2, "0.1 or 0.11"), (0.1, 8, "0.08 or 0.12"), (0.004, 2, "0.01")])
def test_layers_between_full_steps_are_refused(t, lead, hint):
    m = builtin_profile()
    m.build.lead = lead
    with pytest.raises(JobError, match=hint):
        make_job(layers(t=t), SliceConfig(layer_thickness=t), m)


def test_base_cover_and_empty_layers_still_get_powder_but_no_laser():
    job, m = job_for(count=5, empty=(3,))
    assert len(job.recoats) == m.process.base_layers + 5 + m.process.cover_layers
    assert [s.number for s in job.scans] == [1, 2, 3, 4]  # the laser controller counts without gaps
    assert [r.number for r in job.recoats if r.scan] == [11, 12, 14, 15]


def test_builds_the_printer_cannot_make_are_refused():
    with pytest.raises(JobError, match="feed bin"):
        job_for(count=1000)
    with pytest.raises(JobError, match="outside"):
        job_for(size=96)
    m = builtin_profile()
    m.laser.max_power = 4.5
    with pytest.raises(JobError, match="5 W"):
        job_for(m)
    m = builtin_profile()
    m.process.build_level = 1.0
    with pytest.raises(JobError, match="bed travel"):
        job_for(m)


def test_gcode_has_no_pins_and_is_the_same_for_every_board(tmp_path):
    texts = []
    for key in BUILTIN_PROFILES:
        job, m = job_for(builtin_profile(key))
        write_job(job, m, str(tmp_path / key))
        texts.append((tmp_path / key / "motion.gcode").read_text())
        for line in texts[-1].splitlines():
            assert re.fullmatch(r";.*|SLS_[A-Z]+( [A-Z]+=[\w.-]+)*|G4 P\d+", line), line
    assert len(set(texts)) == 1
    assert not re.search(r"\bP[A-I]\d", texts[0])
    # one handover per scanned layer, right after its powder
    lines = texts[0].splitlines()
    assert [i for i, x in enumerate(lines) if x.startswith("SLS_LASER")] == [14, 16, 18]


@pytest.mark.parametrize("key", BUILTIN_PROFILES)
def test_printer_cfg(key):
    m = builtin_profile(key)
    text = printer_cfg(m)
    pins = [p.strip("^!") for p in re.findall(r"^\w*pin: (\S+)", text, re.M)]
    assert len(pins) == len(set(pins)) > 20
    assert text.count("[tmc2209 ") == text.count("interpolate: False") == 4
    settings = re.sub(r"#.*", "", text)
    assert "hold_current" not in settings and "stealthchop" not in settings
    assert settings.count("rotation_distance: 2\n") == 2
    assert BOARDS[m.board].source in text
    # lamps have no sensor yet: held off, and can't be asked to heat
    assert "[output_pin lamps]" in text and "[heater_generic lamps]" not in text
    m.process.lamp_temp = 100
    with pytest.raises(JobError, match="lamps"):
        m.validate()


def read_tls(text):
    """A second, independent reader of the format in docs/PRINTER_JOBS.md."""
    lines = iter(text.splitlines())
    head = dict(line.split(" ", 1) for line in [next(lines) for _ in range(6)])
    found = []
    for line in lines:
        if line == "DONE":
            break
        _, number, _z, n = line.split()
        body = [next(lines) for _ in range(int(n))]
        end = next(lines).split()
        crc = f"{zlib.crc32(''.join(x + chr(10) for x in body).encode()):08x}"
        assert end == ["END", number, crc]
        found.append((int(number), body))
    assert next(lines, None) is None
    return head, found


def test_tenth_laser_file_and_laser_off_by_default(tmp_path):
    for on in (False, True):
        job, m = job_for(laser_on=on)
        write_job(job, m, str(tmp_path / str(on)))
        head, found = read_tls((tmp_path / str(on) / "laser" / "job.tls").read_text())
        assert head["LAYERS"] == "3" and head["LASER"] == ("ON" if on else "OFF")
        assert head["JOB"] == json.loads((tmp_path / str(on) / "job.json").read_text())["id"]
        settings = [x for _, body in found for x in body if x.startswith("S ")]
        assert settings == (["S 400 400 2000", "S 500 500 2000"] if on else ["S 0 400 2000", "S 0 500 2000"]) * 3
        assert found[0][1][1:3] == ["J -5000 -5000", "M 5000 -5000"]
    assert job_for()[0].laser_on is False


def test_a_second_laser_controller_is_only_a_profile_change(tmp_path):
    m = builtin_profile()
    m.laser.writer = "gcode"
    for on in (False, True):
        job, _ = job_for(m, laser_on=on)
        folder = tmp_path / str(on)
        write_job(job, m, str(folder))
        files = sorted(p.name for p in (folder / "laser").iterdir())
        assert files == ["layer_00001.nc", "layer_00002.nc", "layer_00003.nc"]
        text = re.sub(r";.*", "", (folder / "laser" / files[0]).read_text())
        powers = {int(s) for s in re.findall(r"S(\d+)", text)}
        assert powers == ({0, 400, 500} if on else {0})
        assert all(line.endswith("S0") for line in text.splitlines() if line.startswith("G0 X") and "Y0" != line[-2:])
        assert text.rstrip().endswith("M5\nG0 X0 Y0")
    # the motors don't notice, apart from the job number
    a, b = job_for(m)[0], job_for()[0]
    assert a.id == b.id


def test_mirror_directions():
    m = builtin_profile()
    m.laser.flip_x, m.laser.swap_xy = True, True
    square = np.array([[1.0, 2.0], [3.0, 4.0]])
    job = make_job([Layer(0.1, [Contour(square)])], SliceConfig(), m)
    assert job.scans[0].runs[0].points.tolist() == [[-2, 1], [-4, 3]]


def test_a_job_never_overwrites_and_never_leaves_half(tmp_path, monkeypatch):
    job, m = job_for()
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "mine.txt").write_text("keep")
    with pytest.raises(JobError, match="already exists"):
        write_job(job, m, str(tmp_path / "old"))
    monkeypatch.setattr("xeroform.job.klipper.printer_cfg", lambda m: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        write_job(job, m, str(tmp_path / "new"))
    assert [p.name for p in tmp_path.iterdir()] == ["old"]


def test_profile_round_trip_and_bad_profiles(tmp_path):
    path = tmp_path / "p.json"
    m = builtin_profile("tenth-manta")
    m.recoater.motors, m.laser.handshake = 1, False
    m.save(str(path))
    again = MachineProfile.load(str(path))
    assert again == m
    text = printer_cfg(again)
    assert "stepper_y1" not in text and "laser_start" not in text and "laser_done" not in text
    good = m.to_dict()
    for change, message in (
        ({"board": "nope"}, "Unknown board"),
        ({"bord": "x"}, "Unknown setting"),
        ({"build": {"lead": "2"}}, "must be a number"),
        ({"build": {"lead": 0}}, "above 0"),
        ({"laser": {"handshake": 1}}, "wrong kind"),
        ({"process": {"wall_temp": 174}}, "too close"),
        ({"heaters": [{"name": "a", "output": "HE0", "sensor": "T0", "group": "piston"}] * 2}, "used twice"),
        ({"format": "x"}, "not a printer profile"),
        ({"version": 2}, "different version"),
    ):
        with pytest.raises(JobError, match=message):
            MachineProfile.from_dict({**good, **change})
    path.write_text("{")
    with pytest.raises(JobError, match="valid JSON"):
        MachineProfile.load(str(path))


def test_names_cannot_add_gcode_lines(tmp_path):
    m = builtin_profile()
    with pytest.raises(JobError, match="control characters"):
        MachineProfile.from_dict({**m.to_dict(), "name": "x\n[output_pin evil]\npin: PA1"})
    job = make_job(layers(), SliceConfig(), m, "a\nSET_PIN PIN=laser_start VALUE=1")
    write_job(job, m, str(tmp_path / "j"))
    assert "\nSET_PIN" not in (tmp_path / "j" / "motion.gcode").read_text()


def test_heater_fields_reject_injection_and_unknown_values():
    base = builtin_profile().to_dict()
    good_heater = base["heaters"][0]
    for patch, message in (
        ({"group": "piston|int}\nSET_PIN PIN=laser_start VALUE=1\n{params.PISTON"}, "unknown group"),
        ({"group": "evil"}, "unknown group"),
        ({"bin": "other"}, "unknown bin"),
        ({"sensor_type": "Generic 3950\r\n[output_pin evil]"}, "unsupported sensor type"),
        ({"sensor_type": "Generic 3950\x00"}, "unsupported sensor type"),
        ({"sensor_type": "Unknown Thermistor"}, "unsupported sensor type"),
        ({"sensor_type": "Generic\t3950"}, "unsupported sensor type"),
    ):
        data = {**base, "heaters": [{**good_heater, **patch}, *base["heaters"][1:]]}
        with pytest.raises(JobError, match=message):
            MachineProfile.from_dict(data)


def test_command_line(tmp_path, capsys):
    import trimesh

    model = tmp_path / "cube.stl"
    trimesh.creation.box(extents=[10, 10, 1]).export(str(model))
    base = [str(model), "--build-volume", "95", "95", "115"]
    assert main([*base, "--job", str(tmp_path / "a")]) == 0
    assert "laser off" in capsys.readouterr().out
    assert main([*base, "--job", str(tmp_path / "b"), "--printer", "tenth-manta", "--laser-on"]) == 0
    assert "Manta" in (tmp_path / "b" / "printer.cfg").read_text()
    assert main([*base, "--job", str(tmp_path / "c"), "--layer", "0.125"]) == 1
    assert "motor steps" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(base)
