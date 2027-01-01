"""The plate in 3D: every copy of every part where it will be printed, shaded.

Drag a part to slide it across the plate (Shift: up and down), or drag one of the
selected part's arrows to move it along X, Y or Z; arrow keys and Page Up/Down
nudge it. Drag empty space to orbit, scroll to zoom, right-drag to pan,
right-click for the part's menu, double-click to reset. In face-picking mode a click on a
part lays it flat on the face clicked. Drawn with QPainter (back to front), so
it needs no OpenGL.
"""

from __future__ import annotations
import math
from dataclasses import dataclass, field

import numpy as np
from scipy.spatial import ConvexHull, QhullError
from PySide6.QtCore import QLineF, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPolygonF
from PySide6.QtWidgets import QWidget

from ..nesting import Spot
from . import theme
from .scene import at_spot, turned_normals
from .views import _alpha, _mix, _overlay_text, _pen, paint_canvas

PROBLEM = "#e5484d"
AXES = (("X", "#e5484d", (1.0, 0, 0)), ("Y", "#30a46c", (0, 1.0, 0)), ("Z", "#0066cc", (0, 0, 1.0)))
ARROW = 62  # px, length of a move arrow
_LIGHT = np.array([-0.38, 0.74, 0.55])  # from above, a little left, behind the viewer


@dataclass
class SceneItem:
    """One copy of a part: its posed display mesh (centred, resting on z = 0) and where it is."""

    row: int
    copy: int
    triangles: np.ndarray  # (n, 3, 3) posed, before the spot
    normals: np.ndarray  # (n, 3) posed
    file_normals: np.ndarray  # (n, 3) in the model file's own frame, for laying flat on a face
    spot: Spot
    tint: int = 0  # which pastel (theme.PASTELS)
    edges: np.ndarray | None = None  # (n, 3) which sides of each face are sharp
    parked: bool = False  # no place in the chamber: shown beside the plate
    placed: tuple | None = field(default=None, repr=False, compare=False)  # (spot, triangles, normals) at the spot


