"""Look and feel: colour tokens, the app style sheet, line icons and the XeroForm logo.

Two themes, light (the default) and dark: neutral surfaces, one blue
accent for actions and the selection, and a grey of its own for every part. Widgets and views read their colours from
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
# Apple-style tokens: one blue for everything you can act on, neutral surfaces, hairlines and
# no chrome shadows. Status colours (ok, warn, problem) are for status only.
LIGHT = {
    "bg": "#f5f5f7",
    "surface": "#fafafc",
    "surface2": "#f5f5f7",
    "raised": "#e8e8ed",
    "base": "#fafafc",
    "canvas": "#fafafc",
    "plate": "#f0f0f2",
    "border": "#e0e0e0",
    "border_hi": "#d2d2d7",
    "divider": "#f0f0f0",
    "text": "#1d1d1f",
    "muted": "#6e6e73",
    "faint": "#aeaeb2",
    "fill": "#0066cc",
    "fill_hover": "#0071e3",
    "on_fill": "#fafafc",
    "accent": "#0066cc",
    "accent_glow": "#0071e3",
    "accent_text": "#0057b0",
    "accent_soft": "#e8f1fb",
    "accent_line": "#b8d4f1",
    "hole": "#6e6e73",
    "hatch": "#8e8e93",
    "grid": "#e0e0e0",
    "warn_bg": "#fff4d6",
    "warn_text": "#6b4a00",
    "ok": "#248a3d",
    "warn": "#b25000",
    "toast_bg": "#1d1d1f",
    "toast_text": "#f5f5f7",
    "shade": "#3a3a3c",
    "well": "#ececf0",
}
DARK = {
    "bg": "#161617",
    "surface": "#1d1d1f",
    "surface2": "#2c2c2e",
    "raised": "#3a3a3c",
    "base": "#2c2c2e",
    "canvas": "#1d1d1f",
    "plate": "#262628",
    "border": "#38383a",
    "border_hi": "#48484a",
    "divider": "#2c2c2e",
    "text": "#f5f5f7",
    "muted": "#a1a1a6",
    "faint": "#636366",
    "fill": "#0066cc",
    "fill_hover": "#0071e3",
    "on_fill": "#fafafc",
    "accent": "#2997ff",
    "accent_glow": "#52adff",
    "accent_text": "#86c2ff",
    "accent_soft": "#17324d",
    "accent_line": "#28527c",
    "hole": "#a1a1a6",
    "hatch": "#8e8e93",
    "grid": "#38383a",
    "warn_bg": "#3d3214",
    "warn_text": "#ffd873",
    "ok": "#30d158",
    "warn": "#ff9f0a",
    "toast_bg": "#f5f5f7",
    "toast_text": "#1d1d1f",
    "shade": "#141416",
    "well": "#2c2c2e",
}
# One per part, in the parts list and on the plate: neutral greys, so blue always means "selected".
PASTELS = ("#b9bcc4", "#d3d5da", "#9fa3ac", "#c6c2bc", "#aeb7bf", "#dedbd5", "#929aa3", "#bfc7c2")
MODES = ("dark", "light", "system")
DEFAULT_MODE = "light"
LOOK = 3  # raise it when a redesign changes the default theme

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
        QPalette.HighlightedText: t["on_fill"],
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
        check=_icon_file("check-mark", _current["on_fill"]),
        chevron=_icon_file("chevron-down", _current["muted"]),
        up=_icon_file("chevron-up", _current["muted"]),
    )
    return """
* {{ outline: 0; }}
QWidget {{ color: {text}; font-size: 13px; }}
QMainWindow, QWidget#root {{ border: none; background: {bg}; }}
QFrame#header {{ background: transparent; border: none; }}
QLabel#wordmark {{ font-size: 16px; font-weight: 600; }}
QLabel#pillTitle {{ font-weight: 600; }}
QLabel#muted, QLabel#hint {{ color: {muted}; }}
QLabel#hint {{ font-size: 12px; }}
QLabel#dirtyDot {{ color: {accent}; font-size: 11px; }}
QLabel#heading {{ font-size: 14px; font-weight: 600; }}

