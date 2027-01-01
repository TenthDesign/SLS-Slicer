"""GUI tests, run headless. Skipped when PySide6 isn't installed."""

import os

import numpy as np
import pytest
import trimesh

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QEventLoop, QMimeData, QPointF, QSettings, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from xeroform.gui.panels import gui_defaults  # noqa: E402
from xeroform.gui.window import MainWindow  # noqa: E402
from xeroform.project import Project  # noqa: E402


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path_factory.mktemp("settings")))
    app.setOrganizationName("xeroform-tests")
    app.setApplicationName("xeroform-tests")
    return app


@pytest.fixture
def window(app, monkeypatch):
    QSettings().clear()
    # never block on a modal dialog in tests
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Discard)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    w = MainWindow()
    yield w
    w.dirty = False
    w.close()
    w.deleteLater()
    QtWidgets.QApplication.processEvents()


@pytest.fixture
def models(tmp_path):
    cube, ring = tmp_path / "cube.stl", tmp_path / "ring.stl"
    trimesh.creation.box(extents=[20, 20, 20]).export(str(cube))
    trimesh.creation.annulus(r_min=4, r_max=10, height=10).export(str(ring))
    return str(cube), str(ring)


def wait(task):
    if task is None:
        return
    loop = QEventLoop()
    task.finished.connect(loop.quit)
    QTimer.singleShot(60000, loop.quit)  # never hang the suite
    if task.isRunning():
        loop.exec()
    for _ in range(3):
        QtWidgets.QApplication.processEvents()


def sliced(window, models, copies=(1, 1)):
    wait(window.add_models(list(models), list(copies)))
    window.settings.spins["layer_thickness"].setValue(1)
    wait(window.start_slicing())


def test_defaults(window):
    assert window.settings.config() == gui_defaults()
    assert window.windowTitle() == "Untitled[*] — Tenth Slicer" and not window.isWindowModified()
    assert window.dirty_dot.isHidden()
    assert not window.act_export.isEnabled()


def test_add_parts_in_background(window, models):
    wait(window.add_models(list(models), [1, 3]))
    assert window.parts.jobs() == [models[0], models[1], models[1], models[1]]
    assert window.parts.table.item(0, 3).text() == "20.0 × 20.0 × 20.0"
    assert window.isWindowModified()
    window.settings.spins["scale"].setValue(2)
    assert window.parts.table.item(0, 3).text() == "40.0 × 40.0 × 40.0"
    window.parts.table.selectRow(0)
    window.parts.remove_selected()
    assert window.parts.jobs() == [models[1]] * 3


def test_bad_model_is_reported_not_added(window, tmp_path, monkeypatch):
    bad = tmp_path / "bad.stl"
    bad.write_bytes(b"not a mesh")
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[2]))
    wait(window.add_models([str(bad)]))
    assert window.parts.table.rowCount() == 0 and "no triangles" in shown[0]


def test_slice_view_layout_and_export(window, models, tmp_path, monkeypatch):
    sliced(window, models)
    assert "Build: 2 parts packed" in window.report.toPlainText()
    assert window.slider.maximum() == len(window.result.layers) - 1 == 19
    window.view.setFocus()
    QtWidgets.QApplication.processEvents()
    window.slider.setValue(5)
    # cube: outer + inner contour pass; ring: the same around its outside and its hole
    assert window.layer_info.text().startswith("Layer 6 of 20 · z 6.000 mm · 6 contours (2 around holes)")
    window._step(10)
    assert window.slider.value() == 15
    window._goto(10**9)
    assert window.slider.value() == 19

    for name in ("show_travel", "scan_order"):
        window.view.set_option(name, True)
    assert not window.view.grab().isNull()

    out = tmp_path / "gui.cli"
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (str(out), ""))
    assert window.act_export.isEnabled()
    window.export_cli()
    assert out.read_text(encoding="utf-8").count("$$LAYER/") == 20


def test_thermal_overlay_updates_layer_info_and_renders(window, models):
    sliced(window, models)
    window.slider.setValue(5)
    assert "est. peak" not in window.layer_info.text()
    window.chips["show_thermal"].setChecked(True)
    assert "est. peak" in window.layer_info.text()
    assert window.layer_info.toolTip().startswith("Estimate only")
    assert window.tiles["peak_temp"].value.text().startswith("~")
    assert "Thermal estimate (qualitative, not hardware-validated):" in window.report.toPlainText()
    assert not window.view.grab().isNull()
    # empty layers stay quiet and don't show fake hotspots
    tmap = window.view.thermal_map(5)
    assert tmap is not None and tmap.total_energy_j > 0


