"""Find the free solid bodies inside a model.

One file often holds several parts, or parts inside a box, shell or container.
`find_bodies` separates every solid that isn't fused to another, so each can be
picked and packed on its own:

- A solid inside another one's hollow, or fully enclosed by it, is its own body.
- An inside-out shell is a cavity and stays with the solid around it.
- Solids whose surfaces touch or cross print as one piece, so they stay together.
"""

from __future__ import annotations
import os
from dataclasses import dataclass
from functools import lru_cache

import manifold3d
import numpy as np
import trimesh

from .part import MeshError, _shells, load_mesh, repair_mesh

_TOUCH = 1e-3  # mm; surfaces closer than this print as one piece


@dataclass
class Body:
    mesh: trimesh.Trimesh  # where it is in the model
    volume: float  # mm^3 of material (overlaps inside one body count twice)
    enclosed: bool = False  # it sat inside another body


def find_bodies(mesh: trimesh.Trimesh) -> list[Body]:
    """The free solid bodies of a repaired mesh (see part.repair_mesh), largest first.
    A model that is a single body comes back as it is."""
    labels = _shells(mesh)
    if not len(labels) or labels.max() == 0:
        return [Body(mesh, abs(float(mesh.volume)))]
    groups = _joined_at_edges(mesh, labels)
    shells = [mesh.submesh([np.flatnonzero(np.isin(labels, g))], append=True, repair=False) for g in groups]
    volumes = [float(s.volume) for s in shells]
    if all(v < 0 for v in volumes):  # the whole file is inside out
        for s in shells:
            s.invert()
        volumes = [-v for v in volumes]
    order = sorted(range(len(shells)), key=lambda i: -abs(volumes[i]))
    shells, volumes = [shells[i] for i in order], [volumes[i] for i in order]
    solids = [i for i, v in enumerate(volumes) if v > 0]

    group = list(range(len(shells)))

    def root(i):
        while group[i] != i:
            i = group[i]
        return i

    around: dict[int, list[int]] = {
        i: [j for j in solids if j != i and abs(volumes[j]) > abs(volumes[i]) and _encloses(shells[j], shells[i])]
        for i in range(len(shells))
    }
    for i, v in enumerate(volumes):  # a cavity belongs to the smallest solid around it
        if v <= 0 and around[i]:
            group[root(i)] = root(min(around[i], key=lambda j: volumes[j]))
    shapes: dict[int, manifold3d.Manifold] = {}
    for a, i in enumerate(solids):
        for j in solids[:a]:
            if root(i) != root(j) and _touch(shells, shapes, i, j):
                group[root(i)] = root(j)

    bodies = []
    for r in sorted({root(i) for i in range(len(shells))}):
        ids = [i for i in range(len(shells)) if root(i) == r]
        whole = trimesh.util.concatenate([shells[i] for i in ids]) if len(ids) > 1 else shells[r]
        enclosed = any(root(j) != r for i in ids if volumes[i] > 0 for j in around[i])
        bodies.append(Body(whole, abs(sum(volumes[i] for i in ids)), enclosed))
    return sorted(bodies, key=lambda b: -b.volume)


def _joined_at_edges(mesh: trimesh.Trimesh, labels: np.ndarray) -> list[list[int]]:
    """Where solids touch face to face, the shared face comes loose as an open scrap:
    put open shells back with the ones they share an edge with."""
    edges, inverse, counts = np.unique(mesh.edges_sorted, axis=0, return_inverse=True, return_counts=True)
    inverse, owner = inverse.reshape(-1), np.repeat(labels, 3)
    graph = {i: i for i in range(labels.max() + 1)}

    def root(i):
        while graph[i] != i:
            i = graph[i]
        return i

    pairs = np.unique(np.stack([owner, inverse], axis=1), axis=0, return_counts=True)
    is_open = np.zeros(len(graph), bool)
    is_open[pairs[0][pairs[1] % 2 == 1, 0]] = True
    shared = np.flatnonzero(counts > 2)
    order = np.argsort(inverse, kind="stable")
    ends = np.cumsum(counts)
    for e in shared:
        ids = np.unique(owner[order[ends[e] - counts[e] : ends[e]]])
        if is_open[ids].any():
            for i in ids[1:]:
                graph[root(i)] = root(ids[0])
    out: dict[int, list[int]] = {}
    for i in graph:
        out.setdefault(root(i), []).append(i)
    return list(out.values())


def _encloses(outer: trimesh.Trimesh, inner: trimesh.Trimesh) -> bool:
    if (inner.bounds[0] < outer.bounds[0]).any() or (inner.bounds[1] > outer.bounds[1]).any():
        return False
    from .nesting import _inside

    points = inner.vertices[:: max(1, len(inner.vertices) // 7)][:7]
    with np.errstate(all="ignore"):  # faces seen edge-on
        return sum(_inside(outer, p) for p in points) * 2 > len(points)


def _touch(shells, shapes, i: int, j: int) -> bool:
    a, b = shells[i].bounds, shells[j].bounds
    if (a[0] > b[1] + _TOUCH).any() or (b[0] > a[1] + _TOUCH).any():
        return False
    for k in (i, j):
        if k not in shapes:
            m = shells[k]
            shapes[k] = manifold3d.Manifold(
                manifold3d.Mesh64(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.uint64))
            )
    if any(shapes[k].status() != manifold3d.Error.NoError for k in (i, j)):
        # self-crossing or non-manifold: measure points instead
        near = trimesh.proximity.closest_point(shells[j], shells[i].vertices)[1].min()
        return bool(near <= 0.05)
    if shapes[i].min_gap(shapes[j], 1.0) > _TOUCH:
        return False
    # min_gap is 0 for one solid deep inside another too: only crossing surfaces join
    common = (shapes[i] ^ shapes[j]).volume()
    small = min(shapes[i].volume(), shapes[j].volume())
    if common < small * (1 - 1e-6):
        return True
    inner, outer = (i, j) if shapes[i].volume() < shapes[j].volume() else (j, i)
    near = trimesh.proximity.closest_point(shells[outer], shells[inner].triangles_center)[1].min()
    near = min(near, trimesh.proximity.closest_point(shells[outer], shells[inner].vertices)[1].min())
    return bool(near <= _TOUCH)


def bodies_in(path: str) -> tuple[list[Body], list[str]]:
    """The bodies in a model file, and the repairs it needed. Remembers the last few files."""
    if not os.path.isfile(path):
        raise MeshError(f"File not found: {path}")
    stat = os.stat(path)
    return _bodies_in(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=4)
def _bodies_in(path: str, _changed: int, _size: int) -> tuple[list[Body], list[str]]:
    mesh = load_mesh(path)
    with np.errstate(all="ignore"):
        repairs = repair_mesh(mesh)
    return find_bodies(mesh), repairs