QFrame#card {{ background: {surface}; border: 1px solid {border}; border-radius: 11px; }}
QFrame#section {{ background: transparent; border: none; }}
QFrame#card QLabel, QFrame#card QCheckBox {{ background: transparent; }}
QToolButton#cardHeader {{ font-size: 14px; font-weight: 600; padding: 2px 0; border: none; }}
QToolButton#cardHeader:hover {{ background: transparent; color: {accent_glow}; }}

QPushButton {{ border-radius: 16px; padding: 8px 18px; font-weight: 400; border: 1px solid {border};
    background: {surface}; }}
QPushButton:hover {{ background: {surface2}; }}
QPushButton:pressed {{ background: {raised}; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: {faint}; }}
QPushButton#primary {{ color: {on_fill}; font-weight: 600; padding: 8px 26px; background: {fill};
    border-color: {fill}; }}
QPushButton#primary:hover {{ background: {fill_hover}; border-color: {fill_hover}; }}
QPushButton#primary:pressed {{ background: {fill}; }}
QPushButton#primary:disabled {{ background: {well}; color: {faint}; border-color: transparent; }}

QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 12px; padding: 6px 8px; }}
QToolButton:hover {{ background: {well}; }}
QToolButton:pressed {{ background: {border_hi}; }}
QToolButton:focus {{ border-color: {accent_line}; }}
QToolButton:disabled {{ color: {faint}; background: transparent; }}
QToolButton#soft {{ border-radius: 16px; padding: 8px 12px; font-weight: 400; border: 1px solid {border};
    background: {surface}; }}
QToolButton#soft:hover {{ background: {surface2}; }}
QToolButton#soft:checked, QToolButton#strong {{ background: {accent_soft}; color: {accent_text}; }}
QToolButton#strong {{ border-radius: 16px; padding: 8px 12px; font-weight: 600; border-color: transparent; }}
QToolButton#strong:hover {{ background: {accent_line}; }}
QToolButton#soft:disabled, QToolButton#strong:disabled {{ background: {well}; border-color: transparent; }}
QToolButton#chip {{ border-radius: 14px; padding: 5px 12px; color: {muted}; }}
QToolButton#chip:hover {{ color: {text}; }}
QToolButton#chip:checked {{ background: {surface2}; color: {text}; font-weight: 600; }}
QFrame#segmented {{ background: {well}; border: none; border-radius: 17px; }}
QFrame#segmentThumb {{ border-radius: 14px; border: 1px solid {border}; background: {surface}; }}
QToolButton#segment {{ background: transparent; border-radius: 14px; padding: 6px 14px; color: {muted};
                      font-weight: 400; }}
QToolButton#segment:hover, QToolButton#segment:checked {{ color: {text}; }}
QToolButton#segment:checked {{ font-weight: 600; }}

QDoubleSpinBox, QSpinBox, QComboBox, QLineEdit {{ background: {well}; border: 1px solid transparent;
    border-radius: 11px; padding: 5px 10px; min-height: 20px; selection-background-color: {fill};
    selection-color: {on_fill}; }}
QDoubleSpinBox:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {border_hi}; }}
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
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 5px; border: 1px solid {border_hi};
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
    selection-background-color: {fill}; selection-color: {on_fill}; }}
QSplitter::handle {{ background: transparent; width: 12px; }}

QFrame#banner {{ background: {warn_bg}; border: none; border-radius: 11px; }}
QFrame#banner QLabel {{ color: {warn_text}; background: transparent; }}
QFrame#tile QLabel {{ background: transparent; }}
QLabel#tileValue {{ font-size: 16px; font-weight: 600; }}
QLabel#tileLabel {{ color: {muted}; font-size: 12px; }}
QFrame#toast {{ background: {toast_bg}; border: none; border-radius: 11px; }}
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
