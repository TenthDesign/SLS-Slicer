"""Conservative 2D thermal & energy-deposition estimate for a sliced SLS layer.

This model is a **qualitative, pre-hardware diagnostic** built purely from
XeroForm's Layer geometry (never PySLM). It does NOT claim hardware validation,
melt-pool fidelity, phase-change accuracy, or safety certification.

Physics model (first-order linearised conduction / Gaussian line-source):
    For each laser-on vector (contour polyline segment or hatch line) with
    power P [W] and scan speed v [mm/s], linear energy density is P / v [J/mm].
    Deposited energy is rastered onto an XY grid covering the layer (or build
    plate) with a conservative Gaussian beam footprint sigma = beam_sigma_mm,
    giving areal fluence F(x, y) [J/mm^2].

    A simple 2D isotropic thermal-diffusion kernel with effective diffusivity
    alpha [mm^2/s] and layer cool time dt [s] approximates how heat spreads
    in-plane across the layer duration to produce a relative temperature rise:
        dT(x, y) ≈ eta * F_diffused(x, y) / (rho * c_p * layer_thickness)
    where eta is effective optical absorptivity (default 0.65 for dark PA12 at
    450 nm — placeholder estimate), rho is powder bulk density, and c_p is
    specific heat capacity. Latent heat of fusion, melt-pool Marangoni flow,
    powder-to-solid conductivity jump, radiation, convection, and inter-layer
    reheat/preheat gradients are NOT modelled.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np
from scipy.ndimage import gaussian_filter

from .layers import Layer
from .laser import layer_scan_time, path_lengths


@dataclass(frozen=True)
class ThermalParams:
    """Placeholder material & optics parameters for a qualitative PA12 estimate.

    All values are rounded engineering estimates for dark PA12 powder and a
    450 nm diode laser. Tune or replace once measured on hardware.
    """

    absorptivity: float = 0.65  # dimensionless, 0 < eta <= 1 (placeholder)
    bulk_density: float = 0.45e-3  # g/mm^3  (450 kg/m^3 loose PA12 powder)
    specific_heat: float = 1.65  # J/(g·K) (approximate PA12 near bed temp)
    diffusivity: float = 0.12  # mm^2/s  (loose PA12 ~ 0.1 W/mK / (rho * c_p))
    beam_sigma_mm: float = 0.12  # mm, Gaussian 1-sigma (~0.28 mm FWHM / ~0.3 mm spot)
    bed_temp_c: float = 170.0  # °C nominal bed surface setpoint (placeholder)
    melt_temp_c: float = 178.0  # °C nominal PA12 onset (illustrative marker)
    degrade_temp_c: float = 280.0  # °C illustrative overheat marker
    grid_max_cells: int = 160  # max cells along the longer XY axis
    margin_mm: float = 1.5  # border added around layer content when no plate is given

    def __post_init__(self) -> None:
        if not 0 < self.absorptivity <= 1:
            raise ValueError(f"absorptivity must be in (0, 1], got {self.absorptivity!r}")
        if not self.bulk_density > 0:
            raise ValueError(f"bulk_density must be > 0, got {self.bulk_density!r}")
        if not self.specific_heat > 0:
            raise ValueError(f"specific_heat must be > 0, got {self.specific_heat!r}")
        if not self.diffusivity >= 0:
            raise ValueError(f"diffusivity must be >= 0, got {self.diffusivity!r}")
        if not self.beam_sigma_mm > 0:
            raise ValueError(f"beam_sigma_mm must be > 0, got {self.beam_sigma_mm!r}")
        if not self.grid_max_cells >= 8:
            raise ValueError(f"grid_max_cells must be >= 8, got {self.grid_max_cells!r}")
        if not self.margin_mm >= 0:
            raise ValueError(f"margin_mm must be >= 0, got {self.margin_mm!r}")


@dataclass
class LayerThermalMap:
    """2D energy-deposition and diffused peak-rise estimate for one layer."""

    z: float
    bounds: tuple[float, float, float, float]  # (x0, y0, x1, y1) mm
    cell_mm: float
    fluence_j_mm2: np.ndarray  # (ny, nx) raw absorbed+deposited fluence [J/mm^2]
    temp_rise_c: np.ndarray  # (ny, nx) diffused temperature rise [°C] above bed_temp_c
    bed_temp_c: float
    peak_fluence_j_mm2: float
    mean_active_fluence_j_mm2: float
    peak_temp_c: float
    scan_time_s: float
    total_energy_j: float
    contour_energy_j: float
    hatch_energy_j: float
    jump_mm: float
    hot_fraction: float  # fraction of active cells >= degrade_temp_c
    fused_fraction: float  # fraction of active cells >= melt_temp_c
    warnings: list[str]
    model_note: str = "Estimate only (no latent heat, flow, or hardware validation)."

    @property
    def shape(self) -> tuple[int, int]:
        return self.temp_rise_c.shape

    def to_dict(self) -> dict:
        """Compact JSON-safe summary (without the dense grid)."""
        return {
            "z": round(float(self.z), 6),
            "cell_mm": round(float(self.cell_mm), 4),
            "peak_fluence_j_mm2": round(float(self.peak_fluence_j_mm2), 5),
            "mean_active_fluence_j_mm2": round(float(self.mean_active_fluence_j_mm2), 5),
            "peak_temp_c": round(float(self.peak_temp_c), 2),
            "scan_time_s": round(float(self.scan_time_s), 4),
            "total_energy_j": round(float(self.total_energy_j), 4),
            "contour_energy_j": round(float(self.contour_energy_j), 4),
            "hatch_energy_j": round(float(self.hatch_energy_j), 4),
            "jump_mm": round(float(self.jump_mm), 3),
            "fused_fraction": round(float(self.fused_fraction), 4),
            "hot_fraction": round(float(self.hot_fraction), 4),
            "warnings": list(self.warnings),
            "model_note": self.model_note,
        }


@dataclass
class BuildThermalSummary:
    """Layer-by-layer summary across a complete slice (no dense grids stored)."""

    layer_count: int
    total_energy_j: float
    total_scan_time_s: float
    peak_fluence_j_mm2: float
    peak_temp_c: float
    hottest_layer_index: int
    hottest_layer_z: float
    mean_fused_fraction: float
    max_hot_fraction: float
    per_layer_peak_temp_c: list[float]
    per_layer_energy_j: list[float]
    per_layer_peak_fluence_j_mm2: list[float]
    warnings: list[str]
    model_note: str = "Estimate only (2D per-layer conduction; not validated on hardware)."


def _iter_vectors(layer: Layer):
    """Yield (kind, x0, y0, x1, y1, power_w, speed_mm_s) for every laser-on segment."""
    for c in layer.contours:
        if c.params is None:
            continue
        pts = np.asarray(c.points, dtype=float).reshape(-1, 2)
        if len(pts) < 2:
            continue
        for a, b in zip(pts[:-1], pts[1:]):
            yield "contour", float(a[0]), float(a[1]), float(b[0]), float(b[1]), c.params.power, c.params.speed
    for h in layer.hatches:
        if h.params is None:
            continue
        segs = np.asarray(h.segments, dtype=float).reshape(-1, 2, 2)
        for seg in segs:
            yield (
                "hatch",
                float(seg[0, 0]),
                float(seg[0, 1]),
                float(seg[1, 0]),
                float(seg[1, 1]),
                h.params.power,
                h.params.speed,
            )


def _layer_bounds(layer: Layer, plate: tuple[float, float] | None, margin: float) -> tuple[float, float, float, float]:
    if plate is not None:
        w, h = float(plate[0]), float(plate[1])
        return (-w / 2.0, -h / 2.0, w / 2.0, h / 2.0)
    pts = []
    for c in layer.contours:
        arr = np.asarray(c.points, dtype=float).reshape(-1, 2)
        if len(arr):
            pts.append(arr)
    for h in layer.hatches:
        arr = np.asarray(h.segments, dtype=float).reshape(-1, 2)
        if len(arr):
            pts.append(arr)
    if not pts:
        return (-1.0, -1.0, 1.0, 1.0)
    all_pts = np.concatenate(pts, axis=0)
    x0, y0 = all_pts.min(axis=0)
    x1, y1 = all_pts.max(axis=0)
    return (float(x0 - margin), float(y0 - margin), float(x1 + margin), float(y1 + margin))


def simulate_layer(
    layer: Layer,
    layer_thickness: float,
    jump_speed: float,
    params: ThermalParams | None = None,
    plate: tuple[float, float] | None = None,
    grid_max_cells: int | None = None,
) -> LayerThermalMap:
    """Compute a qualitative 2D fluence and diffused temperature-rise map for `layer`.

    Raises ValueError for invalid `layer_thickness` or `jump_speed`.
    """
    if not layer_thickness > 0:
        raise ValueError(f"layer_thickness must be > 0, got {layer_thickness!r}")
    if not jump_speed > 0:
        raise ValueError(f"jump_speed must be > 0, got {jump_speed!r}")
    p = params or ThermalParams()
    max_cells = int(grid_max_cells if grid_max_cells is not None else p.grid_max_cells)
    if max_cells < 8:
        raise ValueError(f"grid_max_cells must be >= 8, got {max_cells!r}")

    x0, y0, x1, y1 = _layer_bounds(layer, plate, p.margin_mm)
    width = max(x1 - x0, 1e-3)
    height = max(y1 - y0, 1e-3)
    cell_mm = max(width, height) / max_cells
    nx = max(8, int(math.ceil(width / cell_mm)))
    ny = max(8, int(math.ceil(height / cell_mm)))
    cell_area = cell_mm * cell_mm

    energy_grid = np.zeros((ny, nx), dtype=np.float64)
    contour_e = 0.0
    hatch_e = 0.0

    for kind, ax, ay, bx, by, power, speed in _iter_vectors(layer):
        length = math.hypot(bx - ax, by - ay)
        if length <= 0 or power <= 0:
            continue
        seg_energy = power * (length / speed)
        if kind == "contour":
            contour_e += seg_energy
        else:
            hatch_e += seg_energy
        # Sample densely along each segment so no pixel is skipped.
        steps = max(1, int(math.ceil(length / (cell_mm * 0.5))))
        t = (np.arange(steps, dtype=np.float64) + 0.5) / steps
        xs = ax + (bx - ax) * t
        ys = ay + (by - ay) * t
        ix = np.clip(((xs - x0) / cell_mm).astype(np.int64), 0, nx - 1)
        iy = np.clip(((ys - y0) / cell_mm).astype(np.int64), 0, ny - 1)
        np.add.at(energy_grid, (iy, ix), seg_energy / steps)

    raw_fluence = energy_grid / cell_area
    # Smear by the laser spot Gaussian first to approximate deposited areal fluence.
    spot_sigma_px = p.beam_sigma_mm / cell_mm
    fluence = (
        gaussian_filter(raw_fluence, sigma=spot_sigma_px, mode="constant", cval=0.0)
        if raw_fluence.any()
        else raw_fluence
    )

    try:
        scan_time = layer_scan_time(layer, jump_speed)
    except ValueError:
        scan_time = 0.0
    jump_mm = path_lengths(layer).jump
    total_energy = contour_e + hatch_e

    # Effective in-plane diffusion over a representative fraction of the layer scan time.
    # Capped so tall/slow layers don't artificially blur away local hotspots.
    eff_time_s = min(scan_time * 0.25, 2.0)
    sigma_diff_mm = math.sqrt(max(p.beam_sigma_mm**2 + 2.0 * p.diffusivity * eff_time_s, 1e-9))
    diff_sigma_px = sigma_diff_mm / cell_mm
    diffused_fluence = (
        gaussian_filter(raw_fluence, sigma=diff_sigma_px, mode="constant", cval=0.0)
        if raw_fluence.any()
        else raw_fluence
    )

    vol_heat_cap = p.bulk_density * p.specific_heat * layer_thickness  # J / (mm^2 · K)
    temp_rise = (p.absorptivity * diffused_fluence) / vol_heat_cap
    temp_abs = p.bed_temp_c + temp_rise

    peak_fluence = float(fluence.max()) if fluence.size else 0.0
    active_mask = fluence > max(peak_fluence * 0.1, 1e-6)
    mean_active_fluence = float(fluence[active_mask].mean()) if active_mask.any() else 0.0
    peak_temp = float(temp_abs.max()) if temp_abs.size else p.bed_temp_c

    active_count = int(active_mask.sum())
    if active_count:
        fused_fraction = float((temp_abs[active_mask] >= p.melt_temp_c).mean())
        hot_fraction = float((temp_abs[active_mask] >= p.degrade_temp_c).mean())
    else:
        fused_fraction = 0.0
        hot_fraction = 0.0

    warnings: list[str] = []
    if total_energy > 0 and fused_fraction < 0.5:
        warnings.append(
            f"Estimated peak rise reaches melt marker on only {fused_fraction:.0%} of active area "
            "(check laser power/speed or powder settings)."
        )
    if hot_fraction > 0.05:
        warnings.append(
            f"Estimated temperature exceeds illustrative {p.degrade_temp_c:.0f} °C marker on {hot_fraction:.0%} "
            "of active area (potential overheating / curled edges)."
        )
    if total_energy > 0 and mean_active_fluence > 0 and peak_fluence > 3.5 * mean_active_fluence:
        warnings.append(
            "Strong energy concentration detected (peak > 3.5× mean active fluence; "
            "check overlapping contours or tight corners)."
        )

    return LayerThermalMap(
        z=float(layer.z),
        bounds=(x0, y0, x1, y1),
        cell_mm=float(cell_mm),
        fluence_j_mm2=fluence,
        temp_rise_c=temp_rise,
        bed_temp_c=float(p.bed_temp_c),
        peak_fluence_j_mm2=peak_fluence,
        mean_active_fluence_j_mm2=mean_active_fluence,
        peak_temp_c=peak_temp,
        scan_time_s=float(scan_time),
        total_energy_j=float(total_energy),
        contour_energy_j=float(contour_e),
        hatch_energy_j=float(hatch_e),
        jump_mm=float(jump_mm),
        hot_fraction=hot_fraction,
        fused_fraction=fused_fraction,
        warnings=warnings,
    )


def summarize_build_thermal(
    layers: list[Layer],
    layer_thickness: float,
    jump_speed: float,
    params: ThermalParams | None = None,
    plate: tuple[float, float] | None = None,
    grid_max_cells: int = 80,
) -> BuildThermalSummary:
    """Summarize thermal estimates across all layers in a build."""
    p = params or ThermalParams()
    if not layers:
        return BuildThermalSummary(
            layer_count=0,
            total_energy_j=0.0,
            total_scan_time_s=0.0,
            peak_fluence_j_mm2=0.0,
            peak_temp_c=float(p.bed_temp_c),
            hottest_layer_index=0,
            hottest_layer_z=0.0,
            mean_fused_fraction=0.0,
            max_hot_fraction=0.0,
            per_layer_peak_temp_c=[],
            per_layer_energy_j=[],
            per_layer_peak_fluence_j_mm2=[],
            warnings=[],
        )

    maps = [
        simulate_layer(layer, layer_thickness, jump_speed, params=p, plate=plate, grid_max_cells=grid_max_cells)
        for layer in layers
    ]
    peak_temps = [m.peak_temp_c for m in maps]
    energies = [m.total_energy_j for m in maps]
    peak_fluences = [m.peak_fluence_j_mm2 for m in maps]
    hottest_i = int(np.argmax(peak_temps))
    active_maps = [m for m in maps if m.total_energy_j > 0]
    mean_fused = float(np.mean([m.fused_fraction for m in active_maps])) if active_maps else 0.0
    max_hot = max((m.hot_fraction for m in maps), default=0.0)

    warnings: list[str] = []
    if max_hot > 0.05:
        warnings.append(
            f"Peak layer ({hottest_i + 1}, z {maps[hottest_i].z:.3f} mm) exceeds illustrative "
            f"{p.degrade_temp_c:.0f} °C marker on {max_hot:.0%} of active area."
        )
    if active_maps and mean_fused < 0.5:
        warnings.append(
            f"Average estimated fused coverage is {mean_fused:.0%} across active layers (qualitative estimate only)."
        )

    return BuildThermalSummary(
        layer_count=len(maps),
        total_energy_j=float(sum(energies)),
        total_scan_time_s=float(sum(m.scan_time_s for m in maps)),
        peak_fluence_j_mm2=float(max(peak_fluences)),
        peak_temp_c=float(peak_temps[hottest_i]),
        hottest_layer_index=hottest_i,
        hottest_layer_z=float(maps[hottest_i].z),
        mean_fused_fraction=mean_fused,
        max_hot_fraction=float(max_hot),
        per_layer_peak_temp_c=peak_temps,
        per_layer_energy_j=energies,
        per_layer_peak_fluence_j_mm2=peak_fluences,
        warnings=warnings,
    )
