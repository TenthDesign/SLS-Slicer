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
from xeroform.job.klipper import motion_gcode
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
    b = m.process.base_layers
    assert [r.number for r in job.recoats if r.scan] == [b + 1, b + 2, b + 4, b + 5]


def test_one_feed_bin_holds_the_mattress_blanket_and_89_mm_of_parts():
    m = builtin_profile()
    assert (m.process.base_layers, m.process.cover_layers) == (30, 20)
    job, _ = job_for(m, count=891)  # 0.1 mm layers: the bin gives 941 layers of 0.12 mm feed
    assert len(job.recoats) == 941
    with pytest.raises(JobError, match="feed bin"):
        job_for(m, count=892)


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
    # one handover per scanned layer, right after its powder and a 3 s wait for it to warm
    lines = texts[0].splitlines()
    handovers = [i for i, x in enumerate(lines) if x.startswith("SLS_LASER")]
    assert len(handovers) == 3
    for i in handovers:
        assert lines[i - 1] == "G4 P3000" and lines[i - 2].startswith("SLS_LAYER")
    # no heat in the built-in profiles yet, so no cooldown
    assert "SLS_COOL" not in texts[0] and lines[-1] == "SLS_FINISH"


def heated(**process):
    m = builtin_profile()
    m.process.piston_temp, m.process.wall_temp = 150, 140
    for k, v in process.items():
        setattr(m.process, k, v)
    m.validate()
    job, _ = job_for(m)
    return motion_gcode(job, m).splitlines()


def cooldown_steps(lines):
    """[(targets, seconds waited after them)] for each SLS_COOL line."""
    steps = []
    for line in lines:
        if line.startswith("SLS_COOL"):
            steps.append([dict(kv.split("=") for kv in line.split()[1:]), 0.0])
        elif steps and line.startswith("G4 P"):
            steps[-1][1] += int(line[4:]) / 1000
    return [({k: float(v) for k, v in t.items()}, s) for t, s in steps]


def test_cooldown_steps_the_heat_down_half_a_degree_a_minute():
    lines = heated()
    first = lines.index(next(x for x in lines if x.startswith("SLS_COOL")))
    assert first > max(i for i, x in enumerate(lines) if x.startswith("SLS_LASER"))  # after the last layer
    assert lines[-1] == "SLS_FINISH"
    steps = cooldown_steps(lines)
    assert len(steps) == 100
    assert steps[0][0] == {"PISTON": 149, "WALLS": 139, "LAMPS": 0}
    assert steps[-1][0] == {"PISTON": 50, "WALLS": 50, "LAMPS": 0}
    assert {s for _, s in steps} == {120}  # 1 C every 2 minutes
    assert sum(s for _, s in steps) == 200 * 60  # 150 to 50 C at 0.5 C a minute
    for (a, _), (b, _) in zip(steps, steps[1:]):
        assert all(0 <= a[g] - b[g] <= 1 for g in a)
    # every wait is short, so the job can still be paused or cancelled
    assert all(int(x[4:]) <= 10000 for x in lines if x.startswith("G4 P"))


def test_cooldown_and_spread_wait_settings():
    steps = cooldown_steps(heated(piston_temp=150.5, cool_rate=2))
    assert len(steps) == 101 and steps[0][0]["PISTON"] == 149.5
    assert steps[-1][1] == 15  # the last half degree
    assert sum(s for _, s in steps) == 100.5 * 30
    assert cooldown_steps(heated(cool_rate=0)) == []  # heaters straight off, as before
    assert cooldown_steps(heated(open_temp=145))[-1][0] == {"PISTON": 145, "WALLS": 140, "LAMPS": 0}
    lines = heated(spread_wait=0)
    assert all(not lines[i - 1].startswith("G4") for i, x in enumerate(lines) if x.startswith("SLS_LASER"))
    lines = heated(spread_wait=12.5)
    i = lines.index(next(x for x in lines if x.startswith("SLS_LASER")))
    assert lines[i - 2 : i] == ["G4 P10000", "G4 P2500"]
    m = builtin_profile()
    for name, value in (("cool_rate", 0.05), ("cool_rate", -1), ("spread_wait", -1), ("open_temp", -1)):
        m = builtin_profile()
        setattr(m.process, name, value)
        with pytest.raises(JobError, match=name):
            m.validate()


