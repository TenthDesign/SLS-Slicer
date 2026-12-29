"""Tight packing: place parts by their real shape, turned any way up.

nesting.pack_shapes lowers parts from above and only spins them. This packer may
also tip them over, and looks for room anywhere: under an overhang, inside a ring
or in a cup lying on its side. It tries many orders and keeps the lowest build.

A part only goes where it can still slide straight out along X, Y or Z, so parts
never lock together, and never into a closed hollow. Works on a grid of cells
that errs on the side of too much material, so the spacing always holds.
"""

from __future__ import annotations
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import trimesh
from scipy import fft, ndimage

from .nesting import _TOL, NestingError, Placement, _centre, turn_matrix

ANY_WAY_UP = tuple(360 * face + turn for face in range(6) for turn in (0, 90, 180, 270))
UPRIGHT = (0, 90, 180, 270)


def _cells(boxes: np.ndarray, pitch: float) -> tuple[np.ndarray, np.ndarray]:
    """Every cell that the boxes touch, hollows filled, and the first cell's index."""
    lo = np.floor(boxes[:, 0] / pitch + 1e-6).astype(int)
    hi = np.maximum(np.ceil(boxes[:, 1] / pitch - 1e-6).astype(int) - 1, lo)
    first = lo.min(axis=0)
    grid = np.zeros(hi.max(axis=0) - first + 1, bool)
    for corner in np.ndindex(2, 2, 2):  # boxes are smaller than a cell: their corners cover them
        grid[tuple((np.where(corner, hi, lo) - first).T)] = True
    return ndimage.binary_fill_holes(grid), first


def _boxes(mesh: trimesh.Trimesh, pitch: float) -> np.ndarray:
    """(n, 2, 3) boxes of the mesh's triangles, split until each is smaller than a cell."""
    v, f = trimesh.remesh.subdivide_to_size(mesh.vertices, mesh.faces, pitch * 0.7, max_iter=30)
    tri = v[f]
    return np.stack([tri.min(axis=1), tri.max(axis=1)], axis=1)


def _turn_boxes(boxes: np.ndarray, turn: int) -> np.ndarray:
    return np.sort(boxes @ turn_matrix(turn).T, axis=1)


class _Shape:
    """A part at one turn, on the grid."""

    def __init__(self, boxes, turn, pitch, kernel):
        b = _turn_boxes(boxes, turn)
        low = b[:, 0].min(axis=0)
        self.turn, self.extents = turn, b[:, 1].max(axis=0) - low
        self.grid, _ = _cells(b - low, pitch)
        self.size = np.array(self.grid.shape)
        self.mid = float(np.nonzero(self.grid)[2].mean())
        self.grown = _grow(self.grid, kernel)


def _kernel(gap: float, pitch: float) -> np.ndarray:
    """Cell offsets at which two cells could be closer than `gap`."""
    r = int(np.ceil(gap / pitch)) + 1
    d = np.maximum(np.abs(np.indices((2 * r + 1,) * 3) - r) - 1, 0) * pitch
    k = (d**2).sum(axis=0) < gap**2 - 1e-9
    k[r, r, r] = True
    return k