def test_changes_after_slicing_make_it_stale(window, models):
    sliced(window, models)
    assert not window.stale and window.banner.isHidden()
    window.settings.spins["hatch_distance"].setValue(0.5)
    assert window.stale and not window.banner.isHidden() and not window.act_export.isEnabled()
    wait(window.start_slicing())
    assert not window.stale and window.banner.isHidden() and window.act_export.isEnabled()
    window.parts.table.cellWidget(0, 2).setValue(2)  # copies count too
    assert window.stale


def test_edits_during_slicing_leave_result_stale(window, models, monkeypatch):
    from threading import Event

    import xeroform.gui.window as win

    wait(window.add_models([models[0]]))
    window.settings.spins["layer_thickness"].setValue(1)
    original = win.slice_project
    started, resume = Event(), Event()

    def delayed_slice(*args):
        started.set()
        if not resume.wait(30):
            raise RuntimeError("Timed out waiting to resume slicing")
        return original(*args)

    monkeypatch.setattr(win, "slice_project", delayed_slice)
    task = window.start_slicing()
    try:
        assert started.wait(10)
        window.settings.spins["hatch_distance"].setValue(0.5)
    finally:
        resume.set()
        wait(task)

    assert window.result is not None and window.stale
    assert not window.act_export.isEnabled() and not window.act_export_job.isEnabled()
    wait(window.start_slicing())
    assert not window.stale and window.act_export.isEnabled()


def test_project_save_and_open(window, models, tmp_path, monkeypatch):
    wait(window.add_models(list(models), [2, 1]))
    window.settings.spins["layer_thickness"].setValue(0.25)
    path = str(tmp_path / "job.xeroform")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (path[: -len(".xeroform")], ""))
    assert window.save_project()  # adds the extension
    assert os.path.exists(path) and not window.isWindowModified()
    assert window.windowTitle() == "job[*] — Tenth Slicer" and window.title_label.text() == "job"

    window.new_project()
    assert window.parts.table.rowCount() == 0 and window.settings.config() == gui_defaults()
    wait(window.open_project(path))
    assert window.parts.jobs() == [models[0], models[0], models[1]]
    assert window.settings.spins["layer_thickness"].value() == 0.25
    assert not window.isWindowModified() and window._recent()[0] == os.path.abspath(path)


def test_open_project_with_missing_model(window, models, tmp_path):
    from xeroform.project import Project, ProjectPart

    path = str(tmp_path / "p.xeroform")
    Project([ProjectPart(models[0]), ProjectPart(str(tmp_path / "gone.stl"))]).save(path)
    wait(window.open_project(path))
    assert window.parts.jobs() == [models[0]] and window.isWindowModified()


def test_unsaved_changes_prompt(window, models, monkeypatch):
    wait(window.add_models([models[0]]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Cancel)
    window.new_project()
    assert window.parts.table.rowCount() == 1  # cancelled: nothing lost


def test_drop_models(window, models):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(m) for m in models])
    window.dropEvent(QDropEvent(QPointF(10, 10), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
    wait(next(iter(window.tasks), None))
    assert window.parts.table.rowCount() == 2


def test_settings_remembered(app, window):
    window.settings.spins["hatch_speed"].setValue(777)
    window.dirty = False
    window.close()
    again = MainWindow()
    assert again.settings.spins["hatch_speed"].value() == 777
    again.close()


def test_cancel(window, tmp_path):
    sphere = tmp_path / "sphere.stl"
    trimesh.creation.icosphere(subdivisions=4, radius=40).export(str(sphere))
    wait(window.add_models([str(sphere)]))
    window.settings.spins["layer_thickness"].setValue(0.05)
    task = window.start_slicing()
    window.cancel()
    wait(task)
    assert window.result is None and "cancelled" in window.report.toPlainText()
    assert window.slice_button.isEnabled()


def test_error_is_shown(window, models):
    wait(window.add_models(list(models)))
    window.settings.use_volume.setChecked(False)  # several parts need a build volume
    wait(window.start_slicing())
    assert window.report.toPlainText().startswith("Slicing failed:")
    assert "--build-volume" in window.report.toPlainText()


def test_unexpected_error_shows_details(window, models, monkeypatch):
    import xeroform.gui.window as win

    monkeypatch.setattr(win, "slice_project", lambda *a, **k: 1 / 0)
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.detailedText()))
    wait(window.add_models([models[0]]))
    wait(window.start_slicing())
    assert "Unexpected error" in window.report.toPlainText()
    assert "ZeroDivisionError" in shown[0]


# --- look & feel, new views ---------------------------------------------------


def test_theme_switching(window):
    from xeroform.gui import theme

    assert theme.mode() == "light"  # soft pastels first
    window.set_theme("dark")
    assert theme.current()["bg"] == theme.DARK["bg"]
    window.set_theme("light")
    assert theme.current()["bg"] == theme.LIGHT["bg"] and QSettings().value("theme") == "light"
    assert QtWidgets.QApplication.instance().palette().window().color().name() == theme.LIGHT["bg"]
    assert "#ffffff" not in theme.LIGHT.values()  # soft greys, never white
    window._cycle_theme()  # light -> system
    assert theme.mode() == "system"
    window.set_theme("light")


