"""Sidebar panels: the parts to print, and every slicing setting."""

from __future__ import annotations
from dataclasses import dataclass, field, fields

import numpy as np
import trimesh

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import SliceConfig
from ..nesting import Spot
from ..orient import NO_ROTATION, Angles, extents
from ..part import HUGE_MM, TINY_MM, MeshReport
from ..pipeline import part_name
from ..project import ProjectPart
from ..scan_order import SCAN_ORDERS
from ..summary import describe_settings
from . import theme
from .widgets import Card, ChoiceField, CountField, NumberField, soft_button, tool_button

PLACEHOLDER_VOLUME = (95.0, 95.0, 115.0)  # the Tenth printer


def gui_defaults() -> SliceConfig:
    """SliceConfig defaults, with the printer's build volume on so packing works."""
    return SliceConfig(build_volume=PLACEHOLDER_VOLUME)


# (SliceConfig field, label, min, max, step, decimals, suffix, tooltip)
NUMBER_FIELDS = {
    "Spacing": [
        (
            "part_spacing",
            "Gap between parts",
            0,
            100,
            0.5,
            1,
            " mm",
            "Gap kept between packed parts and to the chamber walls.",
        ),
        (
            "hatch_distance",
            "Gap between laser lines",
            0.01,
            5,
            0.01,
            3,
            " mm",
            "Distance between fill lines. Keep it below the laser spot size so lines overlap.",
        ),
    ],
    "Slicing": [
        (
            "layer_thickness",
            "Layer thickness",
            0.01,
            5,
            0.01,
            4,
            " mm",
            "Height of one powder layer. Thinner layers give finer detail but more layers to print.",
        ),
        (
            "hatch_angle",
            "Hatch angle",
            -180,
            180,
            1,
            1,
            " °",
            "Fill direction on the first layer (PySLM convention: lines run at this angle + 90°).",
        ),
        (
            "hatch_angle_increment",
            "Rotation per layer",
            -180,
            180,
            1,
            1,
            " °",
            "Added to the fill direction on every layer, to spread heat and stress. 0 = fixed.",
        ),
    ],
    "Laser": [
        ("hatch_power", "Fill power", 0, 1000, 0.5, 2, " W", "Laser power while filling."),
        ("hatch_speed", "Fill speed", 1, 100000, 50, 0, " mm/s", "Scan speed while filling."),
        ("contour_power", "Outline power", 0, 1000, 0.5, 2, " W", "Laser power on part outlines."),
        ("contour_speed", "Outline speed", 1, 100000, 50, 0, " mm/s", "Scan speed on part outlines."),
        (
            "jump_speed",
            "Jump speed",
            1,
            100000,
            100,
            0,
            " mm/s",
            "Speed of laser-off moves between lines. Used for the time estimate.",
        ),
    ],
    "Placement": [
        (
            "scale",
            "Scale",
            0.001,
            10000,
            1,
            3,
            " ×",
            "Multiply every model by this. Use 25.4 for models drawn in inches.",
        ),
    ],
    "Calibration": [
        (
            "beam_offset",
            "Spot offset",
            0,
            2,
            0.01,
            4,
            " mm",
            "Moves outlines into the part by this much, so parts don't print fat. About half the laser spot. Features thinner than twice this disappear.",
        ),
        (
            "shrink_x",
            "Shrink fix X",
            -10,
            20,
            0.1,
            2,
            " %",
            "Prints this much bigger in X to make up for shrinking. Measure it on a test print.",
        ),
        (
            "shrink_y",
            "Shrink fix Y",
            -10,
            20,
            0.1,
            2,
            " %",
            "Prints this much bigger in Y to make up for shrinking. Measure it on a test print.",
        ),
        (
            "shrink_z",
            "Shrink fix Z",
            -10,
            20,
            0.1,
            2,
            " %",
            "Prints this much bigger in Z to make up for shrinking. Measure it on a test print.",
        ),
    ],
}


