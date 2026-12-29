"""Packing test: 16 loose parts sealed in a box that is too big for the printer.

python tools/packing_test.py      # writes examples/packing_test.stl, packs it, checks the result

Finds the parts inside the box, leaves the box out and packs the rest. Then measures
the real meshes (not the packer's grid) and compares with XeroForm's own packer.
Exits with 1 if a check fails.
"""

import os
import sys
import time

import manifold3d
import numpy as np
import trimesh

from xeroform.bodies import bodies_in
from xeroform.nesting import _turned, plan
from xeroform.part import prepare_mesh
from xeroform.tightpack import pack_tight

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "examples", "packing_test.stl")
BED, SPACING, SECONDS = (95, 95, 115), 3.0, 20.0  # the app's own defaults
BOX, WALL, CELL = (204, 204, 64), 3, 49


def box(size, at=(0, 0, 0)):
    return trimesh.creation.box(extents=size).apply_translation(at)


def cylinder(r, h):
    return trimesh.creation.cylinder(radius=r, height=h, sections=64)


def loose_parts():
    """Shapes that only pack well if their holes and corners get used."""
    ring = trimesh.boolean.difference([cylinder(22, 12), cylinder(17, 14)])
    cup = trimesh.boolean.difference([cylinder(20, 36), cylinder(16, 36).apply_translation([0, 0, 4])])
    bracket = trimesh.boolean.union([box((40, 10, 14), (0, -15, 0)), box((10, 40, 14), (-15, 0, 0))])
    channel = trimesh.boolean.difference([box((40, 26, 20)), box((42, 16, 20), (0, 0, 5))])
    return (
        [ring] * 2
        + [cylinder(12, 12)] * 2
        + [cup, cylinder(10, 30)]
        + [bracket] * 4
        + [channel] * 2
        + [box((9, 9, 45))] * 3
        + [trimesh.creation.icosphere(radius=11)]
    )


def write_model(path):
    hollow = box([s - 2 * WALL for s in BOX])
    hollow.invert()
    pieces = [box(BOX), hollow]
    parts = loose_parts()
    turns = np.random.default_rng(1).permutation(len(parts))
    for spot, i in enumerate(turns):  # scattered on a 4 x 4 grid, every other one tipped over
        m = parts[i].copy()
        if spot % 2:
            m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
        pieces.append(m.apply_translation([(spot % 4 - 1.5) * CELL, (spot // 4 - 1.5) * CELL, 0]))
    trimesh.util.concatenate(pieces).export(path)
    return parts


def solid(m):
    return manifold3d.Manifold(manifold3d.Mesh(np.asarray(m.vertices, np.float32), np.asarray(m.faces, np.uint32)))


def height(placements):
    return max(p.position[2] + p.size[2] for p in placements)


def main() -> int:
    path = os.path.normpath(OUT)
    made = write_model(path)
    bodies = bodies_in(path)[0]
    free = [i for i, b in enumerate(bodies) if b.enclosed]
    meshes = [prepare_mesh(path, 1.0, body=i)[0] for i in free]

    old = height(plan(meshes, BED, SPACING))
    start = time.monotonic()
    placed = pack_tight(meshes, BED, SPACING, seconds=SECONDS)
    took, new = time.monotonic() - start, height(placed)

    real = [_turned(meshes[p.item], p.turn).apply_translation(p.position) for p in placed]
    solids = [solid(m) for m in real]
    gap = min(a.min_gap(b, SPACING + 2) for i, a in enumerate(solids) for b in solids[:i])
    sides = min(BED[0] / 2 - max(np.abs(m.bounds[:, 0]).max(), np.abs(m.bounds[:, 1]).max()) for m in real)
    low, high = min(m.bounds[0, 2] for m in real), max(m.bounds[1, 2] for m in real)
    volumes = np.allclose(sorted(m.volume for m in real), sorted(m.volume for m in made), rtol=1e-3)
    fill = sum(m.volume for m in real) / (BED[0] * BED[1] * new)

    checks = {
        f"found the box and {len(free)} of {len(made)} loose parts": len(bodies) == 17 and len(free) == len(made),
        "every part is there, whole": len(placed) == len(made) and volumes,
        f"smallest gap between parts {gap:.2f} mm (needs {SPACING:g})": gap >= SPACING - 1e-3,
        f"smallest gap to a side wall {sides:.2f} mm (needs {SPACING:g})": sides >= SPACING - 1e-3,
        f"inside the build height ({low:.1f} to {high:.1f} of {BED[2]} mm)": low >= -1e-6 and high <= BED[2] + 1e-6,
        f"lower than XeroForm's packer ({new:.1f} vs {old:.1f} mm)": new < old,
    }
    for text, ok in checks.items():
        print("PASS" if ok else "FAIL", text)
    print(f"{100 * (1 - new / old):.0f}% lower, {100 * fill:.0f}% of the used volume is part, {took:.0f} s")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