def test_an_old_dark_setting_gives_way_to_the_new_look_once(window):
    from xeroform.gui import theme

    QSettings().remove("look")
    QSettings().setValue("theme", "dark")
    first = MainWindow()
    assert theme.mode() == "light"
    first.set_theme("dark")
    second = MainWindow()  # chosen since: kept
    assert theme.mode() == "dark"
    second.set_theme("light")


def test_empty_states(window, models):
    assert window.pages.currentIndex() == 0 and window.empty.title.text() == "Drop models here"
    assert window.parts.table.isHidden() and not window.parts.empty_hint.isHidden()
    wait(window.add_models([models[0]]))
    assert window.pages.currentIndex() == 1 and window.views.currentWidget() is window.model_view
    assert window.parts.empty_hint.isHidden()
    window.settings.spins["layer_thickness"].setValue(1)
    wait(window.start_slicing())
    assert window.views.currentWidget() is window.view  # the layers, once sliced


def test_stat_tiles(window, models):
    sliced(window, models, copies=(2, 1))
    tiles = {k: t.value.text() for k, t in window.tiles.items()}
    assert tiles["layers"] == "20" and tiles["parts"] == "3" and tiles["height"] == "20.0 mm"
    assert tiles["density"].endswith("%") and tiles["energy"] == "0.050 J/mm²"
    window.new_project()
    assert window.tiles["layers"].value.text() == "–"


def test_3d_stack_view(window, models):
    sliced(window, models)
    window.view_switch.set_index(2)
    assert window.views.currentWidget() is window.stack_view
    assert len(window.stack_view.layers) == 20
    window.slider.setValue(7)
    assert window.stack_view.index == 7
    yaw = window.stack_view.yaw
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent

    sv = window.stack_view
    for kind, x in [(QEvent.MouseButtonPress, 100), (QEvent.MouseMove, 160), (QEvent.MouseButtonRelease, 160)]:
        ev = QMouseEvent(kind, QPointF(x, 100), QPointF(x, 100), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        {
            QEvent.MouseButtonPress: sv.mousePressEvent,
            QEvent.MouseMove: sv.mouseMoveEvent,
            QEvent.MouseButtonRelease: sv.mouseReleaseEvent,
        }[kind](ev)
    assert sv.yaw != yaw  # orbited
    assert not sv.grab().isNull()
    window.view_switch.set_index(0)
    assert window.slider.isHidden()  # layers don't apply to the plate


def test_laser_playback(window, models):
    sliced(window, models)
    window._toggle_scan()
    assert window.view.playing() and window.scan_button.text() == "Stop laser"
    loop = QEventLoop()
    QTimer.singleShot(300, loop.quit)
    loop.exec()
    assert 0 < window.view._reveal < 1
    assert not window.view.grab().isNull()  # draws the partial layer and the spot
    window._toggle_scan()
    assert not window.view.playing() and window.scan_button.text() == "Play laser"


def test_flipbook(window, models):
    sliced(window, models)
    window._toggle_flipbook()
    assert window.flipbook.isActive() and window.flip_button.text() == "Pause layers"
    loop = QEventLoop()
    QTimer.singleShot(250, loop.quit)
    loop.exec()
    assert window.slider.value() > 0
    window._toggle_flipbook()
    assert not window.flipbook.isActive()
    window._goto(10**9)
    window._toggle_flipbook()  # from the top, it starts over
    assert window.slider.value() <= 1
    window._stop_playback()


def test_toast(window):
    from xeroform.gui.widgets import Toast

    window.toast("Hello")
    toasts = window.centralWidget().findChildren(Toast)
    assert toasts and not toasts[-1].isHidden()  # (test windows are never on screen)


def test_theme_images_live_in_a_private_folder(app):
    import stat
    from xeroform.gui import theme

    path = theme._icon_file("check-mark", "#ffffff")
    folder = os.path.dirname(path)
    assert os.path.isfile(path) and os.path.normpath(folder) == os.path.normpath(theme._private_dir())
    assert os.path.basename(folder).startswith("xeroform-theme-")
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
        assert os.stat(folder).st_uid == os.getuid()


def test_garbage_is_collected_on_the_gui_thread_only(window):
    """The cycle collector must never free Qt objects on a worker thread (it crashes)."""
    import gc
    from xeroform.gui.tasks import _MainThreadGC

    app = QtWidgets.QApplication.instance()
    assert not gc.isenabled() and len(app.findChildren(_MainThreadGC)) == 1
    MainWindow().deleteLater()  # a second window doesn't install a second collector
    assert len(app.findChildren(_MainThreadGC)) == 1


def test_every_button_has_a_name_for_screen_readers(window):
    """Icon-only buttons (theme, fit) must still be announced by screen readers."""
    buttons = window.findChildren(QtWidgets.QAbstractButton)
    nameless = [b for b in buttons if b.isVisibleTo(window) and not (b.text() or b.accessibleName())]
    assert not nameless, [b.objectName() or b.toolTip() for b in nameless]


def test_about_mentions_the_license(window, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "about", lambda parent, title, text: shown.append(text))
    window.about()
    assert "MIT License" in shown[0] and "THIRD_PARTY_NOTICES" in shown[0]


# --- orientation ------------------------------------------------------------


@pytest.fixture
def tall_model(tmp_path):
    path = tmp_path / "tall.stl"
    trimesh.creation.box(extents=[10, 20, 60]).export(str(path))
    return str(path)


def test_orientation_card_follows_selection(window, tall_model, models):
    assert window.orientation.part is None and not window.orientation.placeholder.isHidden()
    wait(window.add_models([tall_model, models[0]]))
    assert window.orientation.part.path == tall_model  # the first part is selected
    assert "60.0 mm tall" in window.orientation.info.text()
    window.parts.table.selectRow(1)
    assert window.orientation.part.path == models[0]
    assert not window.orientation.preview.grab().isNull()


def test_lowest_height_lays_the_part_down(window, tall_model):
    wait(window.add_models([tall_model]))
    window.settings.spins["layer_thickness"].setValue(1)
    window.orientation._lowest()
    assert window.parts.table.item(0, 3).text() == "60.0 × 20.0 × 10.0"
    assert "10 layers at 1 mm" in window.orientation.info.text()
    wait(window.start_slicing())
    assert len(window.result.layers) == 10  # sliced lying down
    window.orientation._turn("x")
    assert window.stale  # turning a part after slicing makes the slice out of date


def test_lay_flat_steps_and_reset(window, tall_model):
    wait(window.add_models([tall_model]))
    window.orientation._lay_flat()
    assert "resting on face 1 of 6" in window.orientation.info.text()
    window.orientation._lay_flat()
    window.orientation._lay_flat()
    assert "resting on face 3 of 6" in window.orientation.info.text()
    window.orientation.reset_button.click()
    assert window.parts.info(0).rotation == (0.0, 0.0, 0.0)


def test_angle_boxes_set_the_rotation(window, tall_model):
    wait(window.add_models([tall_model]))
    window.orientation.spins[0].setValue(90)
    assert window.parts.info(0).rotation == (90.0, 0.0, 0.0)
    assert window.parts.table.item(0, 3).text() == "10.0 × 60.0 × 20.0"


def test_project_keeps_orientation(window, tall_model, tmp_path, monkeypatch):
    wait(window.add_models([tall_model]))
    window.orientation._lowest()
    path = str(tmp_path / "o.xeroform")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (path, ""))
    assert window.save_project()
    window.new_project()
    wait(window.open_project(path))
    assert window.parts.table.item(0, 3).text() == "60.0 × 20.0 × 10.0"