@dataclass(eq=False)
class PartInfo:
    """One model in the parts list, as loaded (unscaled, in the file's orientation),
    with what the user chose for it."""

    path: str
    report: MeshReport
    hull: np.ndarray | None = None  # convex hull vertices, for instant size and orientation
    edges: np.ndarray | None = None  # (E, 2, 3) outline edges for the preview
    rotation: Angles = NO_ROTATION
    mesh: trimesh.Trimesh | None = None  # repaired, on the plate: for laying the build out
    display: trimesh.Trimesh | None = None  # a lighter copy, for drawing
    settings: dict = field(default_factory=dict)  # its own values (config.PART_SETTINGS)
    spots: list[Spot] = field(default_factory=list)  # where each copy is on the plate
    body: int | None = None  # which solid body of the file, None = the whole file
    ticked: bool = True  # "Pack ticked" may move it
    tint: int = 0  # its pastel, in the list and on the plate
    warn: bool = False  # something about the model needs a look (see _refresh_row)

    @property
    def name(self) -> str:
        return part_name(self.path, self.body)

    def size(self, scale: float = 1.0) -> np.ndarray:
        """Size (x, y, z) in mm at this scale and orientation."""
        if self.hull is None:
            return np.asarray(self.report.size) * scale
        return extents(self.hull, self.rotation) * scale


class PartRow(QStyledItemDelegate):
    """Draws a parts row: a dot in the part's colour, then a tick, the name and the size."""

    TICK = 18

    def paint(self, p: QPainter, option, index) -> None:
        t = theme.current()
        info = index.siblingAtColumn(1).data(Qt.UserRole)
        if info is None:
            return
        r = QRectF(option.rect)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipRect(option.rect)
        if option.state & QStyle.State_Selected:  # one rounded bar behind the whole row
            left = 0 if index.column() == 0 else 30
            right = 0 if index.column() == 2 else 30
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["accent_soft"]))
            p.drawRoundedRect(r.adjusted(-left, 1, right, -1), 12, 12)
        if index.column() == 0:
            if info.warn:
                index.data(Qt.DecorationRole).paint(p, r.adjusted(8, 0, -2, 0).toRect())
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.pastel(info.tint)))
                p.drawRoundedRect(QRectF(r.center().x() - 4, r.center().y() - 7, 14, 14), 5, 5)
        elif index.column() == 1:
            self._paint_name(p, r, option, index, info, t)
        p.restore()

    def _paint_name(self, p, r, option, index, info, t) -> None:
        box = QRectF(r.left() + 8, r.center().y() - self.TICK / 2, self.TICK, self.TICK)
        p.setPen(Qt.NoPen if info.ticked else QPen(QColor(t["border_hi"]), 1.2))
        p.setBrush(QColor(t["fill"] if info.ticked else t["surface"]))
        p.drawRoundedRect(box, 6, 6)
        if info.ticked:
            theme.icon("check-mark", t["on_fill"]).paint(p, box.adjusted(3, 3, -3, -3).toRect())
        x = box.right() + 10
        icon = index.data(Qt.DecorationRole)
        if icon is not None and not icon.isNull():  # it has laser settings of its own
            icon.paint(p, QRectF(r.right() - 20, r.center().y() - 8, 16, 16).toRect())
            r = r.adjusted(0, 0, -22, 0)
        width = int(r.right() - x - 4)
        font = option.font
        fm = option.fontMetrics
        p.setFont(font)
        p.setPen(QColor(t["text"]))
        p.drawText(QRectF(x, r.top() + 6, width, 18), Qt.AlignVCenter, fm.elidedText(info.name, Qt.ElideRight, width))
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor(t["muted"]))
        size = index.siblingAtColumn(3).data() or ""
        p.drawText(QRectF(x, r.top() + 24, width, 16), Qt.AlignVCenter, size)

    def editorEvent(self, event, model, option, index) -> bool:
        """Click the tick, or press Space, to tick or untick."""
        if index.column() != 1:
            return False
        if event.type() == QEvent.MouseButtonRelease:
            hit = event.position().x() < option.rect.left() + self.TICK + 14
        else:
            hit = event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space
        if hit:
            now = index.siblingAtColumn(1).data(Qt.UserRole).ticked
            model.setData(index, Qt.Unchecked if now else Qt.Checked, Qt.CheckStateRole)
        return hit