class ModelView(QWidget):
    selected = Signal(int)  # row of the part clicked
    moved = Signal(int, int, tuple)  # row, copy, new spot - while a part is dragged
    move_done = Signal()  # the drag ended
    face_picked = Signal(int, object)  # row, normal of the face clicked (model file frame)
    menu_requested = Signal(int, int, object)  # row, copy, screen position
    delete_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.items: list[SceneItem] = []
        self.volume: tuple[float, float, float] | None = None
        self.selected_row = -1
        self.problems: set[tuple[int, int]] = set()  # (row, copy) of parts too close or outside
        self.picking = False
        self._frame = None  # what the last paint drew, for picking
        self._press = None
        self._drag_item: SceneItem | None = None
        self._hover = None
        self.selected_copy = 0
        self._axis: int | None = None  # the move arrow being dragged
        self._travel = 0.0  # px the mouse has moved since the press
        self.reset_view()

    # --- input from the window ----------------------------------------------------

    def set_scene(self, items: list[SceneItem], volume, selected_row: int = -1, problems=()) -> None:
        self.items, self.volume = items, volume
        self.selected_row, self.problems = selected_row, set(problems)
        self._frame, self._hover, self._drag_item = None, None, None  # they referred to the old items
        self.update()

    def set_selected(self, row: int) -> None:
        self.selected_row = row
        self.update()

    def set_problems(self, problems) -> None:
        self.problems = set(problems)
        self.update()

    def set_picking(self, on: bool) -> None:
        self.picking = on
        self._hover = None
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self.update()

    # --- camera -------------------------------------------------------------------

    def reset_view(self) -> None:
        self.yaw, self.elev, self.zoom = math.radians(-35), math.radians(35), 1.0
        self.pan = np.zeros(2)
        self.update()

    def top_view(self) -> None:
        self.yaw, self.elev = 0.0, math.radians(90)
        self.pan = np.zeros(2)
        self.update()

    def _extent(self) -> tuple[np.ndarray, float]:
        """Centre and radius of what to fit: the plate and the parts on it, or the parts."""
        if self.volume:
            X, Y, Z = self.volume
            tops = [self._triangles(it)[0][..., 2].max() for it in self.items]
            height = min(Z, max([*tops, 1.25 * max(X, Y)]))
            lo, hi = np.array([-X / 2, -Y / 2, 0.0]), np.array([X / 2, Y / 2, height])
            for it in self.items:
                if it.parked:  # keep what waits beside the plate in sight
                    pts = self._triangles(it)[0].reshape(-1, 3)
                    lo, hi = np.minimum(lo, pts.min(axis=0)), np.maximum(hi, pts.max(axis=0))
        elif self.items:
            pts = np.concatenate([self._triangles(it)[0].reshape(-1, 3) for it in self.items])
            lo, hi = pts.min(axis=0), pts.max(axis=0)
        else:
            lo, hi = np.array([-50.0, -50, 0]), np.array([50.0, 50, 50])
        return (lo + hi) / 2, max(float(np.linalg.norm(hi - lo)) / 2, 1.0)

    def _camera(self):
        centre, radius = self._extent()
        cy, sy = math.cos(self.yaw), math.sin(self.yaw)
        ce, se = math.cos(self.elev), math.sin(self.elev)
        scale = self.zoom * min(self.width(), self.height()) * 0.46 / radius
        right = np.array([cy, -sy, 0.0])
        ahead = np.array([sy, cy, 0.0])  # away from the viewer, level
        up = ce * np.array([0, 0, 1.0]) + se * ahead
        into = ce * ahead - se * np.array([0, 0, 1.0])  # the viewing direction
        origin = np.array([self.width() / 2, self.height() / 2]) + self.pan
        return centre, scale, right, up, into, origin

    def _project(self, pts: np.ndarray, cam) -> np.ndarray:
        centre, scale, right, up, _, origin = cam
        rel = pts - centre
        return np.stack([origin[0] + (rel @ right) * scale, origin[1] - (rel @ up) * scale], axis=-1)

    # --- interaction ------------------------------------------------------------------

    def mousePressEvent(self, event):
        pos = event.position()
        self._press = (pos, event.button())
        self._drag_item, self._axis, self._travel = None, None, 0.0
        if event.button() != Qt.LeftButton:
            return
        if not self.picking:
            axis = self._hit_arrow(pos)
            if axis is not None:
                self._axis, self._drag_item = axis, self.current_item()
                self.setCursor(Qt.ClosedHandCursor)
                return
        hit = self._hit(pos)
        if hit is None:
            return
        item, face = hit
        if self.picking:
            self.face_picked.emit(item.row, item.file_normals[face])
            return
        self._select(item)
        self._drag_item = item
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._press is None:
            if self.picking:
                self._hover = self._hit(pos)
                self.update()
            return
        last, button = self._press
        d = pos - last
        self._press = (pos, button)
        self._travel += abs(d.x()) + abs(d.y())
        if self._drag_item is not None:
            if self._axis is not None:
                self._move_along(self._drag_item, self._axis, d.x(), d.y())
            elif event.modifiers() & Qt.ShiftModifier:
                self._move_along(self._drag_item, 2, d.x(), d.y())
            else:
                self._move_item(self._drag_item, d.x(), d.y())
        elif button == Qt.LeftButton and not self.picking:
            self.yaw += math.radians(d.x() * 0.5)
            self.elev = min(max(self.elev + math.radians(d.y() * 0.4), 0.0), math.radians(90))
        elif button in (Qt.RightButton, Qt.MiddleButton):
            self.pan = self.pan + (d.x(), d.y())
        self.update()

    def mouseReleaseEvent(self, event):
        if self._drag_item is not None:
            if self._travel > 0:
                self.move_done.emit()
        elif event.button() == Qt.RightButton and self._travel < 4:
            hit = self._hit(event.position())
            if hit is not None:
                self._select(hit[0])
                self.menu_requested.emit(hit[0].row, hit[0].copy, event.globalPosition().toPoint())
        self._press, self._drag_item, self._axis = None, None, None
        self.setCursor(Qt.CrossCursor if self.picking else Qt.ArrowCursor)
        self.update()

    def keyPressEvent(self, event):
        item = self.current_item()
        key = event.key()
        if item is None or self.picking:
            super().keyPressEvent(event)
            return
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_requested.emit()
            return
        step = 0.1 if event.modifiers() & Qt.ShiftModifier else 1.0
        moves = {
            Qt.Key_Left: (-step, 0, 0),
            Qt.Key_Right: (step, 0, 0),
            Qt.Key_Down: (0, -step, 0),
            Qt.Key_Up: (0, step, 0),
            Qt.Key_PageDown: (0, 0, -step),
            Qt.Key_PageUp: (0, 0, step),
        }
        if key not in moves:
            super().keyPressEvent(event)
            return
        self._move_by(item, np.array(moves[key], dtype=float))
        self.move_done.emit()
        self.update()

    def _select(self, item: SceneItem) -> None:
        self.selected_copy = item.copy
        self.selected.emit(item.row)
        self.update()

    def current_item(self) -> SceneItem | None:
        """The selected copy (or the first of the selected part)."""
        mine = [it for it in self.items if it.row == self.selected_row]
        return next((it for it in mine if it.copy == self.selected_copy), mine[0] if mine else None)

    def arrows(self):
        """(axis, screen start, screen end) of the selected part's move arrows."""
        item = self.current_item()
        if item is None or item.parked or self.picking:
            return []
        pts = self._triangles(item)[0].reshape(-1, 3)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        anchor = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, hi[2]])
        cam = self._camera()
        _, scale, right, up, _, _ = cam
        start = self._project(anchor, cam)
        out = []
        for i, (_, _, axis) in enumerate(AXES):
            step = np.array([np.dot(axis, right), -np.dot(axis, up)])
            if np.linalg.norm(step) > 0.25:  # an axis pointing at the viewer can't be dragged
                out.append((i, start, start + step * ARROW))
        return out

    def _hit_arrow(self, pos: QPointF) -> int | None:
        p = np.array([pos.x(), pos.y()])
        best, found = 9.0, None
        for axis, a, b in self.arrows():
            ab = b - a
            k = min(max(float((p - a) @ ab / (ab @ ab)), 0.25), 1.15)  # not at the shared middle
            gap = float(np.linalg.norm(p - (a + k * ab)))
            if gap < best:
                best, found = gap, axis
        return found

    def _move_along(self, item: SceneItem, axis: int, dx: float, dy: float) -> None:
        """Move along one axis by as much of a mouse move as points that way."""
        _, scale, right, up, _, _ = self._camera()
        unit = np.array(AXES[axis][2])
        screen = np.array([unit @ right, -(unit @ up)]) * scale
        length = float(screen @ screen)
        if length > (0.2 * scale) ** 2:
            self._move_by(item, unit * float(screen @ (dx, dy)) / length)

    def _move_by(self, item: SceneItem, delta: np.ndarray) -> None:
        x, y, z, turn = item.spot
        x, y, z = x + delta[0], y + delta[1], z + delta[2]
        if self.volume:
            X, Y, Z = self.volume
            x, y = min(max(x, -X / 2), X / 2), min(max(y, -Y / 2), Y / 2)
            height = float(np.ptp(self._triangles(item)[0][..., 2]))
            z = min(max(z, 0.0), max(Z - height, 0.0))
        item.spot, item.parked = (float(x), float(y), float(z), turn), False
        self.moved.emit(item.row, item.copy, item.spot)

    def mouseDoubleClickEvent(self, event):
        if self._hit(event.position()) is None:
            self.reset_view()

    def wheelEvent(self, event):
        self.zoom = min(max(self.zoom * 1.0015 ** event.angleDelta().y(), 0.2), 30)
        self.update()

    def leaveEvent(self, event):
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def _move_item(self, item: SceneItem, dx: float, dy: float) -> None:
        """Slide a part across the plate by a mouse move of (dx, dy) pixels."""
        _, scale, right, up, _, _ = self._camera()
        se = math.sin(self.elev)
        if se < 0.15:  # looking along the plate: only sideways moves make sense
            across, ahead = dx / scale, 0.0
        else:
            across, ahead = dx / scale, -dy / (scale * se)
        level = np.array([math.sin(self.yaw), math.cos(self.yaw), 0.0])
        self._move_by(item, across * right + ahead * level)

    def _hit(self, pos: QPointF):
        """The part (SceneItem, face index) under a widget position, nearest first."""
        if self._frame is None:
            return None
        screen, owners, faces, dist = self._frame
        if not len(screen):
            return None
        p = np.array([pos.x(), pos.y()])
        a, b, c = screen[:, 0], screen[:, 1], screen[:, 2]

        def side(u, v):
            return (v[:, 0] - u[:, 0]) * (p[1] - u[:, 1]) - (v[:, 1] - u[:, 1]) * (p[0] - u[:, 0])

        s1, s2, s3 = side(a, b), side(b, c), side(c, a)
        inside = ((s1 >= 0) & (s2 >= 0) & (s3 >= 0)) | ((s1 <= 0) & (s2 <= 0) & (s3 <= 0))
        hits = np.flatnonzero(inside)
        if not len(hits):
            return None
        k = hits[np.argmin(dist[hits])]
        return self.items[owners[k]], int(faces[k])

    # --- drawing ------------------------------------------------------------------------

    @staticmethod
    def _triangles(item: SceneItem):
        """The item's triangles and normals where it is now."""
        if item.placed is None or item.placed[0] != item.spot:
            item.placed = (
                item.spot,
                at_spot(item.triangles, item.spot),
                turned_normals(item.normals, int(item.spot[3])),
            )
        return item.placed[1:]

    def paintEvent(self, event):
        t = theme.current()
        p = QPainter(self)
        paint_canvas(p, self)
        cam = self._camera()
        p.setRenderHint(QPainter.Antialiasing)
        self._paint_plate(p, cam)
        self._paint_shadows(p, cam)
        p.setRenderHint(QPainter.Antialiasing, False)  # thousands of small faces: crisp and fast
        self._paint_parts(p, cam, t)
        p.setRenderHint(QPainter.Antialiasing)
        if self.volume:
            self._paint_volume_top(p, cam)
        self._paint_arrows(p)
        self._paint_labels(p, cam, t)
        hint = (
            "click a face to lay the part flat on it"
            if self.picking
            else "drag a part or its arrows to move · drag to orbit · right-click for options"
        )
        _overlay_text(p, self, hint, "bottom-left")

    def _paint_plate(self, p: QPainter, cam) -> None:
        t = theme.current()
        if self.volume:
            X, Y, _ = self.volume
        else:
            _, radius = self._extent()
            X = Y = radius * 1.6
        corners = np.array([[-X / 2, -Y / 2, 0], [X / 2, -Y / 2, 0], [X / 2, Y / 2, 0], [-X / 2, Y / 2, 0]])
        plate = QPolygonF([QPointF(*q) for q in self._project(corners, cam).tolist()])
        p.setPen(_pen(t["border_hi"], 1))
        p.setBrush(QColor(t["plate"]))
        p.drawPolygon(plate)
        p.setBrush(Qt.NoBrush)
        step = 10.0 if max(X, Y) <= 400 else 50.0
        lines = []
        for x in np.arange(-X / 2 + (X / 2) % step, X / 2, step):
            lines.append([[x, -Y / 2, 0], [x, Y / 2, 0]])
        for y in np.arange(-Y / 2 + (Y / 2) % step, Y / 2, step):
            lines.append([[-X / 2, y, 0], [X / 2, y, 0]])
        if lines:
            ends = self._project(np.array(lines, dtype=float), cam)
            p.setPen(_pen(t["grid"], 1))
            p.drawLines([QLineF(a[0], a[1], b[0], b[1]) for a, b in ends.tolist()])
        if self.volume:  # the chamber walls, faintly
            Z = self.volume[2]
            uprights = np.array([[c, c + (0, 0, Z)] for c in corners])
            ends = self._project(uprights, cam)
            p.setPen(_pen(_alpha(t["muted"], 70), 1, Qt.DashLine))
            p.drawLines([QLineF(a[0], a[1], b[0], b[1]) for a, b in ends.tolist()])

    def _paint_shadows(self, p: QPainter, cam) -> None:
        """A soft shadow straight below every part, so its height reads."""
        p.setPen(Qt.NoPen)
        p.setBrush(_alpha(theme.current()["shade"], 70 if theme.is_dark() else 20))
        for item in self.items:
            flat = self._triangles(item)[0].reshape(-1, 3)[:, :2]
            try:
                ring = flat[ConvexHull(flat).vertices]
            except (QhullError, ValueError):  # seen edge-on, or empty
                continue
            ground = np.column_stack([ring, np.zeros(len(ring))])
            p.drawPolygon(QPolygonF([QPointF(*q) for q in self._project(ground, cam).tolist()]))

    def _paint_volume_top(self, p: QPainter, cam) -> None:
        X, Y, Z = self.volume
        corners = np.array([[-X / 2, -Y / 2, Z], [X / 2, -Y / 2, Z], [X / 2, Y / 2, Z], [-X / 2, Y / 2, Z]])
        top = QPolygonF([QPointF(*q) for q in self._project(corners, cam).tolist()])
        p.setPen(_pen(_alpha(theme.current()["muted"], 70), 1, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(top)

    def _paint_arrows(self, p: QPainter) -> None:
        for axis, a, b in self.arrows():
            name, color, _ = AXES[axis]
            along = (b - a) / np.linalg.norm(b - a)
            side = np.array([-along[1], along[0]])
            p.setPen(_pen(color, 3))
            p.drawLine(QPointF(*a), QPointF(*(b - along * 8)))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            head = [b + along * 4, b - along * 10 + side * 7, b - along * 10 - side * 7]
            p.drawPolygon(QPolygonF([QPointF(*q) for q in head]))
            p.setPen(QColor(color))
            p.drawText(QPointF(*(b + along * 12 + (-4, 4))), name)

    def _paint_labels(self, p: QPainter, cam, t) -> None:
        """The chamber's size, and the selected part's size and place: the scale."""
        p.setPen(QColor(t["muted"]))
        if self.volume:
            X, Y, Z = self.volume
            floor = np.array([[x, y, 0.0] for x in (-X / 2, X / 2) for y in (-Y / 2, Y / 2)])
            corners = self._project(floor, cam)
            low = corners[np.argmax(corners[:, 1])]  # the corner nearest the bottom of the screen
            p.drawText(QPointF(low[0] - 70, min(low[1] + 20, self.height() - 40)), f"{X:g} × {Y:g} × {Z:g} mm chamber")
        item = self.current_item()
        if item is None:
            return
        pts = self._triangles(item)[0].reshape(-1, 3)
        size = np.ptp(pts, axis=0)
        text = f"{size[0]:.1f} × {size[1]:.1f} × {size[2]:.1f} mm"
        if item.parked:
            text += " · not in the chamber yet"
        else:
            text += f" · X {item.spot[0]:.1f}  Y {item.spot[1]:.1f}  Z {item.spot[2]:.1f}"
        p.setPen(QColor(t["text"]))
        p.drawText(self.rect().adjusted(16, 58, -16, 0), Qt.AlignTop | Qt.AlignHCenter, text)

    def _paint_parts(self, p: QPainter, cam, t) -> None:
        if not self.items:
            self._frame = None
            return
        _, _, _, _, into, _ = cam
        tris, norms, owners, faces, sharp = [], [], [], [], []
        for i, item in enumerate(self.items):
            world, normals = self._triangles(item)
            front = normals @ into < 1e-9  # facing the viewer (closed meshes: skip the back)
            tris.append(world[front])
            norms.append(normals[front])
            owners.append(np.full(int(front.sum()), i))
            faces.append(np.flatnonzero(front))
            sharp.append(item.edges[front] if item.edges is not None else np.zeros((int(front.sum()), 3), bool))
        tris, norms = np.concatenate(tris), np.concatenate(norms)
        owners, faces, sharp = np.concatenate(owners), np.concatenate(faces), np.concatenate(sharp)
        dist = tris.mean(axis=1) @ into
        order = np.argsort(-dist)  # far ones first
        tris, norms, owners, faces, dist = tris[order], norms[order], owners[order], faces[order], dist[order]
        sharp = sharp[order]
        screen = self._project(tris, cam)
        self._frame = (screen, owners, faces, dist)

        light = _LIGHT @ np.stack([cam[2], cam[3], -into])  # fixed to the camera
        light /= np.linalg.norm(light)
        shade = np.clip(0.25 + 0.75 * np.clip(norms @ light, 0, 1), 0, 1)
        levels = np.round(shade * 31).astype(int)
        base = {}
        for i, item in enumerate(self.items):
            if (item.row, item.copy) in self.problems:
                base[i] = PROBLEM
            elif item.row == self.selected_row:
                base[i] = t["accent"]
            elif item.parked:
                base[i] = t["faint"]
            else:
                base[i] = theme.pastel(item.tint)
        # each colour runs from its own shaded tone to a slightly lighter one
        tones = {i: (_mix(c, t["shade"], 0.5).name(), _mix(c, "#ffffff", 0.16).name()) for i, c in base.items()}
        palette: dict[tuple[int, int], QColor] = {}
        hover = None
        if self.picking and self._hover is not None:
            hover = (self.items.index(self._hover[0]), self._hover[1])
        p.setPen(Qt.NoPen)
        line = _pen(_alpha(t["shade"], 170), 1)
        for tri, owner, face, level, edge in zip(
            screen.tolist(), owners.tolist(), faces.tolist(), levels.tolist(), sharp.tolist()
        ):
            if hover == (owner, face):
                color = QColor(t["accent_glow"])
            else:
                key = (owner, level)
                if key not in palette:
                    palette[key] = _mix(*tones[owner], level / 31)
                color = palette[key]
            p.setBrush(color)
            p.drawPolygon(QPolygonF([QPointF(*tri[0]), QPointF(*tri[1]), QPointF(*tri[2])]))
            if any(edge):  # drawn with its face, so nearer faces cover it
                p.setPen(line)
                for i in range(3):
                    if edge[i]:
                        p.drawLine(QPointF(*tri[i]), QPointF(*tri[(i + 1) % 3]))
                p.setPen(Qt.NoPen)

    def restyle(self) -> None:
        self.update()
