"""Shrinkage and laser spot corrections."""

import numpy as np
import pytest
import trimesh

from xeroform.__main__ import main
from xeroform.config import SliceConfig
from xeroform.part import MeshError
from xeroform.pipeline import slice_build, slice_job
from xeroform.project import config_from_dict, config_to_dict


@pytest.fixture
def cube(tmp_path):
    path = tmp_path / "cube.stl"
    trimesh.creation.box(extents=[10, 10, 10]).export(str(path))
    return str(path)


def _width(result, axis):
    pts = np.concatenate([c.points for c in result.layers[0].contours])
    return float(np.ptp(pts[:, axis]))


def _config(**kw):
    return SliceConfig(layer_thickness=1, hatch_distance=1, num_inner_contours=0, **kw)


def test_shrink_makes_the_print_bigger_in_each_direction(cube):
    result = slice_job(cube, None, _config(shrink_x=10, shrink_y=5, shrink_z=20))
    assert _width(result, 0) == pytest.approx(11, abs=0.01)
    assert _width(result, 1) == pytest.approx(10.5, abs=0.01)
    assert len(result.layers) == 12
    assert result.bounding_box[5] == pytest.approx(12)
    assert result.report.size == pytest.approx((10, 10, 10))  # still the designed size


def test_beam_offset_moves_outlines_inwards(cube):
    result = slice_job(cube, None, _config(beam_offset=0.2))
    assert _width(result, 0) == pytest.approx(9.6, abs=0.01)


def test_shrink_applies_to_packed_builds(cube):
    cfg = _config(build_volume=(95, 95, 115), shrink_x=10, shrink_z=10)
    result = slice_build([cube], None, cfg, copies=2, settings=[{"hatch_power": 6}])
    assert result.bounding_box[5] == pytest.approx(result.build.height * 1.1)


def test_offset_bigger_than_the_part_says_so(cube):
    with pytest.raises(MeshError, match="spot offset"):
        slice_job(cube, None, _config(beam_offset=6))


@pytest.mark.parametrize("bad", [{"beam_offset": -0.1}, {"shrink_x": 50}, {"shrink_z": float("nan")}])
def test_bad_values_are_refused(bad):
    with pytest.raises(ValueError):
        SliceConfig(**bad)


def test_saved_with_the_project():
    cfg = SliceConfig(beam_offset=0.15, shrink_x=3, shrink_y=3.1, shrink_z=2)
    assert config_from_dict(config_to_dict(cfg)) == cfg


def test_command_line(cube, tmp_path, capsys):
    out = str(tmp_path / "a.cli")
    assert main([cube, "-o", out, "--layer", "1", "--shrink", "0", "0", "20"]) == 0
    assert "Sliced 12 layers" in capsys.readouterr().out


def test_shrink_grows_each_part_about_its_own_middle(cube):
    """A part near the wall stays where it was put. Growing the whole build about the plate's middle pushed it out."""
    cfg = _config(build_volume=(95, 95, 115), shrink_x=10, shrink_y=10, shrink_z=10)
    result = slice_build([cube], None, cfg, spots=[(37.5, 0, 0, 0)])
    x0, y0, z0, x1, y1, z1 = result.bounding_box
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx((37.5, 0), abs=1e-6)
    assert x1 - x0 == pytest.approx(11) and z1 == pytest.approx(11)
    assert result.build.height == pytest.approx(10)  # as designed


def test_hand_placed_part_outside_the_plate_is_refused(cube):
    cfg = _config(build_volume=(95, 95, 115))
    with pytest.raises(MeshError, match="outside the chamber"):
        slice_build([cube], None, cfg, spots=[(70, 0, 0, 0)])
