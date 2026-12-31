"""Look and feel: colour tokens, the app style sheet, line icons and the XeroForm logo.

Two themes, light (the default) and dark: quiet lilac-grey surfaces, one apricot
accent for actions and the selection, and a pastel of its own for every part. Widgets and views read their colours from
`current()`; `apply()` switches theme for the whole app.
"""

from __future__ import annotations
import atexit
import os
import shutil
import tempfile

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

ASSETS = os.path.join(os.path.dirname(__file__), "assets")
LIGHT = {
    "bg": "#f1f0f6",
    "surface": "#fcfcfe",
    "surface2": "#f3f2f8",
    "raised": "#e7e5f0",
    "base": "#f3f2f8",
    "canvas": "#fcfcfe",
    "plate": "#f3f2f9",
    "border": "#e7e5f0",
    "border_hi": "#d6d3e3",
    "text": "#2b2935",
    "muted": "#696677",
    "faint": "#aaa7b8",
    "fill": "#ffb995",  # behind dark text: the main button, ticks
    "fill_hover": "#ffab80",
    "accent": "#f28a5c",  # lines, icons, the selected part
    "accent_glow": "#ec7a49",
    "accent_text": "#4d2110",
    "accent_soft": "#ffede3",
    "accent_line": "#ffcfb6",
    "hole": "#5c8ee6",
    "hatch": "#a49dc6",
    "grid": "#e5e3ee",
    "warn_bg": "#fdf1d3",
    "warn_text": "#6d4c08",
    "ok": "#4fae85",
    "warn": "#c98a12",
    "toast_bg": "#35323f",
    "toast_text": "#f5f3fa",
    "shade": "#4b4470",  # the shaded side of parts
    # glass: what the style sheet paints. Translucent panels over a soft wash, a bright
    # top edge and a faint lower edge, the way a frosted sheet catches the light.
    "wash_top": "#f8efeb",  # a faint warm light from the upper left
    "wash_mid": "#f0eff6",
    "wash_bottom": "#e4e4f1",  # cool in the far corner
    "glass": "rgba(252, 252, 255, 0.72)",
    "glass_hi": "rgba(255, 255, 255, 0.96)",  # the lit top edge
    "glass_lo": "rgba(40, 36, 70, 0.07)",  # the edge in shade
    "pane_top": "rgba(255, 255, 255, 0.98)",  # a raised control: brighter at the top
    "pane_bottom": "rgba(244, 243, 250, 0.96)",
    "pane_hover_top": "rgba(255, 255, 255, 1.0)",
    "pane_hover_bottom": "rgba(236, 234, 245, 0.98)",
    "well": "rgba(40, 36, 70, 0.045)",  # a sunken track: fields, segmented controls
    "fill_top": "#ffc8ab",
    "fill_hi": "rgba(255, 255, 255, 0.55)",
}
DARK = {
    "bg": "#1a1920",
    "surface": "#23222b",
    "surface2": "#2c2a35",
    "raised": "#3a3746",
    "base": "#2c2a35",
    "canvas": "#23222b",
    "plate": "#2a2834",
    "border": "#34313f",
    "border_hi": "#4a4659",
    "text": "#f0eef6",
    "muted": "#a8a4b7",
    "faint": "#6b677a",
    "fill": "#ffb995",
    "fill_hover": "#ffc8ab",
    "accent": "#ff9f75",
    "accent_glow": "#ffb795",
    "accent_text": "#43200f",
    "accent_soft": "#42322f",
    "accent_line": "#80594a",
    "hole": "#8fb5f6",
    "hatch": "#8a84a8",
    "grid": "#353241",
    "warn_bg": "#40361f",
    "warn_text": "#f6d68c",
    "ok": "#86d8b4",
    "warn": "#f2c66d",
    "toast_bg": "#efedf6",
    "toast_text": "#2b2935",
    "shade": "#2a2540",
    "wash_top": "#29242a",
    "wash_mid": "#1b1a20",
    "wash_bottom": "#121218",
    "glass": "rgba(44, 43, 54, 0.72)",
    "glass_hi": "rgba(255, 255, 255, 0.11)",
    "glass_lo": "rgba(0, 0, 0, 0.30)",
    "pane_top": "rgba(255, 255, 255, 0.11)",
    "pane_bottom": "rgba(255, 255, 255, 0.05)",
    "pane_hover_top": "rgba(255, 255, 255, 0.17)",
    "pane_hover_bottom": "rgba(255, 255, 255, 0.09)",
    "well": "rgba(0, 0, 0, 0.22)",
    "fill_top": "#ffd2bb",
    "fill_hi": "rgba(255, 255, 255, 0.45)",
}
# One per part, in the parts list and on the plate. No orange or red: those mean
# "selected" and "problem".
PASTELS = ("#a9cdf2", "#a6dec4", "#cbbaf0", "#f3dc98", "#edb9d9", "#9bdce0", "#cbdf9f", "#b0b9f3")
MODES = ("dark", "light", "system")
DEFAULT_MODE = "light"
LOOK = 2  # raise it when a redesign changes the default theme

