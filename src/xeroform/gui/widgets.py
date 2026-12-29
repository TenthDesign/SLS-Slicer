"""Small building blocks for the window: cards, stats, toasts, chips, segments, number fields."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


class Card(QFrame):
    """A rounded panel with a title; click the title to fold it away. flat: a section
    of another card, without a background of its own."""

    def __init__(self, title: str, collapsible: bool = True, parent=None, flat: bool = False):
        super().__init__(parent)
        self.setObjectName("section" if flat else "card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*((0, 4, 0, 10) if flat else (16, 14, 16, 16)))
        outer.setSpacing(10)
        head = QHBoxLayout()
        self.header = QToolButton()
        self.header.setObjectName("cardHeader")
        self.header.setText(title)
        self.header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.header.setIconSize(QSize(14, 14))
        self.header.setCheckable(collapsible)
        self.header.setChecked(True)
        self.header.toggled.connect(self._toggle)
        head.addWidget(self.header)
        head.addStretch()
        self.trailing = QHBoxLayout()
        self.trailing.setSpacing(4)
        head.addLayout(self.trailing)
        outer.addLayout(head)
        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        outer.addWidget(self.content)
        self.collapsible = collapsible
        self.restyle()

    def _toggle(self, open_: bool) -> None:
        self.content.setVisible(open_)
        self.restyle()

    def restyle(self) -> None:
        if self.collapsible:
            self.header.setIcon(
                theme.icon("chevron-down" if self.header.isChecked() else "chevron-right", theme.current()["muted"])
            )


class StatTile(QFrame):
    """One number with a caption, e.g. "1h 12m / Laser time"."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setObjectName("tile")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self.value = QLabel("–")
        self.value.setObjectName("tileValue")
        self.caption = QLabel(label)
        self.caption.setObjectName("tileLabel")
        col.addWidget(self.value)
        col.addWidget(self.caption)

    def set(self, value: str, tip: str = "") -> None:
        self.value.setText(value)
        self.setToolTip(tip)


class Segmented(QFrame):
    """A row of mutually exclusive buttons (like a tab bar) with a thumb that slides to
    the chosen one. Emits its index."""

    changed = Signal(int)

    def __init__(self, items: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setObjectName("segmented")
        self.thumb = QFrame(self)
        self.thumb.setObjectName("segmentThumb")
        self.slide = QPropertyAnimation(self.thumb, b"geometry", self)
        self.slide.setDuration(180)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: list[QToolButton] = []
        self._icons = [icon for _, icon in items]
        for i, (text, icon_name) in enumerate(items):
            b = QToolButton()
            b.setObjectName("segment")
            b.setText(f" {text}" if icon_name else text)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.TabFocus)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            if icon_name:
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                b.setIconSize(QSize(16, 16))
            self.group.addButton(b, i)
            self.buttons.append(b)
            row.addWidget(b)
        self.buttons[0].setChecked(True)
        self.group.idToggled.connect(lambda i, on: on and self.changed.emit(i))
        self.group.idToggled.connect(lambda i, on: on and self._move_thumb())
        self.restyle()

    def index(self) -> int:
        return self.group.checkedId()

    def set_index(self, i: int) -> None:
        self.buttons[i].setChecked(True)

    def _move_thumb(self) -> None:
        self.restyle()
        self.slide.stop()
        self.slide.setStartValue(self.thumb.geometry())
        self.slide.setEndValue(self.buttons[self.index()].geometry())
        self.slide.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.layout().activate()
        self.slide.stop()
        self.thumb.setGeometry(self.buttons[self.index()].geometry())

    def restyle(self) -> None:
        t = theme.current()
        for b, name in zip(self.buttons, self._icons):
            if name:
                b.setIcon(theme.icon(name, t["accent"] if b.isChecked() else t["muted"]))


