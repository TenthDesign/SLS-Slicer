"""The parts on the plate as geometry, for drawing and checking: simplified
display meshes, parts posed (scaled and oriented) as the slicer will see them,
and the triangles of each copy where it sits."""

from __future__ import annotations

import numpy as np
import trimesh

from ..nesting import Spot, turn_matrix
from ..orient import Angles, rotate_mesh
from ..part import place_on_platform

DISPLAY_FACES = 8000  # triangles per part in the views
FINE_FACES = 3000  # splitting long triangles may always go up to this many


def simplified(mesh: trimesh.Trimesh, faces: int = DISPLAY_FACES) -> trimesh.Trimesh:
    """A lighter copy of `mesh` for drawing, about `faces` triangles. Edges are
    collapsed where that changes the shape least (quadric error), so thin walls,
    frames and holes stay what they are."""
    if len(mesh.faces) <= faces:
        return mesh.copy()
    return mesh.simplify_quadric_decimation(face_count=faces)


def for_drawing(mesh: trimesh.Trimesh, faces: int = DISPLAY_FACES) -> trimesh.Trimesh:
    """`simplified`, with long thin triangles (flat sides of CAD parts) split up: the
    views draw back to front by each triangle's middle, which only works when no
    triangle is much bigger than its neighbours."""
    m = simplified(mesh, faces)
    limit = float(m.extents.max()) / 8
    if len(m.faces) < faces and float(m.edges_unique_length.max(initial=0)) > limit:
        vertices, kept = trimesh.remesh.subdivide_to_size(m.vertices, m.faces, max_edge=limit, max_iter=4)
        if len(kept) <= max(faces * 1.5, FINE_FACES):
            m = trimesh.Trimesh(vertices, kept, process=False)
    return m


def creases(mesh: trimesh.Trimesh, angle: float = 30.0) -> np.ndarray:
    """(n, 3) bools: which sides of each face are a sharp edge of the part. Side i
    runs from corner i to corner i + 1."""
    welded = mesh.copy()
    welded.merge_vertices()
    out = np.zeros((len(mesh.faces), 3), bool)
    if len(welded.faces) != len(mesh.faces) or not len(welded.face_adjacency):
        return out
    sharp = welded.face_adjacency_angles > np.radians(angle)
    for pair, edge in zip(welded.face_adjacency[sharp], welded.face_adjacency_edges[sharp]):
        for f in pair:
            corners = welded.faces[f]
            for i in range(3):
                if {corners[i], corners[(i + 1) % 3]} == set(edge):
                    out[f, i] = True
    return out


def posed(mesh: trimesh.Trimesh, rotation: Angles, scale: float) -> trimesh.Trimesh:
    """A copy of `mesh` scaled and oriented like the slicer does, then centred on
    the plate with its lowest point at z = 0."""
    m = mesh.copy()
    if scale != 1.0:
        m.apply_scale(scale)
    rotate_mesh(m, rotation)
    place_on_platform(m)
    return m


def at_spot(triangles: np.ndarray, spot: Spot) -> np.ndarray:
    """(n, 3, 3) triangles of a posed part, turned and moved to `spot`."""
    x, y, z, turn = spot
    out = triangles @ turn_matrix(turn).T
    if turn >= 360:  # tipped over: centre it and rest it on the plate again
        lo, hi = out.min(axis=(0, 1)), out.max(axis=(0, 1))
        out -= ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2])
    return out + (x, y, z)


def turned_normals(normals: np.ndarray, turn: int) -> np.ndarray:
    return normals @ turn_matrix(turn).T