_current = dict(LIGHT)
_mode = DEFAULT_MODE


def current() -> dict:
    """The active colour tokens."""
    return _current


def color(name: str) -> QColor:
    return QColor(_current[name])


def pastel(i: int) -> str:
    return PASTELS[i % len(PASTELS)]


def mode() -> str:
    return _mode


def is_dark() -> bool:
    return _current is DARK or _current.get("bg") == DARK["bg"]


def _system_is_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:  # Qt < 6.5
        return False


def apply(app, mode: str = DEFAULT_MODE) -> None:
    """Switch to `mode` ("dark", "light" or "system") and restyle the whole app."""
    global _mode
    _mode = mode if mode in MODES else DEFAULT_MODE
    dark = _system_is_dark() if _mode == "system" else _mode == "dark"
    _current.clear()
    _current.update(DARK if dark else LIGHT)
    sheet = _stylesheet()
    if app.styleSheet() == sheet and app.style().name().lower() == "fusion":
        return  # unchanged: re-applying would re-style every widget for nothing
    app.setStyle("Fusion")  # the one style that honours the whole style sheet everywhere
    app.setPalette(_palette())
    app.setStyleSheet(sheet)
    _icon_cache.clear()


def _palette() -> QPalette:
    t, p = _current, QPalette()
    roles = {
        QPalette.Window: t["bg"],
        QPalette.WindowText: t["text"],
        QPalette.Base: t["base"],
        QPalette.AlternateBase: t["surface2"],
        QPalette.Text: t["text"],
        QPalette.Button: t["surface"],
        QPalette.ButtonText: t["text"],
        QPalette.Highlight: t["fill"],
        QPalette.HighlightedText: t["accent_text"],
        QPalette.ToolTipBase: t["surface"],
        QPalette.ToolTipText: t["text"],
        QPalette.PlaceholderText: t["muted"],
        QPalette.Mid: t["border"],
        QPalette.Midlight: t["grid"],
        QPalette.Link: t["accent"],
    }
    for role, value in roles.items():
        p.setColor(role, QColor(value))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(t["muted"]))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(t["muted"]))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor(t["muted"]))
    return p


_image_dir: str | None = None


def _private_dir() -> str:
    """A folder only this process uses: mkdtemp makes it owner-only (0700) with a
    random name, so another user can't pre-create it or plant links in it (as they
    could with a fixed name in a shared /tmp). Removed when the app exits."""
    global _image_dir
    if _image_dir is None:
        _image_dir = tempfile.mkdtemp(prefix="xeroform-theme-")
        atexit.register(shutil.rmtree, _image_dir, True)
    return _image_dir


def _icon_file(name: str, color: str) -> str:
    """An icon saved as PNG, for style sheets (which need image files)."""
    path = os.path.join(_private_dir(), f"{name}-{color.strip('#')}.png")
    if not os.path.exists(path):
        icon(name, color).pixmap(32, 32).save(path)
    return path.replace("\\", "/")