def test_cool_and_finish_macros():
    m = builtin_profile()
    m.process.open_temp = 45
    text = printer_cfg(m)
    cool = text.split("[gcode_macro SLS_COOL]")[1].split("\n[")[0]
    assert "SET_PIN PIN=laser_start VALUE=0" in cool  # the laser is done for good
    assert "TEMPERATURE_WAIT" not in cool  # sets targets and moves on: the waits are in motion.gcode
    for h in m.heaters:
        assert (f"HEATER={h.name} " in cool) == (h.sensor is not None)
    assert "below 45 C" in text.split("[gcode_macro SLS_FINISH]")[1].split("\n[")[0]
    m.laser.handshake = False
    assert "laser_start" not in printer_cfg(m)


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


def section(text, name):
    return text.split(f"[{name}]\n")[1].split("\n[")[0]


def test_klipper_stops_the_laser_and_refuses_stale_states():
    m = builtin_profile()
    text = printer_cfg(m)
    start = section(text, "gcode_macro SLS_START")
    assert start.index("SET_PIN PIN=laser_start VALUE=0") < start.index("CLEAR_PAUSE") < start.index("G28")
    assert "printer.pause_resume.is_paused or not printer.virtual_sdcard.is_active" in section(
        text, "gcode_macro SLS_LASER"
    )
    # SLS_LASER pauses the job for every scan, so "is_active" is False then: unload must check the print state
    unload = section(text, "gcode_macro _SLS_UNLOAD")
    assert 'printer.print_stats.state in ["printing", "paused"]' in unload and "is_active" not in unload
    for bin_ in ("build", "feed"):
        release = section(text, f"gcode_button {bin_}_bin_up").split("release_gcode:\n")[1]
        assert release.lstrip().startswith("_SLS_STOP")  # the laser goes off before anything slower
    done = section(text, "gcode_button laser_done")
    assert "pin: ~" in done and "debounce_delay:" in done
    assert "recover_velocity: 3 " in section(text, "pause_resume")


def test_controller_fan_never_falls_back_to_an_extruder():
    m = builtin_profile()
    for h in m.heaters:
        h.sensor = None
    fan = section(printer_cfg(m), "controller_fan electronics")
    assert "heater: \n" in fan or fan.rstrip().endswith("heater:")


def test_profiles_cannot_remove_limits_or_sneak_in_odd_values():
    good = builtin_profile().to_dict()
    heater = dict(good["heaters"][0])
    for change, message in (
        ({"heaters": [{**heater, "max_temp": float("inf")}]}, "max_temp"),
        ({"heaters": [{**heater, "max_temp": 1000}]}, "max_temp"),
        ({"heaters": [{**heater, "name": "laser_start"}]}, "already used"),
        ({"heaters": [{**heater, "name": "pïston"}]}, "small letters"),
        ({"recoater": {"invert": ["false", "false"]}}, "invert"),
        ({"laser": {"jump_delay": -500}}, "jump_delay"),
        ({"laser": {"corner_delay": 10**12}}, "corner_delay"),
    ):
        with pytest.raises(JobError, match=message):
            MachineProfile.from_dict({**good, **change})
    m = MachineProfile.from_dict({**good, "process": {"base_layers": 30.0}, "build": {"microsteps": 16.0}})
    assert type(m.process.base_layers) is int and "microsteps: 16\n" in printer_cfg(m)
    m = builtin_profile()
    m.process.soak_minutes = float("inf")
    with pytest.raises(JobError, match="soak_minutes"):
        m.validate()


def test_the_laser_needs_the_handshake():
    m = builtin_profile()
    m.laser.handshake = False
    assert make_job(layers(), SliceConfig(), m).laser_on is False
    with pytest.raises(JobError, match="handshake"):
        make_job(layers(), SliceConfig(), m, laser_on=True)


def test_scan_time_counts_the_controller_waits():
    m = builtin_profile()
    plain = make_job(layers(count=1), SliceConfig(), m).scans[0]
    m.laser.jump_delay, m.laser.laser_on_delay, m.laser.laser_off_delay, m.laser.corner_delay = 500, 200, 200, 100
    slow = make_job(layers(count=1), SliceConfig(), m).scans[0]
    corners = sum(max(0, len(r.points) - 2) for r in slow.runs)
    assert slow.seconds - plain.seconds == pytest.approx(len(slow.runs) * 900e-6 + corners * 100e-6)


def test_short_soaks_are_not_rounded_away():
    m = builtin_profile()
    m.process.piston_temp, m.process.soak_minutes = 150, 0.05
    job, _ = job_for(m)
    lines = motion_gcode(job, m).splitlines()
    i = next(i for i, x in enumerate(lines) if x.startswith("SLS_PREHEAT"))
    assert lines[i + 1] == "G4 P3000" and lines[i + 2].startswith("SLS_LAYER")