class PartsPanel(Card):
    """The models to print, with a copy count and orientation each.

    Emits `changed` on any edit and `selection_changed` with the selected part.
    """

    changed = Signal()
    add_requested = Signal()
    selection_changed = Signal(object)  # PartInfo or None
    pack_requested = Signal(bool)  # True: only the ticked parts
    ticks_changed = Signal()

    def __init__(self, parent=None):
        super().__init__("Parts", collapsible=False, parent=parent)
        self.scale = 1.0
        col = self.body
        self.count = QLabel()
        self.count.setObjectName("hint")
        self.trailing.addWidget(self.count)
        self.add_button = tool_button("add", "Add", "Add STL, OBJ, PLY or 3MF models (⌘I)")
        self.add_button.clicked.connect(self.add_requested)
        self.trailing.addWidget(self.add_button)
        self.next_tint = 0
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["", "Model", "Copies", "Size (mm)"])
        head = self.table.horizontalHeader()
        head.hide()
        head.setMinimumSectionSize(20)
        head.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 28)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        head.setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 76)
        self.table.setColumnHidden(3, True)  # the size is drawn under the name
        self.table.setItemDelegate(PartRow(self.table))
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMinimumHeight(140)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.ClickFocus)
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setToolTip("Drop model files on the window or use Add")
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.itemSelectionChanged.connect(lambda: self.selection_changed.emit(self.selected()))
        col.addWidget(self.table)
        self.empty_hint = QLabel("Your parts will be listed here.")
        self.empty_hint.setObjectName("hint")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setMinimumHeight(96)
        col.addWidget(self.empty_hint)
        QShortcut(QKeySequence.Delete, self.table, self.remove_selected)
        QShortcut(QKeySequence(Qt.Key_Backspace), self.table, self.remove_selected)

        self.actions = QWidget()
        row = QHBoxLayout(self.actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.pack_all_button = soft_button(
            "arrange",
            "Pack all",
            "Find the tightest build for every part. Takes about 20 seconds, or up to 3 minutes with tightest packing on.",
            strong=True,
        )
        self.pack_ticked_button = soft_button(
            "check-mark",
            "Pack ticked",
            "Pack only the ticked parts, as tight as possible around the ones that stay put.",
        )
        self.remove_button = tool_button("trash", "", "Remove the selected part (Delete)")
        self.clear_button = tool_button("clear", "", "Remove all parts")
        self.pack_all_button.clicked.connect(lambda: self.pack_requested.emit(False))
        self.pack_ticked_button.clicked.connect(lambda: self.pack_requested.emit(True))
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(self.clear)
        for b in (self.pack_all_button, self.pack_ticked_button, self.remove_button, self.clear_button):
            row.addWidget(b)
        col.addWidget(self.actions)
        self.table.itemChanged.connect(self._ticked)
        self._update_count()

    def _ticked(self, item) -> None:
        if item.column() == 1 and item.data(Qt.UserRole) is not None:
            ticked = item.checkState() == Qt.Checked
            if ticked != item.data(Qt.UserRole).ticked:
                item.data(Qt.UserRole).ticked = ticked
                self.ticks_changed.emit()

    # --- rows ------------------------------------------------------------------

    def add_part(
        self,
        path: str,
        report: MeshReport,
        copies: int = 1,
        hull: np.ndarray | None = None,
        edges: np.ndarray | None = None,
        rotation: Angles = NO_ROTATION,
        **more,
    ) -> PartInfo:
        """Add a row; `more` are further PartInfo fields (mesh, display, settings, spots)."""
        info = PartInfo(path, report, hull, edges, tuple(rotation), **more)
        info.tint = self.next_tint
        self.next_tint += 1
        self._add_row(info, copies)
        self._update_count()
        if self.table.currentRow() < 0:
            self.table.selectRow(self.table.rowCount() - 1)
        self.changed.emit()
        return info

    def _add_row(self, info: PartInfo, copies: int) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        name = QTableWidgetItem(info.name)
        name.setData(Qt.UserRole, info)
        name.setFlags(name.flags() | Qt.ItemIsUserCheckable)
        name.setCheckState(Qt.Checked if info.ticked else Qt.Unchecked)
        self.table.setItem(r, 0, QTableWidgetItem())
        self.table.setItem(r, 1, name)
        spin = CountField()
        spin.setRange(1, 999)
        spin.setPrefix("× ")
        spin.setValue(copies)
        spin.setToolTip("How many copies of this model to pack into the build")
        spin.setAccessibleName(f"Copies of {info.name}")
        spin.valueChanged.connect(self._update_count)
        spin.valueChanged.connect(self.changed)
        cell = QTableWidgetItem()
        self.table.setItem(r, 2, cell)
        self.table.setCellWidget(r, 2, spin)
        self.table.setItem(r, 3, QTableWidgetItem())
        self._refresh_row(r)

    def rows(self) -> list[tuple[PartInfo, int]]:
        """Every row as (part, copies)."""
        return [(self.info(r), self.table.cellWidget(r, 2).value()) for r in range(self.table.rowCount())]

    def set_rows(self, rows: list[tuple[PartInfo, int]], selected: int = -1) -> None:
        """Replace every row (e.g. going back to an earlier state), without emitting `changed`."""
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for info, copies in rows:
            self._add_row(info, copies)
        self.table.blockSignals(False)
        self._update_count()
        if 0 <= selected < len(rows):
            self.table.selectRow(selected)
        self.selection_changed.emit(self.selected())

    def selected_row(self) -> int:
        rows = {i.row() for i in self.table.selectedIndexes()}
        return min(rows) if rows else -1

    def select_row(self, r: int) -> None:
        if 0 <= r < self.table.rowCount() and r != self.selected_row():
            self.table.selectRow(r)

    def info(self, r: int) -> PartInfo:
        return self.table.item(r, 1).data(Qt.UserRole)

    def selected(self) -> PartInfo | None:
        r = self.selected_row()
        return self.info(r) if r >= 0 else None

    def set_selected_rotation(self, rotation: Angles) -> None:
        r = self.selected_row()
        if r < 0:
            return
        self.info(r).rotation = tuple(rotation)
        self._refresh_row(r)
        self.changed.emit()

    def selected_settings_changed(self) -> None:
        """The selected part's own settings were edited (in its PartInfo)."""
        r = self.selected_row()
        if r >= 0:
            self._refresh_row(r)
            self.changed.emit()

    def set_scale(self, scale: float) -> None:
        self.scale = scale
        for r in range(self.table.rowCount()):
            self._refresh_row(r)

    def _refresh_row(self, r: int) -> None:
        info = self.info(r)
        path, report = info.path, info.report
        x, y, z = info.size(self.scale)
        self.table.item(r, 3).setText(f"{x:.1f} × {y:.1f} × {z:.1f}")
        notes = list(report.repairs) + list(report.warnings)
        largest = max(x, y, z)
        if largest < TINY_MM:
            notes.append(f"Only {largest:.3g} mm across at this scale - check the units (inches: scale 25.4).")
        elif largest > HUGE_MM:
            notes.append(f"{largest:.0f} mm across at this scale - check the units.")
        warn = bool(report.warnings) or largest < TINY_MM or largest > HUGE_MM
        t = theme.current()
        info.warn = warn
        icon = theme.icon("warning", t["warn"]) if warn else theme.icon("ok", t["ok"])
        status = self.table.item(r, 0)
        status.setIcon(icon)
        tip = "\n".join([path, *notes]) if notes else f"{path}\nNo problems found."
        status.setToolTip(tip)
        name = self.table.item(r, 1)
        if info.settings:
            tip += f"\nOwn settings: {describe_settings(info.settings)}"
        name.setIcon(theme.icon("laser", t["accent"]) if info.settings else QIcon())
        name.setToolTip(tip)

    def remove_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
        if rows:
            self._update_count()
            self.changed.emit()

    def clear(self) -> None:
        if self.table.rowCount():
            self.table.setRowCount(0)
            self.next_tint = 0
            self._update_count()
            self.changed.emit()

    def _update_count(self) -> None:
        n = sum(p.copies for p in self.parts())
        self.count.setText(f"{n} part{'s' if n != 1 else ''}" if n else "")
        self.table.setVisible(bool(n))
        self.actions.setVisible(bool(n))
        self.empty_hint.setVisible(not n)

    def restyle(self) -> None:
        super().restyle()
        if hasattr(self, "table"):
            for b in (
                self.add_button,
                self.remove_button,
                self.clear_button,
                self.pack_all_button,
                self.pack_ticked_button,
            ):
                b.setIcon(theme.icon(b.property("iconName")))
            for r in range(self.table.rowCount()):
                self._refresh_row(r)

    # --- what to print -----------------------------------------------------------

    def parts(self) -> list[ProjectPart]:
        return [
            ProjectPart(info.path, copies, info.rotation, dict(info.settings), list(info.spots[:copies]), info.body)
            for info, copies in self.rows()
        ]

    def jobs(self) -> list[str]:
        """Every part to print, a path repeated once per copy."""
        return [p.path for p in self.parts() for _ in range(p.copies)]


def field_row(label: str, widget: QWidget, tip: str = "") -> QHBoxLayout:
    """A setting: its name on the left, its value on the right."""
    row = QHBoxLayout()
    row.setSpacing(12)
    text = QLabel(label)
    text.setToolTip(tip)
    text.setBuddy(widget)
    widget.setFixedWidth(148)
    widget.setAccessibleName(label)
    row.addWidget(text, 1)
    row.addWidget(widget)
    return row


class SettingsPanel(QWidget):
    """Every SliceConfig setting, with tooltips. Emits `changed` on any edit."""

    changed = Signal()
    advanced_toggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._base = gui_defaults()
        self.spins: dict[str, QDoubleSpinBox] = {}
        self.cards: list[Card] = []
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        # what most people need: nothing to set, and a line saying what will happen
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        col.addWidget(self.summary)
        self.advanced_button = QCheckBox("Show advanced settings")
        self.advanced_button.setToolTip("Layers, laser, placement and calibration, for tuning a printer or a powder")
        col.addWidget(self.advanced_button)
        self.advanced = QWidget()
        inner = QVBoxLayout(self.advanced)
        inner.setContentsMargins(0, 6, 0, 0)
        inner.setSpacing(4)
        col.addWidget(self.advanced)
        self.advanced.hide()
        self.advanced_button.toggled.connect(self.advanced.setVisible)
        self.advanced_button.toggled.connect(self.advanced_toggled)
        self.changed.connect(self._summarise)
        for title, specs in NUMBER_FIELDS.items():
            group = Card(title, flat=True)
            self.cards.append(group)
            if title == "Laser":
                note = QLabel("placeholders")
                note.setObjectName("hint")
                note.setToolTip("Real values come once the laser is chosen")
                group.trailing.addWidget(note)
            for name, label, lo, hi, step, decimals, suffix, tip in specs:
                spin = NumberField()
                spin.setRange(lo, hi)
                spin.setSingleStep(step)
                spin.setDecimals(decimals)
                spin.setSuffix(suffix)
                spin.setToolTip(tip)
                spin.valueChanged.connect(self.changed)
                self.spins[name] = spin
                group.body.addLayout(field_row(label, spin, tip))
            if title == "Slicing":
                self.scan_order = ChoiceField()
                self.scan_order.addItems(SCAN_ORDERS)
                self.scan_order.setToolTip(
                    "Order of the fill lines. nearest: least laser-off travel (default). "
                    "meander: zig-zag across the layer. raster: all one direction."
                )
                self.scan_order.currentTextChanged.connect(self.changed)
                group.body.addLayout(field_row("Scan order", self.scan_order, self.scan_order.toolTip()))
            if title == "Spacing":
                self.tightest_pack = QCheckBox("Tightest packing (slower)")
                self.tightest_pack.setToolTip(
                    "Pack all and Pack ticked search for up to 3 minutes on a finer grid, instead of 20 seconds."
                )
                self.tightest_pack.toggled.connect(self.changed)
                group.body.addWidget(self.tightest_pack)
            if title == "Placement":
                self.allow_rotation = QCheckBox("Turn parts to fit more")
                self.allow_rotation.setToolTip("Let the packer turn parts about Z.")
                self.allow_rotation.toggled.connect(self.changed)
                group.body.addWidget(self.allow_rotation)
                self.tip_parts = QCheckBox("Tip parts over to fit more")
                self.tip_parts.setToolTip(
                    "Let Pack all and Pack ticked lay parts on any side. Switch it off when the way up matters for strength."
                )
                self.tip_parts.toggled.connect(self.changed)
                group.body.addWidget(self.tip_parts)
                self.use_volume = QCheckBox("Build volume (mm)")
                self.use_volume.setToolTip(
                    "Printable size of the machine. Needed to pack several parts; "
                    "95 x 95 x 115 mm is the Tenth printer."
                )
                self.use_volume.toggled.connect(self._volume_toggled)
                vol = QHBoxLayout()
                self.volume = []
                for axis in "XYZ":
                    spin = NumberField()
                    spin.setRange(1, 5000)
                    spin.setDecimals(0)
                    spin.setPrefix(f"{axis}  ")
                    spin.valueChanged.connect(self.changed)
                    self.volume.append(spin)
                    vol.addWidget(spin)
                group.body.addWidget(self.use_volume)
                group.body.addLayout(vol)
            inner.addWidget(group)
        reset = tool_button("clear", "Reset to defaults", "Put every setting back to its default")
        reset.setIcon(theme.icon("auto"))
        reset.setProperty("iconName", "auto")
        self.reset_button = reset
        reset.clicked.connect(lambda: self.set_config(gui_defaults()))
        inner.addWidget(reset, 0, Qt.AlignLeft)
        self.set_config(gui_defaults())

    def _summarise(self) -> None:
        now, standard = self.state(), gui_defaults()
        changed = sum(abs(s.value() - getattr(standard, k)) > 1e-9 for k, s in self.spins.items())
        volume = " × ".join(f"{v:g}" for v in now["volume"]) + " mm" if now["use_volume"] else "no size limit"
        lines = [
            f"{now['layer_thickness']:g} mm layers",
            f"Chamber {volume}",
            f"Parts {now['part_spacing']:g} mm apart, arranged for you",
        ]
        head = "Standard settings" if not changed else f"{changed} setting{'s' if changed > 1 else ''} changed by you"
        self.summary.setText(head + "\n\n" + "\n".join(lines))

    def restyle(self) -> None:
        for card in self.cards:
            card.restyle()
        self.reset_button.setIcon(theme.icon("auto"))

    def _volume_toggled(self, on: bool) -> None:
        for s in self.volume:
            s.setEnabled(on)
        self.changed.emit()

    def state(self) -> dict:
        """Every value as shown, for going back to it later (see set_state)."""
        return {
            **{k: s.value() for k, s in self.spins.items()},
            "scan_order": self.scan_order.currentText(),
            "allow_rotation": self.allow_rotation.isChecked(),
            "tip_parts": self.tip_parts.isChecked(),
            "tightest_pack": self.tightest_pack.isChecked(),
            "use_volume": self.use_volume.isChecked(),
            "volume": tuple(s.value() for s in self.volume),
        }

    def set_state(self, state: dict) -> None:
        self.blockSignals(True)
        try:
            for k, spin in self.spins.items():
                spin.setValue(state[k])
            self.scan_order.setCurrentText(state["scan_order"])
            self.allow_rotation.setChecked(state["allow_rotation"])
            self.tip_parts.setChecked(state["tip_parts"])
            self.tightest_pack.setChecked(state["tightest_pack"])
            self.use_volume.setChecked(state["use_volume"])
            for spin, v in zip(self.volume, state["volume"]):
                spin.setValue(v)
                spin.setEnabled(state["use_volume"])
        finally:
            self.blockSignals(False)
        self.changed.emit()

    def config(self) -> SliceConfig:
        """The settings as a SliceConfig. Raises ValueError if they don't make sense."""
        known = {f.name for f in fields(SliceConfig)}
        values = {k: s.value() for k, s in self.spins.items() if k in known}
        volume = tuple(s.value() for s in self.volume) if self.use_volume.isChecked() else None
        # start from the settings last loaded, so ones without a field here (units, contour counts,
        # export format) survive a save
        base = {f.name: getattr(self._base, f.name) for f in fields(SliceConfig)}
        return SliceConfig(
            **{
                **base,
                **values,
                "scan_order": self.scan_order.currentText(),
                "allow_rotation": self.allow_rotation.isChecked(),
                "tip_parts": self.tip_parts.isChecked(),
                "tightest_pack": self.tightest_pack.isChecked(),
                "build_volume": volume,
            }
        )

    def set_config(self, config: SliceConfig) -> None:
        self._base = config
        self.blockSignals(True)
        try:
            for name, spin in self.spins.items():
                spin.setValue(getattr(config, name))
            self.scan_order.setCurrentText(config.scan_order)
            self.allow_rotation.setChecked(config.allow_rotation)
            self.tip_parts.setChecked(config.tip_parts)
            self.tightest_pack.setChecked(config.tightest_pack)
            self.use_volume.setChecked(config.build_volume is not None)
            for spin, v in zip(self.volume, config.build_volume or PLACEHOLDER_VOLUME):
                spin.setValue(v)
            for s in self.volume:
                s.setEnabled(config.build_volume is not None)
        finally:
            self.blockSignals(False)
        self.changed.emit()
