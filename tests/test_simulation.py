"""Tests for the qualitative 2D thermal & energy-deposition estimate."""

import numpy as np
import pytest
import trimesh

from xeroform import SliceConfig, ThermalParams, simulate_layer, slice_file, summarize_build_thermal
from xeroform.layers import Contour, Hatch, Layer, ScanParams


def _square_layer(power=5.0, speed=500.0):
    square = np.array([[-5, -5], [5, -5], [5, 5], [-5, 5], [-5, -5]], float)
    ys = np.linspace(-4.8, 4.8, 25)
    segs = np.array([[[-4.8, y], [4.8, y]] for y in ys], float)
    return Layer(
        z=0.1,
        contours=[Contour(square, ScanParams(power=power, speed=speed))],
        hatches=[Hatch(segs, ScanParams(power=power, speed=speed))],
    )


def test_empty_layer_stays_at_bed_temp():
    tmap = simulate_layer(Layer(z=0.1), layer_thickness=0.1, jump_speed=2000.0)
    assert tmap.total_energy_j == 0.0
    assert tmap.peak_fluence_j_mm2 == 0.0
    assert tmap.peak_temp_c == pytest.approx(tmap.bed_temp_c)
    assert tmap.fused_fraction == 0.0
    assert tmap.hot_fraction == 0.0
    assert tmap.warnings == []


def test_energy_conservation_and_scaling_with_power():
    layer_lo = _square_layer(power=2.0, speed=500.0)
    layer_hi = _square_layer(power=6.0, speed=500.0)
    params = ThermalParams(absorptivity=0.65, bed_temp_c=170.0)

    lo = simulate_layer(layer_lo, 0.1, 2000.0, params=params, grid_max_cells=80)
    hi = simulate_layer(layer_hi, 0.1, 2000.0, params=params, grid_max_cells=80)

    # Exact segment energy: contour (40 mm) + 25 hatches (25 * 9.6 = 240 mm) = 280 mm
    expected_lo = 2.0 * (280.0 / 500.0)
    assert lo.total_energy_j == pytest.approx(expected_lo)
    assert hi.total_energy_j == pytest.approx(expected_lo * 3.0)
    assert hi.peak_fluence_j_mm2 == pytest.approx(lo.peak_fluence_j_mm2 * 3.0)
    assert (hi.peak_temp_c - hi.bed_temp_c) == pytest.approx((lo.peak_temp_c - lo.bed_temp_c) * 3.0)
    assert lo.contour_energy_j == pytest.approx(2.0 * (40.0 / 500.0))
    assert lo.hatch_energy_j == pytest.approx(2.0 * (240.0 / 500.0))
    assert "hardware validation" in lo.model_note


def test_warnings_trigger_for_under_and_over_heating():
    cold = simulate_layer(_square_layer(power=0.05, speed=2000.0), 0.1, 2000.0, grid_max_cells=64)
    assert any("melt marker" in w for w in cold.warnings)

    hot = simulate_layer(_square_layer(power=40.0, speed=100.0), 0.1, 2000.0, grid_max_cells=64)
    assert any("280 °C" in w for w in hot.warnings)


def test_validation_rejects_bad_parameters():
    layer = _square_layer()
    with pytest.raises(ValueError):
        simulate_layer(layer, layer_thickness=0, jump_speed=2000.0)
    with pytest.raises(ValueError):
        simulate_layer(layer, layer_thickness=0.1, jump_speed=0)
    with pytest.raises(ValueError):
        ThermalParams(absorptivity=1.5)
    with pytest.raises(ValueError):
        ThermalParams(beam_sigma_mm=0)


def test_summarize_build_thermal_empty_and_real(tmp_path):
    empty = summarize_build_thermal([], 0.1, 2000.0)
    assert empty.layer_count == 0 and empty.total_energy_j == 0.0

    stl = tmp_path / "cube.stl"
    trimesh.creation.box(extents=[10, 10, 6]).export(str(stl))
    cfg = SliceConfig(layer_thickness=2.0, hatch_distance=1.0, hatch_power=5.0, hatch_speed=500.0)
    layers = slice_file(str(stl), str(tmp_path / "cube.cli"), cfg)
    summary = summarize_build_thermal(layers, cfg.layer_thickness, cfg.jump_speed, plate=(50.0, 50.0))
    assert summary.layer_count == len(layers) == 3
    assert summary.total_energy_j > 0
    assert len(summary.per_layer_peak_temp_c) == 3
    assert summary.hottest_layer_z == pytest.approx(layers[summary.hottest_layer_index].z)