# --- the plate ----------------------------------------------------------------


def settle(window):
    """Wait until the parts are laid out (the debounce timer and any arranging)."""
    for _ in range(400):
        QtWidgets.QApplication.processEvents()
        if not window.layout_timer.isActive() and not window.busy():
            break
        loop = QEventLoop()
        QTimer.singleShot(15, loop.quit)
        loop.exec()
    for _ in range(3):
        QtWidgets.QApplication.processEvents()


def mouse(view, kind, pos, button=Qt.LeftButton):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent

    buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else button
    ev = QMouseEvent(kind, QPointF(*pos), QPointF(*pos), button, buttons, Qt.NoModifier)
    {
        QEvent.MouseButtonPress: view.mousePressEvent,
        QEvent.MouseMove: view.mouseMoveEvent,
        QEvent.MouseButtonRelease: view.mouseReleaseEvent,
    }[kind](ev)


def screen_point(view, row, copy=0, normal=None):
    """Where on screen a part (or one of its faces facing `normal`) is drawn."""
    import numpy as np

    view.resize(900, 600)
    view.grab()  # paint, so the view knows what is where
    screen, owners, faces, _ = view._frame
    for k in range(len(owners) - 1, -1, -1):  # nearest first
        item = view.items[owners[k]]
        if (item.row, item.copy) != (row, copy):
            continue
        if normal is not None and np.dot(item.file_normals[faces[k]], normal) < 0.99:
            continue
        a, b, c = screen[k]
        centre = (a + b + c) / 3
        if view._hit(QPointF(*centre)) is not None and view._hit(QPointF(*centre))[0] is item:
            return tuple(centre)
    raise AssertionError("part not on screen")


