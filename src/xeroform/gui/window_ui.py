"""How the XeroForm window is laid out: header, sidebar, viewer and menus."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .constants import DISPLAY_NAME
from .model_view import ModelView
from .orientation import OrientationPanel
from .panels import PartsPanel, SettingsPanel
from .part_settings import PartSettingsPanel
from .views import LayerView, StackView
from .widgets import Card, EmptyState, Segmented, StatTile, chip, tool_button


def _keep_space(widget) -> None:
    """Keep a widget's space when it is hidden, so the layout doesn't jump."""
    policy = widget.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    widget.setSizePolicy(policy)


class WindowLayoutMixin:
    """Builds the window's widgets; MainWindow supplies the behaviour they connect to."""

    # ===================================================================== layout

    def _build_header(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("header")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 12, 16, 4)
        row.setSpacing(6)
        self.logo = QLabel()
        self.logo.setAccessibleName(f"{DISPLAY_NAME} logo")
        row.addWidget(self.logo)
        row.addSpacing(4)
        wordmark = QLabel(DISPLAY_NAME)
        wordmark.setObjectName("wordmark")
        row.addWidget(wordmark)
        row.addSpacing(16)

        self.open_button = tool_button("open", "", "Open a project (⌘O)")
        self.open_button.setAccessibleName("Open")
        self.open_button.clicked.connect(lambda: self.open_project())
        self.save_button = tool_button("save", "", "Save the project (⌘S)")
        self.save_button.setAccessibleName("Save")
        self.save_button.clicked.connect(self.save_project)
        for b in (self.open_button, self.save_button):
            row.addWidget(b)
        self.undo_button = tool_button("undo", "", "Undo (⌘Z)")
        self.undo_button.setAccessibleName("Undo")
        self.undo_button.clicked.connect(self.undo)
        self.redo_button = tool_button("redo", "", "Redo (⇧⌘Z)")
        self.redo_button.setAccessibleName("Redo")
        self.redo_button.clicked.connect(self.redo)
        row.addWidget(self.undo_button)
        row.addWidget(self.redo_button)
        row.addStretch()

        # the project, in the middle
        pill = QWidget()
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(8)
        self.dirty_dot = QLabel("●")
        self.dirty_dot.setObjectName("dirtyDot")
        self.dirty_dot.setToolTip("Unsaved changes")
        self.title_label = QLabel("Untitled")
        self.title_label.setObjectName("pillTitle")
        self.subtitle_label = QLabel("not saved yet")
        self.subtitle_label.setObjectName("hint")
        pl.addWidget(self.dirty_dot)
        pl.addWidget(self.title_label)
        pl.addWidget(self.subtitle_label)
        row.addWidget(pill)
        row.addStretch()

        self.update_button = tool_button("update", "Update available", "A newer Tenth Slicer is out: how to update")
        self.update_button.setObjectName("updatePill")
        self.update_button.clicked.connect(self.show_update)
        self.update_button.hide()
        row.addWidget(self.update_button)
        self.theme_button = tool_button("moon", "", "Theme: switch between dark, light and system")
        self.theme_button.clicked.connect(self._cycle_theme)
        row.addWidget(self.theme_button)
        row.addSpacing(4)
        self.export_button = QPushButton("Export")
        self.export_button.setToolTip("Write a print job for the printer (⌘E)")
        self.export_button.clicked.connect(self.export_job)
        row.addWidget(self.export_button)
        row.addSpacing(4)
        self.slice_button = QPushButton("Slice")
        self.slice_button.setObjectName("primary")
        self.slice_button.setToolTip("Slice all parts (⌘R)")
        self.slice_button.setMinimumWidth(112)
        self.slice_button.clicked.connect(self.start_slicing)
        row.addWidget(self.slice_button)
        return bar

    def _build_sidebar(self) -> QWidget:
        self.parts = PartsPanel()
        self.orientation = OrientationPanel()
        self.part_settings = PartSettingsPanel()
        self.settings = SettingsPanel()
        self.inspector = Segmented([("Selected part", ""), ("Build settings", "")])
        self._themed += [self.parts, self.orientation, self.part_settings, self.settings, self.inspector]

        # below the parts: what belongs to the selected one, or to the whole build
        card = QFrame()
        card.setObjectName("card")
        col = QVBoxLayout(card)
        col.setContentsMargins(16, 14, 8, 8)
        col.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 8, 0)
        head.addWidget(self.inspector)
        col.addLayout(head)
        pages = QStackedWidget()
        for panels in ((self.orientation, self.part_settings), (self.settings,)):
            inner = QWidget()
            page = QVBoxLayout(inner)
            page.setContentsMargins(0, 0, 8, 0)
            page.setSpacing(8)
            for panel in panels:
                page.addWidget(panel)
            page.addStretch()
            scroll = QScrollArea()
            scroll.setWidget(inner)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            pages.addWidget(scroll)
        self.inspector.changed.connect(pages.setCurrentIndex)
        col.addWidget(pages, 1)

        side = QWidget()
        side.setMinimumWidth(372)
        side.setMaximumWidth(520)
        outer = QVBoxLayout(side)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        outer.addWidget(self.parts, 2)
        outer.addWidget(card, 3)

        self.progress_card = QFrame()
        self.progress_card.setObjectName("card")
        pc = QVBoxLayout(self.progress_card)
        pc.setContentsMargins(16, 10, 10, 14)
        top = QHBoxLayout()
        self.stage = QLabel("Working…")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.cancel)
        top.addWidget(self.stage, 1)
        top.addWidget(self.cancel_button)
        pc.addLayout(top)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        pc.addWidget(self.progress)
        self.progress_card.hide()
        outer.addWidget(self.progress_card)
        return side

    def _build_main(self) -> QWidget:
        w = QWidget()
        col = QVBoxLayout(w)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        self.banner = QFrame()
        self.banner.setObjectName("banner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 8, 8, 8)
        self.banner_icon = QLabel()
        text = QLabel("Parts or settings changed since this slice. The view is out of date and can't be exported.")
        text.setWordWrap(True)
        again = QPushButton("Slice again")
        again.setObjectName("primary")
        again.clicked.connect(self.start_slicing)
        bl.addWidget(self.banner_icon)
        bl.addWidget(text, 1)
        bl.addWidget(again)
        self.banner.hide()
        col.addWidget(self.banner)

        viewer = QFrame()
        viewer.setObjectName("card")
        vc = QVBoxLayout(viewer)
        vc.setContentsMargins(14, 14, 14, 12)
        vc.setSpacing(8)

        top = QHBoxLayout()
        self.view_switch = Segmented([("Plate", "cube"), ("Layers", "slice"), ("3D", "perspective")])
        self.view_switch.changed.connect(self._view_changed)
        self._themed.append(self.view_switch)
        self.view_switch.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        top.addWidget(self.view_switch)
        # the tools for the view shown: the plate's, the layers' view options, or none
        self.toolbar = QStackedWidget()
        plate_tools, layer_tools = QWidget(), QWidget()
        pt, lt = QHBoxLayout(plate_tools), QHBoxLayout(layer_tools)
        for row in (pt, lt):
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch()
        self.perspective_button = tool_button("perspective", "", "Look at the plate from an angle")
        self.perspective_button.setAccessibleName("Angled view")
        self.perspective_button.clicked.connect(lambda: self.model_view.reset_view())
        self.top_button = tool_button("top-view", "", "Look straight down on the plate")
        self.top_button.setAccessibleName("Top view")
        self.top_button.clicked.connect(lambda: self.model_view.top_view())
        self.plate_controls = [self.perspective_button, self.top_button]
        for b in self.plate_controls:
            pt.addWidget(b)
        self.chips = {}
        for text, name, on, tip in [
            ("Outlines", "show_contours", True, "Part outlines (holes in blue)"),
            ("Hatches", "show_hatches", True, "Fill lines"),
            ("Travel", "show_travel", False, "Laser-off moves between lines"),
            ("Scan order", "scan_order", False, "Colour the fill from first (yellow) to last (purple)"),
            ("Thermal", "show_thermal", False, "Qualitative 2D energy/temperature estimate (not hardware-validated)"),
            ("Grid", "show_grid", True, "mm grid"),
        ]:
            c = chip(text, on, tip)
            c.toggled.connect(lambda checked, n=name: self._set_view_option(n, checked))
            self.chips[name] = c
            lt.addWidget(c)
        for page in (plate_tools, layer_tools, QWidget()):
            self.toolbar.addWidget(page)
        top.addWidget(self.toolbar, 1)
        self.fit_button = tool_button("fit", "", "Fit the view (⌘0)")
        self.fit_button.setAccessibleName("Fit the view")
        self.fit_button.clicked.connect(self._fit_views)
        top.addWidget(self.fit_button)
        vc.addLayout(top)

        # views + the vertical layer slider, or an empty state before the first slice
        self.pages = QStackedWidget()
        self.empty = EmptyState("drop", "Drop models here", "STL, OBJ, PLY or 3MF. Or open a project.", "Add models")
        self.empty.button.clicked.connect(self.add_models_dialog)
        self._themed.append(self.empty)
        self.pages.addWidget(self.empty)

        stage = QWidget()
        sl = QHBoxLayout(stage)
        sl.setContentsMargins(0, 0, 0, 0)
        self.views = QStackedWidget()
        self.model_view = ModelView()
        self.view = LayerView()
        self.stack_view = StackView()
        self._themed.append(self.model_view)
        for v, name in (
            (self.model_view, "Parts on the plate"),
            (self.view, "Layer view"),
            (self.stack_view, "3D layer stack"),
        ):
            v.setAccessibleName(name)
            self.views.addWidget(v)
        sl.addWidget(self.views, 1)
        rail = QVBoxLayout()
        rail.setSpacing(4)
        self.top_z = QLabel()
        self.top_z.setObjectName("hint")
        self.top_z.setAlignment(Qt.AlignHCenter)
        self.slider = QSlider(Qt.Vertical)
        self.slider.setAccessibleName("Layer")
        self.slider.setToolTip("Layer · ← → step · PgUp/PgDn ±10 · Home/End · Space plays the laser")
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self._layer_changed)
        self.bottom_z = QLabel()
        self.bottom_z.setObjectName("hint")
        self.bottom_z.setAlignment(Qt.AlignHCenter)
        rail.addWidget(self.top_z)
        rail.addWidget(self.slider, 1, Qt.AlignHCenter)
        rail.addWidget(self.bottom_z)
        for part in (self.top_z, self.slider, self.bottom_z):
            _keep_space(part)
        sl.addLayout(rail)
        self.pages.addWidget(stage)
        vc.addWidget(self.pages, 1)

        bottom = QHBoxLayout()
        self.scan_button = tool_button("laser", "Play laser", "Animate the laser tracing this layer")
        self.scan_button.clicked.connect(self._toggle_scan)
        self.flip_button = tool_button("film", "Play layers", "Play through the layers like a flip-book")
        self.flip_button.clicked.connect(self._toggle_flipbook)
        self.view.playback_changed.connect(self._scan_state)
        bottom.addWidget(self.scan_button)
        bottom.addWidget(self.flip_button)
        bottom.addSpacing(8)
        self.layer_info = QLabel("No slice yet.")
        self.layer_info.setObjectName("muted")
        self.layer_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bottom.addWidget(self.layer_info, 1)
        vc.addLayout(bottom)
        col.addWidget(viewer, 1)

        self.stats = QWidget()  # the numbers of the last slice
        tiles = QHBoxLayout(self.stats)
        tiles.setContentsMargins(6, 4, 6, 0)
        tiles.setSpacing(12)
        self.tiles = {}
        for key, label in [
            ("layers", "Layers"),
            ("height", "Build height"),
            ("time", "Laser time"),
            ("parts", "Parts"),
            ("density", "Packing"),
            ("energy", "Energy density"),
            ("peak_temp", "Peak energy"),
        ]:
            tile = StatTile(label)
            self.tiles[key] = tile
            tiles.addWidget(tile)
        vc.addWidget(self.stats)

        self.details = Card("Details")
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setPlaceholderText("The slicing report appears here.")
        self.report.setMinimumHeight(110)
        self.report.setMaximumHeight(170)
        self.details.body.addWidget(self.report)
        self.details.header.setChecked(False)
        self.report.textChanged.connect(lambda: self.details.setVisible(bool(self.report.toPlainText())))
        self.details.hide()
        self._themed.append(self.details)
        col.addWidget(self.details)

        # keyboard: step through layers while the viewer has focus
        for keys, step in [
            ((Qt.Key_Right, Qt.Key_Up), 1),
            ((Qt.Key_Left, Qt.Key_Down), -1),
            ((Qt.Key_PageUp,), 10),
            ((Qt.Key_PageDown,), -10),
        ]:
            for key in keys:
                QShortcut(
                    QKeySequence(key), viewer, lambda s=step: self._step(s), context=Qt.WidgetWithChildrenShortcut
                )
        QShortcut(QKeySequence(Qt.Key_Home), viewer, lambda: self._goto(0), context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence(Qt.Key_End), viewer, lambda: self._goto(10**9), context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence(Qt.Key_Space), viewer, self._toggle_scan, context=Qt.WidgetWithChildrenShortcut)
        return w

    def _build_menus(self) -> None:
        def action(text, slot, shortcut=None):
            a = QAction(text, self)
            if shortcut is not None:
                a.setShortcut(shortcut)
            a.triggered.connect(slot)
            self.addAction(a)  # shortcuts work with the menu bar hidden too
            return a

        self.act_new = action("&New Project", self.new_project, QKeySequence.New)
        self.act_open = action("&Open Project…", lambda: self.open_project(), QKeySequence.Open)
        self.act_save = action("&Save Project", self.save_project, QKeySequence.Save)
        self.act_save_as = action("Save Project &As…", self.save_project_as, QKeySequence.SaveAs)
        self.act_add = action("&Add Models…", self.add_models_dialog, QKeySequence("Ctrl+I"))
        self.act_undo = action("&Undo", self.undo, QKeySequence.Undo)
        self.act_redo = action("&Redo", self.redo, QKeySequence.Redo)
        self.act_slice = action("S&lice", self.start_slicing, QKeySequence("Ctrl+R"))
        self.act_arrange = action("&Arrange Parts", lambda: self.arrange(), QKeySequence("Ctrl+Shift+A"))
        self.act_export_job = action("&Export Print Job…", self.export_job, QKeySequence("Ctrl+E"))
        self.act_export = action("Export &Laser Paths (.cli)…", self.export_cli, QKeySequence("Ctrl+Shift+E"))
        self.act_preview = action("Export &Preview (.html)…", self.export_preview)
        self.act_quit = action("&Quit", self.close, QKeySequence.Quit)
        self.act_fit = action("&Fit View", self._fit_views, QKeySequence("Ctrl+0"))
        self.act_about = action(f"&About {DISPLAY_NAME}", self.about)
        self.act_log = action("Show &Log File", self.show_log)
        self.act_check_updates = action("Check for &Updates…", lambda: self.check_for_updates(by_hand=True))
        self.act_auto_updates = action("Check for Updates &Automatically", self._auto_updates_toggled)
        self.act_auto_updates.setCheckable(True)

        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        file_menu.addActions([self.act_new, self.act_open])
        self.recent_menu = file_menu.addMenu("Open &Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        file_menu.addActions([self.act_save, self.act_save_as])
        file_menu.addSeparator()
        file_menu.addAction(self.act_add)
        file_menu.addSeparator()
        file_menu.addActions([self.act_export_job, self.act_export, self.act_preview])
        file_menu.addSeparator()
        file_menu.addAction(self.act_quit)
        edit_menu = bar.addMenu("&Edit")
        edit_menu.addActions([self.act_undo, self.act_redo])
        bar.addMenu("&Build").addActions([self.act_arrange, self.act_slice])
        view_menu = bar.addMenu("&View")
        view_menu.addAction(self.act_fit)
        theme_menu = view_menu.addMenu("&Theme")
        for mode in theme.MODES:
            theme_menu.addAction(mode.capitalize(), lambda m=mode: self.set_theme(m))
        help_menu = bar.addMenu("&Help")
        help_menu.addActions([self.act_about, self.act_log])
        help_menu.addSeparator()
        for a in (self.act_check_updates, self.act_auto_updates):
            a.setVisible(False)  # they look for XeroForm releases, which would replace this version
        help_menu.addActions([self.act_check_updates, self.act_auto_updates])