def _stylesheet() -> str:
    t = dict(
        _current,
        check=_icon_file("check-mark", _current["accent_text"]),
        chevron=_icon_file("chevron-down", _current["muted"]),
        up=_icon_file("chevron-up", _current["muted"]),
    )
    return """
* {{ outline: 0; }}
QWidget {{ color: {text}; font-size: 13px; }}
QMainWindow, QWidget#root {{ border: none;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {wash_top}, stop:0.45 {wash_mid},
    stop:1 {wash_bottom}); }}
QFrame#header {{ background: transparent; border: none; }}
QLabel#wordmark {{ font-size: 16px; font-weight: 600; }}
QLabel#pillTitle {{ font-weight: 600; }}
QLabel#muted, QLabel#hint {{ color: {muted}; }}
QLabel#hint {{ font-size: 12px; }}
QLabel#dirtyDot {{ color: {accent}; font-size: 11px; }}
QLabel#heading {{ font-size: 14px; font-weight: 600; }}

QFrame#card {{ background: {glass}; border-radius: 22px; border-width: 1px; border-style: solid;
    border-color: {glass_hi} {glass_lo} {glass_lo} {glass_hi}; }}
QFrame#section {{ background: transparent; border: none; }}
QFrame#card QLabel, QFrame#card QCheckBox {{ background: transparent; }}
QToolButton#cardHeader {{ font-size: 14px; font-weight: 600; padding: 2px 0; border: none; }}
QToolButton#cardHeader:hover {{ background: transparent; color: {accent_glow}; }}

QPushButton {{ border-radius: 16px; padding: 8px 18px; font-weight: 500; border-width: 1px; border-style: solid;
    border-color: {glass_hi} {glass_lo} {glass_lo} {glass_hi};
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pane_top}, stop:1 {pane_bottom}); }}
QPushButton:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pane_hover_top},
    stop:1 {pane_hover_bottom}); }}
QPushButton:pressed {{ background: {border_hi}; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: {faint}; }}
QPushButton#primary {{ color: {accent_text}; font-weight: 600; padding: 8px 26px;
    border-color: {fill_hi} transparent transparent transparent;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {fill_top}, stop:1 {fill}); }}
QPushButton#primary:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {fill}, stop:1 {fill_hover}); }}
QPushButton#primary:pressed {{ background: {accent}; }}
QPushButton#primary:disabled {{ background: {well}; color: {faint}; border-color: transparent; }}

QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 12px; padding: 6px 8px; }}
QToolButton:hover {{ background: {well}; }}
QToolButton:pressed {{ background: {border_hi}; }}
QToolButton:focus {{ border-color: {accent_line}; }}
QToolButton:disabled {{ color: {faint}; background: transparent; }}
QToolButton#soft {{ border-radius: 16px; padding: 8px 12px; font-weight: 500; border-width: 1px; border-style: solid;
    border-color: {glass_hi} {glass_lo} {glass_lo} {glass_hi};
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pane_top}, stop:1 {pane_bottom}); }}
QToolButton#soft:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pane_hover_top},
    stop:1 {pane_hover_bottom}); }}
QToolButton#soft:checked, QToolButton#strong {{ background: {accent_soft}; }}
QToolButton#strong {{ border-radius: 16px; padding: 8px 12px; font-weight: 600; border-color: transparent; }}
QToolButton#strong:hover {{ background: {accent_line}; }}
QToolButton#soft:disabled, QToolButton#strong:disabled {{ background: {well}; border-color: transparent; }}
QToolButton#chip {{ border-radius: 14px; padding: 5px 12px; color: {muted}; }}
QToolButton#chip:hover {{ color: {text}; }}
QToolButton#chip:checked {{ background: {surface2}; color: {text}; font-weight: 500; }}
QFrame#segmented {{ background: {well}; border: none; border-radius: 17px; }}
QFrame#segmentThumb {{ border-radius: 14px; border-width: 1px; border-style: solid;
    border-color: {glass_hi} {glass_lo} {glass_lo} {glass_hi};
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pane_top}, stop:1 {pane_bottom}); }}
QToolButton#segment {{ background: transparent; border-radius: 14px; padding: 6px 14px; color: {muted};
                      font-weight: 500; }}
QToolButton#segment:hover, QToolButton#segment:checked {{ color: {text}; }}

QDoubleSpinBox, QSpinBox, QComboBox, QLineEdit {{ background: {well}; border: 1px solid transparent;
    border-radius: 12px; padding: 5px 10px; min-height: 20px; selection-background-color: {fill};
    selection-color: {accent_text}; }}
QDoubleSpinBox:hover, QSpinBox:hover, QComboBox:hover {{ background: {glass}; border-color: {glass_lo}; }}
QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus, QLineEdit:focus {{ border-color: {accent};
    background: {surface}; }}
QDoubleSpinBox:disabled, QSpinBox:disabled {{ color: {faint}; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ border: none; background: transparent; width: 16px; }}
QAbstractSpinBox::up-arrow {{ image: url({up}); width: 9px; height: 9px; }}
QAbstractSpinBox::down-arrow {{ image: url({chevron}); width: 9px; height: 9px; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url({chevron}); width: 11px; height: 11px; }}
QComboBox QAbstractItemView {{ background: {surface}; border: 1px solid {border}; border-radius: 12px;
    padding: 4px; selection-background-color: {accent_soft}; selection-color: {text}; }}

QCheckBox {{ spacing: 9px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 6px; border: 1px solid {border_hi};
    background: {surface}; }}
QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {accent}; }}
QCheckBox::indicator:checked {{ background: {fill}; border-color: {fill}; image: url({check}); }}

QTableWidget {{ background: transparent; border: none; selection-background-color: transparent; }}
QFrame#card QTableWidget QSpinBox {{ padding: 2px 4px 2px 8px; margin: 7px 4px 7px 0; min-height: 0; }}

QProgressBar {{ background: {raised}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ border-radius: 3px; background: {fill}; }}

QSlider::groove:vertical {{ background: {raised}; border: none; width: 6px; border-radius: 3px; }}
QSlider::add-page:vertical {{ background: {fill}; border-radius: 3px; width: 6px; }}
QSlider::sub-page:vertical {{ background: {raised}; border-radius: 3px; width: 6px; }}
QSlider::handle:vertical {{ background: {surface}; border: 2px solid {accent}; height: 16px; width: 16px;
    margin: 0 -7px; border-radius: 10px; }}
QSlider::handle:vertical:hover {{ background: {accent_soft}; }}

QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {raised}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {border_hi}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {raised}; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QPlainTextEdit {{ background: {well}; border: none; border-radius: 14px; padding: 10px;
    font-family: Menlo, Consolas, monospace; font-size: 12px; color: {muted};
    selection-background-color: {fill}; selection-color: {accent_text}; }}
QSplitter::handle {{ background: transparent; width: 12px; }}

QFrame#banner {{ background: {warn_bg}; border: none; border-radius: 18px; }}
QFrame#banner QLabel {{ color: {warn_text}; background: transparent; }}
QFrame#tile QLabel {{ background: transparent; }}
QLabel#tileValue {{ font-size: 16px; font-weight: 600; }}
QLabel#tileLabel {{ color: {muted}; font-size: 12px; }}
QFrame#toast {{ background: {toast_bg}; border: none; border-radius: 18px; }}
QFrame#toast QLabel {{ color: {toast_text}; background: transparent; }}
QFrame#card QLabel#emptyPicture {{ background: {accent_soft}; border-radius: 24px; }}
QLabel#emptyTitle {{ font-size: 18px; font-weight: 600; }}
QToolButton#updatePill {{ background: {accent_soft}; border-radius: 14px; padding: 5px 12px; }}

QMenuBar {{ background: transparent; }}
QMenuBar::item:selected {{ background: {raised}; border-radius: 6px; }}
QMenu {{ background: {surface}; border: 1px solid {border}; border-radius: 14px; padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 12px; border-radius: 8px; }}
QMenu::item:selected {{ background: {accent_soft}; color: {text}; }}
QMenu::item:disabled {{ color: {faint}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}
QToolTip {{ background: {toast_bg}; color: {toast_text}; border: none; border-radius: 8px; padding: 5px 8px; }}
QMessageBox {{ background: {surface}; }}
""".format(**t)