def test_parts_are_packed_onto_the_plate(window, models):
    wait(window.add_models(list(models), [1, 2]))
    settle(window)
    rows = window.parts.rows()
    assert [len(info.spots) for info, _ in rows] == [1, 2]
    assert len(window.model_view.items) == 3 and window.plate_problems == []
    assert window.layer_info.text().startswith("3 parts on the plate")
    assert not window.model_view.grab().isNull()
    window.model_view.top_view()
    assert not window.model_view.grab().isNull()
    window.parts.table.cellWidget(1, 2).setValue(1)  # fewer copies: the plate follows
    settle(window)
    assert len(window.model_view.items) == 2


def test_drag_a_part_then_undo(window, models):
    from PySide6.QtCore import QEvent

    wait(window.add_models(list(models)))
    settle(window)
    view = window.model_view
    before = window.parts.info(0).spots[0]
    start = screen_point(view, 0)
    mouse(view, QEvent.MouseButtonPress, start)
    assert window.parts.selected_row() == 0
    mouse(view, QEvent.MouseMove, (start[0] + 60, start[1]))
    mouse(view, QEvent.MouseButtonRelease, (start[0] + 60, start[1]))
    settle(window)
    after = window.parts.info(0).spots[0]
    assert after != before and window.hand_placed and window.isWindowModified()
    assert window.act_undo.text() == "&Undo Move Part"
    window.undo()
    settle(window)
    assert window.parts.info(0).spots[0] == before and not window.hand_placed
    window.redo()
    settle(window)
    assert window.parts.info(0).spots[0] == after and window.hand_placed


def test_hand_placed_parts_stay_put_until_arranged(window, models):
    wait(window.add_models(list(models)))
    settle(window)
    window._part_moved(0, 0, (30.0, 30.0, 0.0, 0))
    window._move_done()
    settle(window)
    window.parts.table.cellWidget(1, 2).setValue(2)  # a new copy goes around the parts in place
    settle(window)
    assert window.parts.info(0).spots == [(30.0, 30.0, 0.0, 0)] and len(window.parts.info(1).spots) == 2
    assert window.plate_problems == []
    wait(window.arrange())
    settle(window)
    assert not window.hand_placed and window.parts.info(0).spots != [(30.0, 30.0, 0.0, 0)]


def test_parts_too_close_are_flagged(window, models):
    wait(window.add_models(list(models)))
    settle(window)
    window._part_moved(1, 0, window.parts.info(0).spots[0])  # right on top of the cube
    window._move_done()
    settle(window)
    assert window.plate_problems and window.model_view.problems == {(0, 0), (1, 0)}
    assert "⚠" in window.layer_info.text()
    window.settings.spins["layer_thickness"].setValue(1)
    wait(window.start_slicing())
    assert "warning: cube.stl and ring.stl are" in window.report.toPlainText()


def test_slice_uses_the_plate(window, models):
    wait(window.add_models(list(models)))
    settle(window)
    window._part_moved(0, 0, (30.0, -20.0, 0.0, 0))
    window._move_done()
    settle(window)
    window.settings.spins["layer_thickness"].setValue(1)
    wait(window.start_slicing())
    assert window.result.build.placements[0].spot == pytest.approx((30, -20, 0, 0))


def test_lay_flat_on_a_clicked_face(window, tall_model):
    from PySide6.QtCore import QEvent

    wait(window.add_models([tall_model]))
    settle(window)
    window.orientation.pick_button.setChecked(True)
    view = window.model_view
    assert view.picking and window.views.currentWidget() is view
    point = screen_point(view, 0, normal=(1, 0, 0))  # the 20 x 60 side
    mouse(view, QEvent.MouseButtonPress, point)
    mouse(view, QEvent.MouseButtonRelease, point)
    assert window.parts.table.item(0, 3).text() == "60.0 × 20.0 × 10.0"  # lying on that side
    assert not window.orientation.pick_button.isChecked() and not view.picking
    assert window.act_undo.text() == "&Undo Orientation"


def test_projects_keep_hand_placed_parts_only(window, models, tmp_path, monkeypatch):
    import json

    wait(window.add_models(list(models)))
    settle(window)
    path = str(tmp_path / "plate.xeroform")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (path, ""))
    assert window.save_project()
    assert all("spots" not in p for p in json.loads(open(path, encoding="utf-8").read())["parts"])
    window._part_moved(0, 0, (30.0, 30.0, 0.0, 0))
    window._move_done()
    assert window.save_project()
    window.new_project()
    wait(window.open_project(path))
    settle(window)
    assert window.hand_placed and window.parts.info(0).spots == [(30.0, 30.0, 0.0, 0)]
    assert not window.isWindowModified() and window.act_undo.text() == "&Undo"


# --- part settings, undo, updates -------------------------------------------------