class _NoStrayWheel:
    """Scrolling the panel must not change the number under the mouse: only a field
    that was clicked into follows the wheel."""

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class NumberField(_NoStrayWheel, QDoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumWidth(40)
        self.setKeyboardTracking(False)  # one change per edit, not per keystroke


class CountField(_NoStrayWheel, QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


class ChoiceField(_NoStrayWheel, QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


def chip(text: str, checked: bool, tip: str = "") -> QToolButton:
    """A rounded on/off toggle for view options."""
    b = QToolButton()
    b.setObjectName("chip")
    b.setText(text)
    b.setCheckable(True)
    b.setChecked(checked)
    b.setToolTip(tip)
    return b


def soft_button(icon_name: str, text: str, tip: str = "", strong: bool = False) -> QToolButton:
    """A filled button that shares its row equally with its neighbours."""
    b = tool_button(icon_name, text, tip)
    b.setObjectName("strong" if strong else "soft")
    b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    b.setMinimumWidth(40)  # rather elide than push the panel wider
    return b


def tool_button(icon_name: str, text: str = "", tip: str = "") -> QToolButton:
    b = QToolButton()
    b.setProperty("iconName", icon_name)
    b.setIcon(theme.icon(icon_name))
    b.setIconSize(QSize(18, 18))
    if text:
        b.setText(f" {text}")  # Qt leaves no gap between the icon and the text
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    b.setFocusPolicy(Qt.TabFocus)  # by keyboard only: a click shouldn't leave a ring behind
    b.setToolTip(tip or text)
    b.setAccessibleName(text or tip)  # icon-only buttons still need a name for screen readers
    return b


class EmptyState(QWidget):
    """Shown instead of a blank view: an icon, a line of guidance and an action."""

    def __init__(self, icon_name: str, title: str, text: str, button: str | None = None, parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        col = QVBoxLayout(self)
        col.addStretch()
        self.picture = QLabel()
        self.picture.setObjectName("emptyPicture")
        self.picture.setFixedSize(84, 84)
        self.picture.setAlignment(Qt.AlignCenter)
        self.title = QLabel(title)
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignCenter)
        self.text = QLabel(text)
        self.text.setObjectName("muted")
        self.text.setAlignment(Qt.AlignCenter)
        self.text.setWordWrap(True)
        col.addWidget(self.picture, 0, Qt.AlignCenter)
        col.addSpacing(10)
        col.addWidget(self.title)
        col.addWidget(self.text)
        self.button = None
        if button:
            self.button = QPushButton(button)
            self.button.setObjectName("primary")
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(self.button)
            row.addStretch()
            col.addSpacing(8)
            col.addLayout(row)
        col.addStretch()
        self.restyle()

    def set_text(self, title: str, text: str) -> None:
        self.title.setText(title)
        self.text.setText(text)

    def restyle(self) -> None:
        self.picture.setPixmap(theme.icon(self._icon_name, theme.current()["accent"]).pixmap(36, 36))


class Toast(QFrame):
    """A short message that fades in at the bottom right of its parent, then away."""

    def __init__(self, parent: QWidget, text: str, icon_name: str = "ok", ms: int = 3200):
        super().__init__(parent)
        for old in parent.findChildren(Toast):  # the same news twice: once is enough
            if old is not self and old.text == text:
                old.hide()
                old.deleteLater()
        self.text = text
        self.setObjectName("toast")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 16, 10)
        mark = QLabel()
        mark.setPixmap(theme.icon(icon_name, theme.current()["toast_text"]).pixmap(16, 16))
        label = QLabel(text)
        label.setMaximumWidth(460)
        label.setWordWrap(True)
        row.addWidget(mark)
        row.addWidget(label)
        self.adjustSize()
        self._place()
        self.effect = QGraphicsOpacityEffect(self)  # (a widget takes one effect: fade, no shadow)
        self.setGraphicsEffect(self.effect)
        self.show()
        self.raise_()
        self._fade(0.0, 1.0)
        # the toast is the timer's context: if it is destroyed first (its window closed),
        # Qt cancels the timer instead of calling into a deleted widget
        QTimer.singleShot(ms, self, lambda: self._fade(1.0, 0.0, self.deleteLater))

    def _place(self) -> None:
        p = self.parentWidget()
        others = [w for w in p.findChildren(Toast) if w is not self and w.isVisible()]
        y = p.height() - self.height() - 20 - sum(w.height() + 8 for w in others)
        self.move(p.width() - self.width() - 20, max(y, 10))

    def _fade(self, start: float, end: float, then=None) -> None:
        anim = QPropertyAnimation(self.effect, b"opacity", self)
        anim.setDuration(220)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        if then:
            anim.finished.connect(then)
        anim.start()
