# SPDX-License-Identifier: GPL-3.0-or-later
"""View mode: one photo filling the window, with a summary of its traces.

This widget only shows things and reports what the user asks for. Reading
files, writing copies and choosing which photo comes next is the main
window's job, so the same rules apply in both views.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ichnos.metadata import FileMetadata
from ichnos.presets import Preset
from ichnos.theme_colors import DEFAULT_DARK, ThemeColors
from ichnos.traces import Trace, removed_count, summarize_traces
from ichnos.writer import FilePlan, WriteResult

BADGE_WIDTH = 440
ICON_SIZE = 20


@dataclass
class ViewState:
    """Everything the view needs to draw one photo's badge and buttons."""

    path: Path
    position: int  # 1-based
    total: int
    folder_label: str
    preset: Preset
    meta: FileMetadata | None = None
    plan: FilePlan | None = None
    result: WriteResult | None = None
    reading: bool = False
    cleaning: bool = False
    error: str = ""


# Icons are drawn here rather than shipped as files, so they always take the
# theme's colours and stay sharp at any screen scale.


def _canvas(size: int, ratio: float) -> tuple[QPixmap, QPainter]:
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)  # draw on a 24x24 grid
    return pixmap, painter


def _pen(color: str) -> QPen:
    pen = QPen(QColor(color), 2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def trace_icon(kind: str, color: str, ratio: float = 1.0, size: int = ICON_SIZE) -> QPixmap:
    pixmap, painter = _canvas(size, ratio)
    painter.setPen(_pen(color))
    path = QPainterPath()
    if kind == "location":
        path.moveTo(12, 21)
        path.cubicTo(12, 21, 5, 14.8, 5, 10)
        path.arcTo(QRectF(5, 3, 14, 14), 180, -180)
        path.cubicTo(19, 14.8, 12, 21, 12, 21)
        painter.drawPath(path)
        painter.drawEllipse(QPointF(12, 10), 2.5, 2.5)
    elif kind == "personal":
        painter.drawEllipse(QPointF(12, 8), 4, 4)
        path.moveTo(4, 21)
        path.cubicTo(5.5, 17, 8.5, 15, 12, 15)
        path.cubicTo(15.5, 15, 18.5, 17, 20, 21)
        painter.drawPath(path)
    elif kind == "device":
        path.moveTo(4, 8)
        for x, y in ((7, 8), (9, 5), (15, 5), (17, 8), (20, 8), (20, 19), (4, 19)):
            path.lineTo(x, y)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawEllipse(QPointF(12, 13), 3.5, 3.5)
    else:  # thumbnail
        painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
        path.moveTo(3, 16)
        for x, y in ((8, 11), (12, 15), (15, 12), (21, 18)):
            path.lineTo(x, y)
        painter.drawPath(path)
    painter.end()
    return pixmap


def chevron(direction: int, color: str, ratio: float = 1.0, size: int = 20) -> QPixmap:
    pixmap, painter = _canvas(size, ratio)
    painter.setPen(_pen(color))
    path = QPainterPath()
    if direction < 0:
        path.moveTo(15, 6)
        path.lineTo(9, 12)
        path.lineTo(15, 18)
    else:
        path.moveTo(9, 6)
        path.lineTo(15, 12)
        path.lineTo(9, 18)
    painter.drawPath(path)
    painter.end()
    return pixmap


def _chip_style(color: str) -> str:
    return (
        f"border: 1px solid {color}; color: {color}; border-radius: 3px;"
        "padding: 2px 8px; font-size: 8pt;"
    )


class ViewMode(QWidget):
    navigate = Signal(int)  # -1 or +1
    clean_requested = Signal()
    details_requested = Signal()
    preset_chosen = Signal(object)  # Preset
    open_copy_requested = Signal(object)  # Path
    show_folder_requested = Signal(object)  # Path
    fullscreen_requested = Signal()
    leave_fullscreen_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._colors: ThemeColors = DEFAULT_DARK
        self._image: QImage | None = None
        self._scaled: QPixmap | None = None
        self._scaled_for = QSize()  # the on-screen size _scaled was made for
        self._placeholder = ""
        self._state: ViewState | None = None
        self._trace_rows = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_top_bar())

        middle = QHBoxLayout()
        middle.setContentsMargins(24, 0, 24, 0)
        self.prev_button = self._nav_button("Previous photo (Left arrow)", -1)
        self.next_button = self._nav_button("Next photo (Right arrow)", 1)
        middle.addWidget(self.prev_button, 0, Qt.AlignmentFlag.AlignVCenter)
        middle.addStretch(1)
        self.placeholder_label = QLabel()
        self.placeholder_label.setObjectName("viewPlaceholder")
        self.placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        middle.addWidget(self.placeholder_label, 0, Qt.AlignmentFlag.AlignVCenter)
        middle.addStretch(1)
        middle.addWidget(self.next_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(middle, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(24, 0, 24, 24)
        bottom.setSpacing(16)
        bottom.addWidget(self._build_badge(), 0, Qt.AlignmentFlag.AlignBottom)
        bottom.addStretch(1)
        self.hints = QLabel("← → browse · C clean · Tab details · F fullscreen")
        self.hints.setObjectName("viewHints")
        bottom.addWidget(self.hints, 0, Qt.AlignmentFlag.AlignBottom)
        bottom.addStretch(1)
        bottom.addLayout(self._build_actions())
        root.addLayout(bottom)

        self._shortcut(Qt.Key.Key_Left, lambda: self.navigate.emit(-1))
        self._shortcut(Qt.Key.Key_Right, lambda: self.navigate.emit(1))
        self._shortcut(Qt.Key.Key_C, self._request_clean)
        self._shortcut(Qt.Key.Key_Tab, self.details_requested.emit)
        self._shortcut(Qt.Key.Key_Return, self.details_requested.emit)
        self._shortcut(Qt.Key.Key_F, self.fullscreen_requested.emit)
        self._shortcut(Qt.Key.Key_Escape, self.leave_fullscreen_requested.emit)

    # Building ---------------------------------------------------------------

    def _shortcut(self, key: Qt.Key, slot) -> None:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(slot)

    def _nav_button(self, tip: str, direction: int) -> QToolButton:
        button = QToolButton()
        button.setObjectName("navButton")
        button.setFixedSize(48, 48)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setIconSize(QSize(20, 20))
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda: self.navigate.emit(direction))
        return button

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("viewBar")
        bar.setFixedHeight(52)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(20, 0, 16, 0)
        layout.setSpacing(16)
        name = QLabel("ichnos")
        name.setObjectName("appName")
        self.file_label = QLabel()
        self.file_label.setObjectName("viewFile")
        self.position_label = QLabel()
        self.position_label.setObjectName("dim")
        layout.addWidget(name)
        layout.addWidget(self.file_label)
        layout.addWidget(self.position_label)
        layout.addStretch(1)
        self.details_button = QPushButton("Details   Tab")
        self.details_button.setObjectName("overlayButton")
        self.details_button.setToolTip("Every tag, with full control (Tab)")
        self.details_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.details_button.clicked.connect(self.details_requested.emit)
        layout.addWidget(self.details_button)
        return bar

    def _build_badge(self) -> QFrame:
        self.badge = QFrame()
        self.badge.setObjectName("badge")
        self.badge.setFixedWidth(BADGE_WIDTH)
        self.badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self.badge)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        header = QHBoxLayout()
        self.badge_title = QLabel()
        self.badge_title.setObjectName("badgeTitle")
        self.badge_count = QLabel()
        self.badge_count.setObjectName("traceDetail")
        header.addWidget(self.badge_title)
        header.addStretch(1)
        header.addWidget(self.badge_count)
        layout.addLayout(header)

        self.trace_grid = QGridLayout()
        self.trace_grid.setHorizontalSpacing(10)
        self.trace_grid.setVerticalSpacing(10)
        self.trace_grid.setColumnStretch(1, 1)
        layout.addLayout(self.trace_grid)

        self.badge_footer = QLabel()
        self.badge_footer.setObjectName("badgeFooter")
        self.badge_footer.setWordWrap(True)
        layout.addWidget(self.badge_footer)
        return self.badge

    def _build_actions(self) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(12)
        column.addStretch(1)

        self.preset_box = QFrame()
        self.preset_box.setObjectName("presetBox")
        presets = QHBoxLayout(self.preset_box)
        presets.setContentsMargins(0, 0, 0, 0)
        presets.setSpacing(0)
        self.preset_group = QButtonGroup(self)
        self.preset_buttons: dict[Preset, QToolButton] = {}
        for preset in Preset:
            button = QToolButton()
            button.setObjectName("preset")
            button.setText(preset.label)
            button.setToolTip(preset.description)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, p=preset: self.preset_chosen.emit(p))
            self.preset_group.addButton(button)
            self.preset_buttons[preset] = button
            presets.addWidget(button)
        column.addWidget(self.preset_box, 0, Qt.AlignmentFlag.AlignRight)

        self.clean_button = QPushButton("Clean photo")
        self.clean_button.setObjectName("cleanButton")
        self.clean_button.setToolTip("Write a cleaned copy next to the original (C)")
        self.clean_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clean_button.clicked.connect(self._request_clean)
        column.addWidget(self.clean_button, 0, Qt.AlignmentFlag.AlignRight)

        self.after_row = QWidget()
        after = QHBoxLayout(self.after_row)
        after.setContentsMargins(0, 0, 0, 0)
        after.setSpacing(10)
        self.folder_button = QPushButton("Show in folder")
        self.folder_button.setObjectName("overlayButton")
        self.folder_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.folder_button.clicked.connect(self._request_folder)
        self.copy_button = QPushButton("Open the clean copy")
        self.copy_button.setObjectName("successButton")
        self.copy_button.setToolTip("Look at the copy in Ichnos to check it yourself")
        self.copy_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_button.clicked.connect(self._request_copy)
        after.addWidget(self.folder_button)
        after.addWidget(self.copy_button)
        column.addWidget(self.after_row, 0, Qt.AlignmentFlag.AlignRight)
        return column

    # Showing a photo ----------------------------------------------------------

    def set_colors(self, colors: ThemeColors) -> None:
        self._colors = colors
        ratio = self.devicePixelRatioF()
        self.prev_button.setIcon(chevron(-1, colors.foreground, ratio))
        self.next_button.setIcon(chevron(1, colors.foreground, ratio))
        if self._state is not None:
            self.show_state(self._state)
        self.update()

    def set_image(self, image: QImage | None, placeholder: str = "") -> None:
        """The picture to draw. None (or a null image) shows the placeholder text."""
        self._image = image if image is not None and not image.isNull() else None
        self._scaled = None
        self._placeholder = placeholder if self._image is None else ""
        self.placeholder_label.setText(self._placeholder)
        self.update()

    def show_state(self, state: ViewState) -> None:
        self._state = state
        c = self._colors
        self.file_label.setText(state.path.name)
        self.position_label.setText(f"{state.position} / {state.total} · {state.folder_label}")
        for button in (self.prev_button, self.next_button):
            button.setVisible(state.total > 1)
        self.prev_button.setEnabled(state.position > 1)
        self.next_button.setEnabled(state.position < state.total)
        for preset, button in self.preset_buttons.items():
            button.setChecked(preset is state.preset)

        self._clear_traces()
        meta, plan, result = state.meta, state.plan or FilePlan(), state.result
        removals = plan.removals

        if state.error:
            self._badge_header("COULD NOT READ THIS PHOTO", c.error, "")
            self._badge_footer(state.error)
        elif meta is None:
            self._badge_header("READING METADATA…", c.dim, "")
            self._badge_footer("")
        else:
            traces = summarize_traces(meta)
            count = removed_count(meta, removals)
            if result is not None:
                if result.verified:
                    title, color = "CLEAN COPY SAVED", c.success
                    footer = (
                        f"Saved as {result.destination.name} next to the original. "
                        "The original is untouched."
                    )
                else:
                    title, color = "COPY SAVED, NOT FULLY CLEAN", c.error
                    footer = "Still in the copy: " + "; ".join(result.leftovers)
                self._badge_header(title, color, f"{result.removed} tags removed")
                for trace in traces:  # state.plan is the plan the copy was written with
                    self._add_trace(trace, cleaned=trace.removed_by(removals))
            elif traces:
                self._badge_header("TRACES IN THIS PHOTO", c.warning, f"{len(meta.embedded)} tags")
                for trace in traces:
                    self._add_trace(trace, removes=trace.removed_by(removals))
                footer = (
                    f"Clean removes {count} tags · the photo still displays correctly · "
                    "Tab for every tag"
                    if count
                    else f"{state.preset.label} keeps everything here · Tab for every tag"
                )
            else:
                self._badge_header(
                    "NO PERSONAL TRACES FOUND", c.success, f"{len(meta.embedded)} tags"
                )
                footer = (
                    f"{state.preset.label} would still remove {count} tags · Tab for every tag"
                    if count
                    else "Nothing to remove · Tab for every tag"
                )
            self._badge_footer(footer)

        self._update_buttons(state)

    def _update_buttons(self, state: ViewState) -> None:
        cleaned = state.result is not None
        self.preset_box.setVisible(not cleaned)
        self.clean_button.setVisible(not cleaned)
        self.after_row.setVisible(cleaned)
        if state.cleaning:
            self.clean_button.setText("Cleaning…")
            self.clean_button.setEnabled(False)
        elif state.meta is None or state.plan is None or state.plan.is_empty:
            self.clean_button.setText("Nothing to clean" if state.meta else "Clean photo")
            self.clean_button.setEnabled(False)
        else:
            self.clean_button.setText("Clean photo")
            self.clean_button.setEnabled(True)

    def _badge_header(self, title: str, color: str, count: str) -> None:
        self.badge_title.setText(f"●  {title}")
        self.badge_title.setStyleSheet(f"color: {color};")
        self.badge_count.setText(count)
        border = (
            color if color in (self._colors.success, self._colors.error) else self._colors.border
        )
        self.badge.setStyleSheet(f"QFrame#badge {{ border-color: {border}; }}")

    def _badge_footer(self, text: str) -> None:
        self.badge_footer.setText(text)
        self.badge_footer.setVisible(bool(text))

    def _clear_traces(self) -> None:
        while self.trace_grid.count():
            item = self.trace_grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._trace_rows = 0

    def _add_trace(self, trace: Trace, removes: bool = False, cleaned: bool | None = None) -> None:
        c = self._colors
        row = self._trace_rows  # QGridLayout never shrinks its rowCount, so count ourselves
        self._trace_rows += 1
        if cleaned is None:
            chip, color = ("removes", c.warning) if removes else ("keeps", c.dim)
            icon_color = c.warning if removes else c.dim
            struck = False
        else:
            chip, color = ("removed", c.success) if cleaned else ("kept", c.dim)
            icon_color = c.dim
            struck = cleaned

        icon = QLabel()
        icon.setPixmap(trace_icon(trace.kind, icon_color, self.devicePixelRatioF()))
        text = QWidget()
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        label = QLabel(trace.label)
        detail = QLabel(trace.detail)
        detail.setObjectName("traceDetail")
        detail.setToolTip(trace.detail)
        if struck:
            for widget in (label, detail):
                font = widget.font()
                font.setStrikeOut(True)
                widget.setFont(font)
            label.setStyleSheet(f"color: {c.dim};")
        text_layout.addWidget(label)
        text_layout.addWidget(detail)
        chip_label = QLabel(chip)
        chip_label.setStyleSheet(_chip_style(color))

        self.trace_grid.addWidget(icon, row, 0, Qt.AlignmentFlag.AlignVCenter)
        self.trace_grid.addWidget(text, row, 1)
        self.trace_grid.addWidget(chip_label, row, 2, Qt.AlignmentFlag.AlignVCenter)

    # User actions ------------------------------------------------------------

    def _request_clean(self) -> None:
        if self.clean_button.isVisible() and self.clean_button.isEnabled():
            self.clean_requested.emit()

    def _request_copy(self) -> None:
        if self._state is not None and self._state.result is not None:
            self.open_copy_requested.emit(self._state.result.destination)

    def _request_folder(self) -> None:
        if self._state is not None and self._state.result is not None:
            self.show_folder_requested.emit(self._state.result.destination.parent)

    # Drawing -----------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._colors.letterbox))
        if self._image is None:
            return
        ratio = self.devicePixelRatioF()
        target = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        if self._scaled is None or self._scaled_for != target:
            scaled = self._image.scaled(
                target * ratio,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._scaled = QPixmap.fromImage(scaled)
            self._scaled.setDevicePixelRatio(ratio)
            self._scaled_for = target
        size = self._scaled.deviceIndependentSize()
        x = (self.width() - size.width()) / 2
        y = (self.height() - size.height()) / 2
        painter.drawPixmap(QPointF(x, y), self._scaled)