def test_part_settings(window, models, tmp_path, monkeypatch):
    wait(window.add_models(list(models)))
    window.parts.select_row(1)
    card = window.part_settings
    assert card.part is window.parts.info(1) and not card.spins["hatch_power"].isEnabled()
    card.own.setChecked(True)
    card.spins["hatch_power"].setValue(9)
    assert window.parts.info(1).settings["hatch_power"] == 9
    assert not window.parts.table.item(1, 1).icon().isNull()  # marked in the list
    assert "Own settings: fill 9 W" in window.parts.table.item(1, 1).toolTip()
    assert window.act_undo.text() == "&Undo Part Settings"
    window.settings.spins["layer_thickness"].setValue(1)
    wait(window.start_slicing())
    assert "own settings: fill 9 W" in window.report.toPlainText()
    powers = {h.params.power for layer in window.result.layers for h in layer.hatches}
    assert powers == {5.0, 9.0}

    path = str(tmp_path / "own.xeroform")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (path, ""))
    assert window.save_project()
    window.new_project()
    wait(window.open_project(path))
    assert window.parts.info(1).settings["hatch_power"] == 9 and not window.parts.info(0).settings
    window.parts.select_row(1)
    card.own.setChecked(False)
    assert window.parts.info(1).settings == {} and window.parts.table.item(1, 1).icon().isNull()


def test_undo_and_redo(window, models):
    assert not window.act_undo.isEnabled() and not window.undo_button.isEnabled()
    window.settings.spins["hatch_power"].setValue(8)
    assert window.act_undo.text() == "&Undo Fill power"
    wait(window.add_models([models[0]]))
    settle(window)
    window.parts.table.cellWidget(0, 2).setValue(3)
    settle(window)
    assert window.act_undo.text() == "&Undo Copies"
    window.undo()
    settle(window)
    assert window.parts.table.cellWidget(0, 2).value() == 1 and len(window.model_view.items) == 1
    window.undo()
    assert window.parts.table.rowCount() == 0
    window.undo()
    assert window.settings.spins["hatch_power"].value() == 5 and not window.act_undo.isEnabled()
    window.redo()
    window.redo()
    window.redo()
    settle(window)
    assert window.settings.spins["hatch_power"].value() == 8 and window.parts.table.cellWidget(0, 2).value() == 3
    assert not window.act_redo.isEnabled()


def test_quick_edits_are_one_undo_step(window):
    for v in (6, 7, 8, 9):
        window.settings.spins["hatch_power"].setValue(v)
    window.undo()
    assert window.settings.spins["hatch_power"].value() == 5


def test_update_notice(window, monkeypatch):
    from xeroform.gui.updates import install_command, is_newer, version_in

    assert version_in("https://github.com/o/r/releases/tag/v0.4.0") == "0.4.0"
    assert version_in("https://github.com/o/r/releases") is None
    assert is_newer("0.10.0", "0.9.9") and not is_newer("0.3.0", "0.3.0")
    assert install_command("win32").startswith("irm ") and "install-mac.sh" in install_command("darwin")

    assert window.update_button.isHidden()
    window.updates.handle("https://github.com/oumarknt31/xeroform-slicer/releases/tag/v99.0.0")
    assert not window.update_button.isHidden() and window.update_button.text() == "Update to 99.0.0"
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.informativeText()))
    window.show_update()
    assert install_command() in shown[0]

    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    window._update_by_hand = True
    window.updates.handle("https://github.com/oumarknt31/xeroform-slicer/releases/tag/v0.0.1")
    assert told and "latest" in told[0]


def test_automatic_update_checks_respect_the_setting(window, monkeypatch):
    asked = []
    monkeypatch.setattr(window.updates, "check", lambda: asked.append(True))
    window.act_auto_updates.setChecked(False)
    window.check_for_updates()
    assert not asked
    window.act_auto_updates.setChecked(True)
    window.store.remove("update_checked")
    window.check_for_updates()
    window.check_for_updates()  # once a day at most
    assert len(asked) == 1
    window.check_for_updates(by_hand=True)
    assert len(asked) == 2


def test_parts_that_dont_fit_are_named_and_the_rest_shown(window, tmp_path):
    big = tmp_path / "big.stl"
    trimesh.creation.box(extents=[60, 60, 60]).export(str(big))
    wait(window.add_models([str(big)], [12]))  # 4 fit on the 150 mm plate (2 x 2), with room for 4 above
    settle(window)
    shown = sum(not item.parked for item in window.model_view.items)
    assert 0 < shown < 12 and len(window.model_view.items) == 12  # the rest wait beside the plate
    assert f"{12 - shown} don't fit" in window.layer_info.text()
    assert "Left over: big.stl" in window.report.toPlainText()


# --- solid bodies and tight packing ---------------------------------------------