# --- icons ---------------------------------------------------------------------
# 24 x 24 line icons, stroke 2 (fills marked fill=). Drawn for XeroForm.

_ICONS = {
    "open": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "save": '<path d="M5 3h11l3 3v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/>'
    '<path d="M7 3v5h8V3M7 21v-7h10v7"/>',
    "add": '<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M12 8v8M8 12h8"/>',
    "slice": '<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 12.5l9 5 9-5"/><path d="M3 16.5l9 5 9-5"/>',
    "export": '<path d="M12 3v12M7 10l5 5 5-5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "drop": '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "play": '<path fill="C" stroke="none" d="M7 4.5v15a1 1 0 0 0 1.5.9l12-7.5a1 1 0 0 0 0-1.8l-12-7.5A1 1 0 0 0 7 4.5z"/>',
    "pause": '<rect fill="C" stroke="none" x="6" y="4" width="4" height="16" rx="1"/>'
    '<rect fill="C" stroke="none" x="14" y="4" width="4" height="16" rx="1"/>',
    "laser": '<circle cx="12" cy="12" r="3"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4M5 5l2.5 2.5M16.5 16.5L19 19"/>',
    "film": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    "fit": '<path d="M4 9V5a1 1 0 0 1 1-1h4M15 4h4a1 1 0 0 1 1 1v4M20 15v4a1 1 0 0 1-1 1h-4M9 20H5a1 1 0 0 1-1-1v-4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2'
    'M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "moon": '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
    "auto": '<circle cx="12" cy="12" r="9"/><path fill="C" d="M12 3a9 9 0 0 1 0 18z"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
    "clear": '<path d="M6 6l12 12M18 6L6 18"/>',
    "chevron-down": '<path d="M6 9l6 6 6-6"/>',
    "chevron-right": '<path d="M9 6l6 6-6 6"/>',
    "chevron-up": '<path d="M6 15l6-6 6 6"/>',
    "cube": '<path d="M12 2l9 5v10l-9 5-9-5V7z"/><path d="M3 7l9 5 9-5M12 12v10"/>',
    "layout": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
    '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "warning": '<path d="M12 3.5l9.5 17h-19z"/><path d="M12 10v4.5M12 17.5v.01"/>',
    "ok": '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.8 2.8L16 9.8"/>',
    "check-mark": '<path stroke-width="3" d="M5 12.5l4.5 4.5L19 7.5"/>',
    "stop": '<rect fill="C" stroke="none" x="6" y="6" width="12" height="12" rx="2"/>',
    "rotate": '<path d="M20 12a8 8 0 1 1-2.34-5.66"/><path d="M20 4v4.5h-4.5"/>',
    "lay-flat": '<rect x="5" y="9" width="14" height="7" rx="1.5"/><path d="M3 20h18"/><path d="M12 3v3M10 5l2 2 2-2"/>',
    "height": '<path d="M12 4v16M8 8l4-4 4 4M8 16l4 4 4-4"/><path d="M4 4h4M4 20h4"/>',
    "logo": '<rect fill="C" stroke="none" x="2" y="2" width="20" height="20" rx="5"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13"/>',
    "arrange": '<rect x="3" y="3" width="8" height="10" rx="1.5"/><rect x="14" y="3" width="7" height="6" rx="1.5"/>'
    '<rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="8" height="5" rx="1.5"/>',
    "pick-face": '<path d="M3 17l6-11 12 4-6 11z"/><path fill="C" stroke="none" d="M9 6l12 4-6 11z" opacity=".35"/>',
    "top-view": '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M12 8v8M8 12h8"/>',
    "perspective": '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/>',
    "update": '<circle cx="12" cy="12" r="9"/><path d="M12 7v8M8.5 11.5L12 15l3.5-3.5"/>',
}