def _convolve(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Which cells the sum of one filled cell of each can reach."""
    full = [m + n - 1 for m, n in zip(a.shape, b.shape)]
    fast = [fft.next_fast_len(n, real=True) for n in full]
    out = fft.irfftn(fft.rfftn(a.astype(np.float32), fast) * fft.rfftn(b.astype(np.float32), fast), fast)
    return out[tuple(slice(0, n) for n in full)] > 0.5


def _grow(grid: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """The filled cells grown by the spacing; the result starts k cells earlier on every side."""
    return _convolve(grid, kernel)


class _Clashes:
    """For two shapes, the offsets at which they'd be too close. Worked out once, then kept."""

    LIMIT = 300_000_000  # bytes

    def __init__(self):
        self.kept, self.bytes = {}, 0

    def __call__(self, placed: _Shape, new: _Shape) -> np.ndarray:
        key = (id(placed), id(new))
        out = self.kept.get(key)
        if out is None:
            out = _convolve(placed.grown, new.grid[::-1, ::-1, ::-1])
            if self.bytes > self.LIMIT:
                self.kept, self.bytes = {}, 0
            self.kept[key] = out
            self.bytes += out.nbytes
        return out


def _lowest(s: _Shape, room, k, out, clashes, walls) -> np.ndarray | None:
    """The lowest cell where the part fits and can still slide straight out, nearest the corner."""
    n = room - s.size + 1
    if (n < 1).any():
        return None
    first = s.size + k - 1  # index of position 0: the map also covers sliding right out of the chamber
    if walls is None:
        hit = np.zeros(room + first + k, bool)
    else:
        hit = walls[id(s)][:, :, : room[2] + first[2] + k].copy()
    for _, other, at in out:
        c = clashes(other, s)
        top = hit.shape[2] - at[2]
        hit[tuple(slice(p, p + m) for p, m in zip(at, c.shape))] |= c[:, :, :top]
    free = ~hit[tuple(slice(f, f + c) for f, c in zip(first, n))]
    for z in np.flatnonzero(free.any(axis=(0, 1))):
        x, y = np.nonzero(free[:, :, z])
        for j in np.argsort(x + y, kind="stable"):
            p, q, r = np.array([x[j], y[j], z]) + first
            lines = ((hit[:, q, r], p), (hit[p, :, r], q), (hit[p, q, :], r))
            if any(not line[i:].any() or not line[:i].any() for line, i in lines):
                return np.array([x[j], y[j], z])
    return None


def pack_tight(
    meshes: list[trimesh.Trimesh],
    volume,
    spacing: float = 3.0,
    turns: tuple[int, ...] = ANY_WAY_UP,
    names: list[str] | None = None,
    pinned: dict[int, Placement] | None = None,
    seconds: float = 20.0,
    pitch: float = 1.0,
    progress=None,
) -> list[Placement]:
    """Where every mesh goes, as low and tight as could be found in `seconds`.

    pinned   : parts that stay where they are; the rest is packed around them.
    turns    : the turns a part may take (see nesting.turn_matrix).
    progress : progress(message), called often; raise from it to cancel.

    The first round always finishes, however long it takes. Raises NestingError if
    parts are left over; its `placements` say where the others went.
    """
    start, pinned = time.monotonic(), pinned or {}
    names = names or [f"part {i + 1}" for i in range(len(meshes))]
    told = 0.0

    def tell(message):
        nonlocal told
        if progress and time.monotonic() - told > 0.1:
            progress(message)
            told = time.monotonic()

    todo = [i for i in range(len(meshes)) if i not in pinned]
    corner = np.array([spacing - volume[0] / 2, spacing - volume[1] / 2, 0.0])  # of the usable room
    space = np.array([volume[0] - 2 * spacing, volume[1] - 2 * spacing, volume[2]], dtype=float)
    room = np.floor(space / pitch + 1e-6).astype(int)
    if (room < 1).any():
        raise NestingError("The spacing leaves no room in the build volume.")

    kernel = _kernel(spacing, pitch)
    k = kernel.shape[0] // 2
    boxes, found = {}, {}
    for m in meshes:
        if id(m) in boxes:
            continue
        tell("Looking at the shapes")
        boxes[id(m)] = b = _boxes(m, pitch)
        found[id(m)] = options = []
        if not any(meshes[j] is m for j in todo):
            continue
        with ThreadPoolExecutor(4) as pool:
            turned = list(pool.map(lambda turn, b=b: _Shape(b, turn, pitch, kernel), turns))
        for s in turned:
            if (s.extents <= space + _TOL).all() and (s.size <= room).all():
                if not any(np.array_equal(s.grid, o.grid) for o in options):  # a cube looks the same
                    options.append(s)
    shapes = {i: found[id(meshes[i])] for i in todo}
    too_big = [i for i in todo if not shapes[i]]
    todo = [i for i in todo if shapes[i]]

    blocked = np.zeros(room, bool)
    base = 0.0
    for i, p in pinned.items():
        b = _turn_boxes(boxes[id(meshes[i])], p.turn)
        g, first = _cells(b - b[:, 0].min(axis=0) + np.asarray(p.position) - corner, pitch)
        a, z = np.maximum(first, 0), np.minimum(first + g.shape, room)
        if (a < z).all():
            blocked[tuple(map(slice, a, z))] |= g[tuple(map(slice, a - first, z - first))]
        base = max(base, p.position[2] + p.size[2])

    distinct = {id(s): s for i in todo for s in shapes[i]}
    walls = None  # where each shape would hit the pinned parts
    if pinned:
        around = _grow(blocked, kernel)
        walls = {key: _convolve(around, s.grid[::-1, ::-1, ::-1]) for key, s in distinct.items()}
    clashes = _Clashes()

    def run(order, rule, limit):
        """Place the parts one by one: (parts left out, height, spots), or None if it can't beat `best`."""
        top, out, missed = base, [], []
        height = np.array([room[0], room[1], limit])
        for n, i in enumerate(order):
            tell(f"Packing part {n + 1} of {len(order)}" if best is None else f"Tightening: {best[1]:.1f} mm so far")
            options = shapes[i]
            if rule >= 3:  # keep parts the way up they came, where that fits: sometimes that wins
                options = [s for s in options if s.turn < 360] or options
            spots = pool.map(lambda s: (s, _lowest(s, height, k, out, clashes, walls)), options)
            pick = None
            for s, at in spots:
                if at is None:
                    continue
                high, mid = at[2] * pitch + s.extents[2], (at[2] + s.mid) * pitch
                key = ((max(high, top), mid), (high, mid), (mid, high))[rule % 3] + (
                    at[0] + at[1] + s.size[0] + s.size[1],
                )
                if pick is None or key < pick[0]:
                    pick = (key, s, at, max(high, top))
            if pick is None:
                missed.append(i)
            else:
                out.append((i, pick[1], pick[2]))
                top = pick[3]
            if best is not None and ((len(missed), top) >= best[:2] or time.monotonic() - start > seconds):
                return None
        return len(missed), top, out

    weight = {i: abs(float(meshes[i].volume)) for i in todo}
    longest = {i: float(max(meshes[i].extents)) for i in todo}
    box = {i: float(np.prod(meshes[i].extents)) for i in todo}
    orders = [sorted(todo, key=lambda i, k=k: -k[i]) for k in (box, weight, longest)]
    rng = np.random.default_rng(0)
    best, best_order, best_rule = None, None, 0
    seen, tries = set(), 0
    with ThreadPoolExecutor(4) as pool:
        while todo:
            if tries < 18:
                order, rule = orders[tries // 6], tries % 6
            else:  # small random changes to the best order so far
                order, rule = list(best_order), best_rule if rng.random() < 0.7 else int(rng.integers(6))
                for _ in range(rng.integers(1, 4)):
                    a, b = rng.integers(0, len(order), 2)
                    order.insert(b, order.pop(a))
            tries += 1
            key = (rule, *(id(meshes[i]) for i in order))  # copies are interchangeable
            if key not in seen:
                seen.add(key)
                # once everything fits, only a lower build is worth looking for
                full = best is None or best[0]
                result = run(order, rule, room[2] if full else min(int(np.ceil(best[1] / pitch)), room[2]))
                if result:
                    best, best_order, best_rule = result, order, rule
            if time.monotonic() - start > seconds or tries > 5000 or (len(todo) == 1 and tries > 5):
                break
            if best[0] == 0 and best[1] <= base + _TOL:
                break  # everything fits beside what's already there

    placed = [
        Placement(i, tuple(float(v) for v in at * pitch + corner), s.turn, tuple(float(e) for e in s.extents))
        for i, s, at in (best[2] if best else [])
    ]
    if placed and not pinned:
        placed = _centre(placed)
    placed = sorted([*pinned.values(), *placed], key=lambda p: p.item)
    if len(placed) < len(meshes):
        left = sorted(set(range(len(meshes))) - {p.item for p in placed})
        error = NestingError(
            f"{len(left)} of {len(meshes)} parts don't fit in the build volume: "
            + ", ".join(names[i] for i in left[:5])
            + ("…" if len(left) > 5 else "")
            + (f". {names[too_big[0]]} is too big any way up." if too_big else ".")
        )
        error.placed, error.placements = len(placed), placed
        raise error
    return placed