@pytest.fixture
def boxed(tmp_path):
    """A hollow box with two loose parts inside, as one file."""
    hollow = trimesh.creation.box(extents=[56, 56, 56])
    hollow.invert()
    parts = [
        trimesh.creation.box(extents=[60, 60, 60]),
        hollow,
        trimesh.creation.box(extents=[10, 10, 50]),
        trimesh.creation.box(extents=[12, 12, 40]).apply_translation([20, 0, 0]),
    ]
    path = tmp_path / "boxed.stl"
    trimesh.util.concatenate(parts).export(str(path))
    return str(path)


def height(window):
    return max(window.model_view._triangles(it)[0][..., 2].max() for it in window.model_view.items)


def test_each_free_body_gets_a_row(window, boxed):
    wait(window.add_models([boxed]))
    assert [info.body for info, _ in window.parts.rows()] == [0, 1, 2]
    assert [info.name for info, _ in window.parts.rows()][2] == "Body 3 · boxed.stl"


def test_pack_tips_the_loose_parts_over_and_slices_them_there(window, boxed, tmp_path):
    wait(window.add_models([boxed]))
    window.parts.select_row(0)
    window.parts.remove_selected()  # the box around them isn't wanted
    settle(window)
    assert height(window) == pytest.approx(50)
    wait(window.pack(seconds=1))
    settle(window)
    assert height(window) == pytest.approx(12)
    assert not window.plate_problems

    window.project_path = str(tmp_path / "b.xeroform")
    assert window.save_project()
    project = Project.load(window.project_path)
    assert [p.body for p in project.parts] == [1, 2] and all(p.spots for p in project.parts)
    before = [list(p.spots) for p in project.parts]
    window.dirty = False
    wait(window.open_project(window.project_path))
    settle(window)
    assert [info.spots for info, _ in window.parts.rows()] == before
    wait(window.start_slicing())
    assert window.result.build.height == pytest.approx(12)
    assert not window.result.build.warnings


def test_pack_ticked_leaves_the_others_and_can_be_undone(window, boxed):
    wait(window.add_models([boxed]))
    settle(window)
    rows = window.parts.rows()
    window.parts.table.item(0, 1).setCheckState(Qt.Unchecked)
    before = [list(info.spots) for info, _ in rows]
    wait(window.pack(only_ticked=True, seconds=1))
    settle(window)
    after = [list(info.spots) for info, _ in window.parts.rows()]
    assert after[0] == before[0] and after[1:] != before[1:]
    assert window.history.undo_label() == "Pack"
    window.undo()
    assert [list(info.spots) for info, _ in window.parts.rows()] == before


# --- a body too big for the printer ---------------------------------------------


def test_an_oversized_body_is_left_out_once(window, tmp_path, monkeypatch):
    hollow = trimesh.creation.box(extents=[196, 196, 56])
    hollow.invert()
    parts = [trimesh.creation.box(extents=[200, 200, 60]), hollow]
    parts += [trimesh.creation.box(extents=[20, 20, 20]).apply_translation([x, 0, 0]) for x in (-40, 40)]
    path = tmp_path / "sealed.stl"
    trimesh.util.concatenate(parts).export(str(path))
    calls, arrange = [], window.arrange
    monkeypatch.setattr(window, "arrange", lambda *a, **k: calls.append(1) or arrange(*a, **k))
    wait(window.add_models([str(path)]))
    loop = QEventLoop()
    QTimer.singleShot(2500, loop.quit)
    loop.exec()
    assert len(calls) == 1 and not window.busy()  # it used to try again for ever
    assert sum(not item.parked for item in window.model_view.items) == 2 and "too big" in window.plate_error
    window.parts.select_row(0)
    window.parts.remove_selected()
    settle(window)
    assert not window.plate_error and len(window.model_view.items) == 2


def test_ticks_and_wheel(window, models):
    wait(window.add_models(list(models)))
    window.parts.table.item(0, 1).setCheckState(Qt.Unchecked)
    assert not window.parts.info(0).ticked and not window.parts.grab().isNull()
    assert window.parts.info(0).tint != window.parts.info(1).tint


def test_export_print_job(window, models, tmp_path, monkeypatch):
    from xeroform.gui.export_job import ExportJobDialog

    assert not window.act_export_job.isEnabled()
    sliced(window, models)
    folder, seen = tmp_path / "job", []

    def use(dialog):
        seen.append((dialog.laser_on.isChecked(), dialog.export_button.isEnabled(), dialog.summary.text()))
        dialog.printer.setCurrentIndex(1)
        dialog.export()

    monkeypatch.setattr(ExportJobDialog, "exec", use)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (str(folder), ""))
    window.export_job()
    assert seen[0][0] is False
    assert "Manta" in (folder / "printer.cfg").read_text(encoding="utf-8")
    assert "\nLASER OFF\n" in (folder / "laser" / "job.tls").read_text(encoding="utf-8")
    dialog = ExportJobDialog(window.result.layers, window.result_config, "x", str(tmp_path), window.store, window)
    assert "Manta" in dialog.printer.currentText()  # remembered; the laser is not
    assert not dialog.laser_on.isChecked()


