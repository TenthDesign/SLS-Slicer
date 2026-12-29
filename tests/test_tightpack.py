"""Finding the solid bodies in a model, and packing them tightly."""

import manifold3d
import numpy as np
import pytest
import trimesh

from xeroform.bodies import find_bodies
from xeroform.nesting import NestingError, _turned, placement_at, turn_matrix
from xeroform.part import repair_mesh
from xeroform.tightpack import ANY_WAY_UP, UPRIGHT, pack_tight

BED = (95, 95, 115)
make = trimesh.creation


def at(mesh, *offset):
    return mesh.apply_translation(offset)


def cavity(mesh):
    mesh.invert()
    return mesh


def bodies(*meshes):
    mesh = trimesh.util.concatenate(meshes)
    repair_mesh(mesh)
    return find_bodies(mesh)


def box(*size):
    return make.box(extents=size)


def solid(mesh):
    return manifold3d.Manifold(
        manifold3d.Mesh(np.asarray(mesh.vertices, np.float32), np.asarray(mesh.faces, np.uint32))
    )


def assert_safe(meshes, placements, spacing):
    """Measure the real meshes, not the grid."""
    placed = [_turned(meshes[p.item], p.turn).apply_translation(p.position) for p in placements]
    room = np.array(BED) / (2, 2, 1)
    for m in placed:
        assert (np.abs(m.bounds[:, :2]) <= room[:2] - spacing + 1e-3).all()
        assert m.bounds[0, 2] >= -1e-6 and m.bounds[1, 2] <= room[2] + 1e-6
    for i, a in enumerate(placed):
        for b in placed[:i]:
            assert solid(a).min_gap(solid(b), spacing + 1) >= spacing - 1e-3


def height(placements):
    return max(p.position[2] + p.size[2] for p in placements)


# --- bodies ---------------------------------------------------------------------


def test_finds_every_separate_solid():
    found = bodies(box(10, 10, 10), at(box(5, 5, 5), 20, 0, 0), at(make.icosphere(radius=4), 0, 20, 0))
    assert [round(b.volume) for b in found][0] == 1000 and len(found) == 3


def test_finds_a_solid_inside_a_hollow_box():
    found = bodies(box(40, 40, 40), cavity(box(36, 36, 36)), box(10, 10, 10))
    assert [round(b.volume) for b in found] == [40**3 - 36**3, 1000]
    assert [b.enclosed for b in found] == [False, True]


def test_finds_solids_inside_a_solid_boundary():
    found = bodies(box(60, 60, 60), at(box(10, 10, 10), 15, 0, 0), at(box(8, 8, 8), -15, 0, 0))
    assert [round(b.volume) for b in found] == [216000, 1000, 512]
    assert [b.enclosed for b in found] == [False, True, True]


@pytest.mark.parametrize("offset", [(10, 0, 0), (5, 1, 1), (10, 3, 2)])
def test_touching_or_crossing_solids_stay_one_body(offset):
    assert len(bodies(box(10, 10, 10), at(box(10, 10, 10), *offset))) == 1


def test_a_part_inside_a_ring_is_free():
    assert len(bodies(make.annulus(r_min=15, r_max=20, height=10), box(8, 8, 8))) == 2


def test_one_solid_comes_back_unchanged():
    mesh = make.icosphere(radius=5)
    assert find_bodies(mesh)[0].mesh is mesh


# --- packing --------------------------------------------------------------------


def test_there_are_24_different_turns():
    seen = {tuple(turn_matrix(t).round().astype(int).reshape(-1)) for t in ANY_WAY_UP}
    assert len(seen) == 24
    assert all(np.linalg.det(turn_matrix(t)) == pytest.approx(1) for t in ANY_WAY_UP)


def test_uses_the_hole_in_a_ring():
    meshes = [make.annulus(r_min=22, r_max=40, height=20), box(20, 20, 20)]
    placed = pack_tight(meshes, BED, seconds=1)
    assert height(placed) == pytest.approx(20)
    assert_safe(meshes, placed, 3)


def test_tips_a_tall_part_over_only_if_allowed():
    assert height(pack_tight([box(10, 10, 80)], BED, seconds=1)) == pytest.approx(10)
    assert height(pack_tight([box(10, 10, 80)], BED, turns=UPRIGHT, seconds=1)) == pytest.approx(80)


def test_pinned_parts_stay_put():
    meshes = [box(30, 30, 30), box(20, 20, 20), box(15, 15, 15)]
    spot = (5.0, 7.0, 0.0, 90)
    placed = pack_tight(meshes, BED, pinned={0: placement_at(meshes[0], 0, spot)}, seconds=1)
    assert placed[0].spot == spot and height(placed) == pytest.approx(30)
    assert_safe(meshes, placed, 3)


def test_nothing_goes_into_a_closed_hollow():
    shell = trimesh.util.concatenate([box(60, 60, 60), cavity(box(50, 50, 50))])
    placed = pack_tight([shell, box(30, 30, 30)], BED, seconds=1)
    a, b = placed
    assert not all(a.position[k] < b.position[k] < a.position[k] + 60 for k in range(3))


def test_rings_never_link():
    ring = make.torus(major_radius=16, minor_radius=3)
    placed = pack_tight([ring] * 6, BED, spacing=2, seconds=3)
    assert_safe([ring] * 6, placed, 2)
    angle = np.linspace(0, 2 * np.pi, 400)
    circle = np.stack([16 * np.cos(angle), 16 * np.sin(angle), 0 * angle], axis=1)
    centre = [np.add(p.position, np.array(p.size) / 2) for p in placed]
    for i, a in enumerate(placed):
        for j, b in enumerate(placed):
            if i != j:  # a's centre line, seen from b, may not pass through b's opening
                c = (circle @ turn_matrix(a.turn).T + centre[i] - centre[j]) @ turn_matrix(b.turn)
                through = np.flatnonzero(np.sign(c[:-1, 2]) * np.sign(c[1:, 2]) < 0)
                assert sum(np.hypot(*c[k, :2]) < 16 for k in through) % 2 == 0


def test_says_what_does_not_fit():
    with pytest.raises(NestingError, match="too big any way up") as e:
        pack_tight([box(100, 100, 20), box(10, 10, 10)], BED, seconds=1)
    assert [p.item for p in e.value.placements] == [1]


@pytest.mark.parametrize("spacing, pitch", [(3, 1.0), (1.5, 1.5)])
def test_spacing_holds_for_odd_shapes(spacing, pitch):
    rng = np.random.default_rng(3)
    meshes = []
    for i in range(9):
        m = [
            box(*rng.uniform(8, 30, 3)),
            make.cylinder(radius=rng.uniform(4, 12), height=rng.uniform(8, 40)),
            make.icosphere(radius=rng.uniform(5, 12)),
        ][i % 3]
        meshes.append(m.apply_transform(trimesh.transformations.random_rotation_matrix(rng.random(3))))
    assert_safe(meshes, pack_tight(meshes, BED, spacing, seconds=1, pitch=pitch), spacing)