_icon_cache: dict[tuple[str, str], QIcon] = {}


def icon(name: str, color: str | None = None) -> QIcon:
    """A line icon tinted with `color` (default: the text colour)."""
    color = color or _current["text"]
    key = (name, color)
    if key not in _icon_cache:
        body = _ICONS[name].replace('fill="C"', f'fill="{color}"')
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
            f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
        )
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        ic = QIcon()
        for size in (16, 20, 24, 32, 48, 64):
            pix = QPixmap(size, size)
            pix.fill(Qt.transparent)
            p = QPainter(pix)
            renderer.render(p, QRectF(0, 0, size, size))
            p.end()
            ic.addPixmap(pix)
        _icon_cache[key] = ic
    return _icon_cache[key]


def _logo_svg(name: str, color: str | None = None) -> QByteArray:
    with open(os.path.join(ASSETS, name), encoding="utf-8") as f:
        svg = f.read()
    if color:
        svg = svg.replace('fill="#fff"', f'fill="{color}"')
    return QByteArray(svg.encode())


def app_icon() -> QIcon:
    """The XeroForm logo: the white mark on its black rounded tile."""
    renderer = QSvgRenderer(_logo_svg("xeroform-icon.svg"))
    ic = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p, QRectF(0, 0, size, size * 110 / 112))
        p.end()
        ic.addPixmap(pix)
    return ic


def mark_pixmap(height: int, color: str | None = None, dpr: float = 2.0) -> QPixmap:
    """The XeroForm mark alone (no tile), tinted `color` (default: the text colour)."""
    renderer = QSvgRenderer(_logo_svg("xeroform-mark.svg", color or _current["text"]))
    size = renderer.defaultSize()
    w = round(height * size.width() / size.height())
    pix = QPixmap(round(w * dpr), round(height * dpr))
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    renderer.render(p, QRectF(0, 0, pix.width(), pix.height()))
    p.end()
    pix.setDevicePixelRatio(dpr)
    return pix