def test_export_print_job_says_why_not(window, models, tmp_path):
    from dataclasses import replace

    from xeroform.gui.export_job import ExportJobDialog

    sliced(window, models)
    config = replace(window.result_config, layer_thickness=0.125)
    dialog = ExportJobDialog(window.result.layers, config, "x", str(tmp_path), window.store, window)
    assert "motor steps" in dialog.summary.text() and not dialog.export_button.isEnabled()


def test_settings_the_window_has_no_field_for_survive(window):
    from xeroform.config import SliceConfig

    cfg = SliceConfig(
        units=0.001, num_inner_contours=2, num_outer_contours=0, layer_thickness=0.0125, beam_offset=0.0625
    )
    window.settings.set_config(cfg)
    assert window.settings.config() == cfg


def test_user_visible_names_say_tenth_slicer(window):
    assert window.windowTitle().endswith("Tenth Slicer")
    assert window.act_about.text().replace("&", "") == "About Tenth Slicer"


def test_parts_move_in_all_three_directions(window, models):
    wait(window.add_models([models[0]]))
    settle(window)
    view = window.model_view
    view.resize(700, 500)
    item = view.current_item()
    x, y, z, _ = item.spot
    assert [axis for axis, _, _ in view.arrows()] == [0, 1, 2]
    _, start, end = view.arrows()[2]
    view._move_along(item, 2, *(end - start))  # drag the Z arrow its own length
    assert item.spot[:2] == (x, y) and item.spot[2] > z
    view._move_by(item, np.array([0.0, 0.0, -1000.0]))
    assert item.spot[2] == 0  # never through the floor


def test_part_menu_duplicates_and_removes(window, models):
    wait(window.add_models([models[0]]))
    settle(window)
    menu = window.part_menu(0, 0)
    actions = {a.text(): a for a in menu.actions() if a.text()}
    assert "Duplicate" in actions and "Drop to the floor" in actions
    actions["Duplicate"].trigger()
    assert window.parts.rows()[0][1] == 2
    window._remove_copy(0, 1)
    assert window.parts.rows()[0][1] == 1


def test_parts_that_do_not_fit_wait_beside_the_plate(window, tmp_path):
    big = tmp_path / "big.stl"
    trimesh.creation.box(extents=[300, 20, 20]).export(str(big))
    wait(window.add_models([str(big)]))
    settle(window)
    (item,) = window.model_view.items
    assert item.parked and not window.model_view.arrows()


def test_drawing_keeps_a_thin_frame_hollow():
    from xeroform.gui.scene import simplified

    ring = trimesh.creation.torus(major_radius=30, minor_radius=1, major_sections=200, minor_sections=40)
    light = simplified(ring, 2000)
    assert len(light.faces) <= 2100
    assert np.allclose(light.extents, ring.extents, atol=0.3)
    assert np.linalg.norm(light.vertices[:, :2], axis=1).min() > 28  # the hole stays open


def test_advanced_settings_wait_until_asked_for(window, models):
    wait(window.add_models([models[0]]))
    settings = window.settings
    assert settings.advanced.isHidden() and window.part_settings.isHidden()
    assert "Standard settings" in settings.summary.text()
    settings.spins["layer_thickness"].setValue(0.2)  # every control still works
    assert "1 setting changed by you" in settings.summary.text() and "0.2 mm layers" in settings.summary.text()
    settings.advanced_button.setChecked(True)
    assert not settings.advanced.isHidden() and not window.part_settings.isHidden()
    assert MainWindow().settings.advanced_button.isChecked()  # remembered


def test_packed_build_follows_the_gap_and_tightest_searches_longer(window, models, monkeypatch):
    from xeroform.gui import window as module

    wait(window.add_models([models[0]], [2]))
    settle(window)
    asked = []
    real = module.pack_tight
    monkeypatch.setattr(
        module,
        "pack_tight",
        lambda *a, **k: asked.append((a[2], k["seconds"], k["pitch"])) or real(*a, **{**k, "seconds": 0.5}),
    )
    wait(window.pack())
    assert asked == [(3.0, 20.0, 1.0)]
    window.settings.spins["part_spacing"].setValue(6)  # no button to press: it packs again
    settle(window)
    assert asked[-1] == (6.0, 20.0, 1.0)
    window.settings.tightest_pack.setChecked(True)
    settle(window)
    assert asked[-1] == (6.0, 180.0, 0.75) and window.settings.config().tightest_pack
    window._move_done()  # placed by hand from here on: left alone
    window.settings.spins["part_spacing"].setValue(4)
    settle(window)
    assert len(asked) == 3
