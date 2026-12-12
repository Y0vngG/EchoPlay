from collections import OrderedDict
from math import ceil
from pathlib import Path
from shiboken6 import isValid

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    QPropertyAnimation,
    Qt,
    QTimer,
    QVariantAnimation,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyleOptionToolButton,
    QStylePainter,
    QLabel,
    QListWidget,
    QListView,
    QApplication,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextEdit,
    QWidget,
    QVBoxLayout,
)


from echoplay.ui.icons import _draw_control_icon


class ButtonPointerState(QObject):
    """Track a single hovered button, including when Qt misses a leave event."""

    def __init__(self, parent):
        super().__init__(parent)
        self._hovered = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(30)
        self._hover_timer.timeout.connect(self._check_pointer)

    @staticmethod
    def _set_style_state(button, name, enabled):
        if bool(button.property(name)) != enabled:
            button.setProperty(name, enabled)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

    def _set_hovered(self, button):
        if button is not None and not button.isEnabled():
            button = None
        if button is self._hovered:
            return
        previous = self._hovered
        self._hovered = button
        if previous is not None and isValid(previous):
            self._set_style_state(previous, "pointerHover", False)
        if button is None:
            self._hover_timer.stop()
        else:
            self._set_style_state(button, "pointerHover", True)
            self._hover_timer.start()

    def _check_pointer(self):
        button = self._hovered
        position = QCursor.pos()
        target = QApplication.widgetAt(position)
        if button is not None and (not isValid(button) or not button.isVisible() or not button.isEnabled()
                                   or not button.rect().contains(button.mapFromGlobal(position))
                                   or target is None or not (target is button or button.isAncestorOf(target))):
            self._set_hovered(None)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind == QEvent.Type.Enter:
            self._set_hovered(button)
        elif kind in (QEvent.Type.Leave, QEvent.Type.Hide) and button is self._hovered:
            self._set_hovered(None)
        elif kind == QEvent.Type.EnabledChange and not button.isEnabled() and button is self._hovered:
            self._set_hovered(None)
        elif kind == QEvent.Type.Destroy and button is self._hovered:
            self._hovered = None
            self._hover_timer.stop()
        if kind in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress):
            keyboard = kind == QEvent.Type.FocusIn and event.reason() in (
                Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason,
            )
            self._set_style_state(button, "keyboardFocus", keyboard)
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            inside = button.rect().contains(event.position().toPoint())
            if inside:
                self._set_hovered(button)
            elif button is self._hovered:
                self._set_hovered(None)
            dragging = event.buttons() & Qt.MouseButton.LeftButton or event.button() == Qt.MouseButton.LeftButton
            if dragging and inside != button.underMouse():
                button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, inside)
                button.update()
        return False


class DiscoveryCard(QAbstractButton):
    def __init__(self, name, color, *, action=None):
        super().__init__()
        self.setText(name)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.tint = QColor(color)
        if not action:
            self.setEnabled(False)
            return
        self.setAccessibleName(f"{name}，{action}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def highlighted(self):
        return self.isEnabled() and (self.property("pointerHover") or self.hasFocus())

    def paintEvent(self, event):
        window = self.window()
        colors = window._theme_colors()
        excel = window.skin == "excel"
        dark = window.theme == "dark"
        ink = (self.tint.lighter(145) if dark else self.tint) if self.tint.isValid() else QColor(colors["accent"])
        hover = self.highlighted()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if excel:
            # ExcelControlBorders owns the shared edges, including hover.
            p.fillRect(self.rect(), colors["hover_color"] if hover or self.isDown() else QColor(colors["panel"]))
        else:
            fill = QColor(ink)
            fill.setAlpha((46 if self.isDown() else 32 if hover else 16) + (9 if dark else 0))
            if hover:
                _draw_rounded_outline(p, self, 10, QColor(colors["accent"]), fill)
            else:
                p.setBrush(fill)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(self.rect(), 10, 10)

        self._paint_content(p, colors, excel, ink)

    def _paint_content(self, p, colors, excel, ink):
        compact = self.width() < 165
        x = 10 if compact else 18
        if self.width() >= 135:
            p.save()
            p.translate(x, self.height() / 2 - 16)
            p.setPen(QPen(ink, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if self.text() == "Bilibili":
                p.drawRoundedRect(QRectF(1, 7, 30, 22), 5, 5)
                p.drawLine(9, 2, 14, 7)
                p.drawLine(23, 2, 18, 7)
                for eye in (10, 22):
                    p.drawLine(eye, 15, eye, 20)
            elif self.text() == "QQ音乐":
                p.drawLine(11, 24, 11, 8)
                p.drawLine(11, 8, 28, 4)
                p.drawLine(28, 4, 28, 20)
                p.setBrush(ink)
                for offset in (0, 17):
                    p.drawEllipse(QRectF(2 + offset, 21 if not offset else 17, 9, 7))
            else:
                for r in (14, 4):
                    p.drawEllipse(QPoint(16, 16), r, r)
                p.drawArc(7, 7, 18, 18, 95 * 16, 70 * 16)
                p.drawArc(7, 7, 18, 18, 275 * 16, 70 * 16)
            p.restore()
            x += 42 if compact else 48
        font = self.font()
        font.setPixelSize(14 if excel or compact else 17)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(colors["foreground"]))
        p.drawText(x, 0, self.width() - x, self.height(), Qt.AlignmentFlag.AlignVCenter, self.text())


class RecommendationCard(DiscoveryCard):
    playRequested = Signal()

    def __init__(self):
        super().__init__("", QColor(), action="打开")
        self.subtitle = ""
        self.target = None
        self.symbol = "playlist"
        self._play_pressed = False
        self._play_hovered = False

    def play_rect(self):
        return QRect(self.width() - 40, (self.height() - 36) // 2, 36, 36)

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove, QEvent.Type.HoverLeave, QEvent.Type.Hide):
            hovered = (kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove)
                       and self.play_rect().contains(event.position().toPoint()))
            if hovered != self._play_hovered:
                self._play_hovered = hovered
                self.update(self.play_rect())
        return super().event(event)

    def mousePressEvent(self, event):
        self._play_pressed = (event.button() == Qt.MouseButton.LeftButton
                              and self.play_rect().contains(event.position().toPoint()))
        if self._play_pressed:
            self.setDown(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._play_pressed and event.button() == Qt.MouseButton.LeftButton:
            self._play_pressed = False
            self.setDown(False)
            event.accept()
            if self.play_rect().contains(event.position().toPoint()):
                self.playRequested.emit()
            return
        super().mouseReleaseEvent(event)

    def _paint_content(self, p, colors, excel, ink):
        x = 8 if excel else 14
        if self.width() >= 130:
            p.save()
            p.translate(x, self.height() / 2 - 12)
            _draw_control_icon(p, self.symbol, ink)
            p.restore()
            x += 34
        width = max(0, self.play_rect().left() - x - 2)
        if self.property("pointerHover"):
            p.save()
            if self._play_hovered:
                inset = 5 if self._play_pressed else 4
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ink.darker(120) if self._play_pressed else ink)
                p.drawEllipse(QRectF(self.play_rect()).adjusted(inset, inset, -inset, -inset))
                ink = QColor("#ffffff")
            p.translate(self.play_rect().left() + 7, self.height() / 2 - 11)
            p.scale(22 / 24, 22 / 24)
            _draw_control_icon(p, "play", ink)
            p.restore()
        font = self.font()
        for text, offset, size, color in (
            (self.text(), -21, 13 if excel else 15, "foreground"),
            (self.subtitle, 1, 12, "muted"),
        ):
            font.setPixelSize(size)
            font.setBold(offset < 0)
            p.setFont(font)
            p.setPen(QColor(colors[color]))
            label = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, width)
            p.drawText(x, self.height() // 2 + offset, width, 20, Qt.AlignmentFlag.AlignVCenter, label)


class AddToLibraryButton(QPushButton):
    """Keep rounded hover borders even at fractional display scaling."""

    def set_in_library(self, saved):
        self.setText("✔" if saved else "+")
        self.setEnabled(not saved)
        self.setAccessibleName("已加入曲库" if saved else "加入曲库")
        self.update()

    def sizeHint(self):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        metrics = self.fontMetrics()
        content = QSize(max(metrics.horizontalAdvance("+"), metrics.horizontalAdvance("✔")),
                        metrics.height())
        return self.style().sizeFromContents(QStyle.ContentsType.CT_PushButton, option, content, self)

    def paintEvent(self, event):
        window = self.window()
        excel = getattr(window, "skin", "default") == "excel"
        if not hasattr(window, "_theme_colors"):
            return super().paintEvent(event)
        colors = window._theme_colors()
        if excel and self.isEnabled():
            super().paintEvent(event)
            painter = QPainter(self)
            WorksheetGridPen(painter, QColor(colors["border"])).vertical(1, 0, self.height())
            painter.end()
            return
        hovered = self.isEnabled() and (self.underMouse() or self.isDown())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if excel:
            # Keep the same cell background as the plus button.
            option = QStyleOptionButton()
            self.initStyleOption(option)
            option.text = ""
            option.state &= ~(QStyle.StateFlag.State_MouseOver |
                              QStyle.StateFlag.State_Sunken | QStyle.StateFlag.State_HasFocus)
            self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
            WorksheetGridPen(painter, QColor(colors["border"])).vertical(1, 0, self.height())
        else:
            background = colors["hover_color"] if hovered else QColor(colors["panel"])
            if not self.isEnabled():
                background = QColor("#343943" if window.theme == "dark" else "#e5e7eb")
            _draw_rounded_outline(painter, self, 10,
                                  QColor(colors["accent"] if hovered else colors["border"]), background)
        if self.isEnabled():
            painter.setFont(self.font())
            painter.setPen(QColor(colors["accent"]))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        else:
            # A light outline check matches the plus glyph's visual weight,
            # independent of the font's heavy checkmark or emoji fallback.
            painter.setPen(QPen(QColor(colors["muted"]), 1.6,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            center_x, center_y = self.width() / 2, self.height() / 2
            check = QPainterPath()
            check.moveTo(center_x - 5.5, center_y)
            check.lineTo(center_x - 1.5, center_y + 4)
            check.lineTo(center_x + 6, center_y - 4)
            painter.drawPath(check)
        painter.end()


def paint_rounded_outline(widget, corner_radius, color=None):
    painter = QPainter(widget)
    if color is None:
        color = widget.palette().color(QPalette.ColorRole.Highlight)
    _draw_rounded_outline(painter, widget, corner_radius, color)
    painter.end()


def paint_selection_checkbox(painter, indicator, palette, checked):
    box = QRectF(indicator).adjusted(1, 1, -1, -1)
    color = (palette.highlight() if checked else palette.placeholderText()).color()
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(color, 1))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(box, 3, 3)
    if checked:
        x, y = box.center().x(), box.center().y()
        mark = QPainterPath()
        mark.moveTo(x - 4, y)
        mark.lineTo(x - 1, y + 3)
        mark.lineTo(x + 4, y - 3)
        painter.setPen(QPen(color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(mark)
    painter.restore()


def _draw_rounded_outline(painter, widget, corner_radius, color, background=None):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    ratio = widget.devicePixelRatioF()
    width = max(1, round(ratio))
    pen = QPen(color, width)
    pen.setCosmetic(True)
    painter.setPen(pen)
    painter.setBrush(background if background is not None else Qt.BrushStyle.NoBrush)

    # Snap all four edges to the device pixel grid before centering the stroke.
    painter.scale(1 / ratio, 1 / ratio)
    transform = painter.deviceTransform()
    bounds = QRectF(0, 0, widget.width() * ratio, widget.height() * ratio)
    bounds = QRectF(transform.mapRect(bounds).toRect())
    half_width = width / 2
    bounds.adjust(half_width, half_width, -half_width, -half_width)
    radius = max(0, corner_radius * ratio - half_width)
    painter.drawRoundedRect(transform.inverted()[0].mapRect(bounds), radius, radius)
    painter.restore()


class ListPointerState(QObject):
    def __init__(self, listing):
        super().__init__(listing)
        self.index = QPersistentModelIndex()
        self._viewport = listing.viewport()
        self._viewport.setMouseTracking(True)
        self._viewport.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self._viewport.installEventFilter(self)
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(30)
        self._hover_timer.timeout.connect(self._check_pointer)

    def _set_index(self, index):
        if self.index != index:
            listing = self.parent()
            for item in (self.index, index):
                if item.isValid():
                    self._viewport.update(listing.visualRect(QModelIndex(item)))
            self.index = QPersistentModelIndex(index)
        if index.isValid():
            if not self._hover_timer.isActive():
                self._hover_timer.start()
        else:
            self._hover_timer.stop()

    def clear(self):
        self._set_index(QPersistentModelIndex())

    def _check_pointer(self):
        viewport = self._viewport
        global_pos = QCursor.pos()
        point = viewport.mapFromGlobal(global_pos)
        target = QApplication.widgetAt(global_pos)
        if (viewport.rect().contains(point) and target is not None
                and (target is viewport or viewport.isAncestorOf(target))):
            self._set_index(self.parent().indexAt(point))
        else:
            self.clear()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            self._set_index(self.parent().indexAt(event.position().toPoint()))
        elif event.type() == QEvent.Type.Enter:
            self._check_pointer()
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
            self.clear()
        return False


class PlaylistDestinationOptions(QListView):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("playlistDestinationOptions")
        self.keyboard_navigation = False
        self.pointer_rows = ListPointerState(self)

    def viewportEvent(self, event):
        if self.keyboard_navigation and event.type() in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            self.keyboard_navigation = False
            self.viewport().update()
        return super().viewportEvent(event)

    def keyPressEvent(self, event):
        self.pointer_rows.clear()
        self.keyboard_navigation = True
        super().keyPressEvent(event)
        self.viewport().update()

    def hideEvent(self, event):
        self.keyboard_navigation = False
        super().hideEvent(event)


class PlaylistDestinationDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        view = self.parent()
        option = QStyleOptionViewItem(option)
        highlighted = view.pointer_rows.index == index or (
            view.keyboard_navigation and bool(option.state & QStyle.StateFlag.State_Selected)
        )
        option.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver
                          | QStyle.StateFlag.State_HasFocus)
        if highlighted:
            option.state |= QStyle.StateFlag.State_MouseOver
        super().paint(painter, option, index)


class PlaylistDestinationCombo(QComboBox):
    def __init__(self, playlists, parent=None, *, default_label="全部歌曲", arrow_only=False):
        super().__init__(parent)
        self.setObjectName("playlistDestination")
        self._arrow_only = arrow_only
        view = PlaylistDestinationOptions(self)
        self.setView(view)
        self.setItemDelegate(PlaylistDestinationDelegate(view))
        self._pointer_state = ButtonPointerState(self)
        self.installEventFilter(self._pointer_state)
        if default_label is not None:
            self.addItem(default_label)
        for playlist_id, name in playlists:
            self.addItem(name, playlist_id)
        if arrow_only:
            self.setFixedWidth(30)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setProperty("pixelOutline", True)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.window().installEventFilter(self)

    def showPopup(self):
        if not self._arrow_only:
            super().showPopup()
            return

        self.view().window().setFixedWidth(self.parentWidget().width())
        # Qt can start the combo animation before the popup's Show event.
        effect = Qt.UIEffect.UI_AnimateCombo
        animated = QApplication.isEffectEnabled(effect)
        if animated:
            QApplication.setEffectEnabled(effect, False)
        try:
            super().showPopup()
        finally:
            if animated:
                QApplication.setEffectEnabled(effect, True)

    def eventFilter(self, watched, event):
        if self._arrow_only and event.type() == QEvent.Type.Show and watched is self.view().window():
            field = self.parentWidget()
            watched.move(field.mapToGlobal(QPoint(0, field.height())))
        return super().eventFilter(watched, event)

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        if not self._arrow_only:
            option.subControls &= ~QStyle.SubControl.SC_ComboBoxArrow
            painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
            if self.currentIndex() < 0 and self.placeholderText():
                option.currentText = self.placeholderText()
                option.palette.setColor(QPalette.ColorRole.ButtonText, option.palette.placeholderText().color())
            painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)

        x = self.width() - 15
        y = self.height() / 2
        chevron = QPainterPath()
        chevron.moveTo(x - 4, y - 2)
        chevron.lineTo(x, y + 2)
        chevron.lineTo(x + 4, y - 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        arrow_color = option.palette.placeholderText().color()
        if self._arrow_only and self.isEnabled() and (self.hasFocus() or self.property("pointerHover")):
            arrow_color = option.palette.highlight().color()
        painter.setPen(QPen(arrow_color, 1.5,
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(chevron)
        painter.end()


def _outline_theme_window(widget):
    window = widget.window()
    while window is not None and not hasattr(window, "_outline_colors"):
        parent = window.parentWidget()
        window = parent.window() if parent is not None else None
    return window


def _button_outline_style(button, window):
    colors = window._outline_colors
    excel = window.skin == "excel"
    name = button.objectName()
    hover_state = button.property("pointerHover")
    hovered = button.isEnabled() and (button.underMouse() if hover_state is None else hover_state)
    accent, border = colors["accent"], colors["border"]
    if isinstance(button, QToolButton):
        if excel:
            return None
        if name in ("skinOptionTile", "taskbarIconTile", "taskbarIconAdd"):
            if button.isChecked():
                return 14, accent
            return None if hovered else (14, border)
        if button.isChecked():
            return 9, accent
        return (9, border) if hovered else None
    if excel:
        if name in ("playlistAddButton", "searchButton", "playbackControlButton", "chartBackButton"):
            return None
        parent = button.parentWidget()
        while parent is not None and not parent.isWindow():
            if isinstance(parent, ExcelCellPanel):
                return None
            parent = parent.parentWidget()
    radius = 0 if excel else 10
    if name == "playlistAddButton":
        return 5, colors["badge"] if window.theme == "dark" else border
    if name == "playbackControlButton":
        if button.property("primaryTransport"):
            return 21, accent if button.isEnabled() else border
        keyboard_focus = button.hasFocus() and button.property("keyboardFocus")
        return (8, border) if hovered or keyboard_focus else None
    if name == "streamQualityOption" and not excel:
        radius = 8
    highlighted = button.isEnabled() and (hovered or button.isChecked() or name == "searchButton")
    return radius, accent if highlighted else border


def _paint_button_outline(button, surface):
    window = _outline_theme_window(button)
    if window is not None:
        outline = _button_outline_style(button, window)
        if outline is not None:
            radius, color = outline
            paint_rounded_outline(surface, radius, QColor(color))


class _OutlinedButton:
    def __init__(self, *args):
        super().__init__(*args)
        self.setProperty("pixelOutline", True)
        # A move can restore the hover state even if Qt missed an enter event.
        self.setMouseTracking(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        _paint_button_outline(self, self)


class OutlinedPushButton(_OutlinedButton, QPushButton):
    pass


class OutlinedToolButton(_OutlinedButton, QToolButton):
    pass


class _DialogControlOutline(QWidget):
    def __init__(self, control):
        super().__init__(control)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(control.rect())
        control.setProperty("pixelOutline", True)
        control.style().unpolish(control)
        control.style().polish(control)
        control.installEventFilter(self)
        self.show()

    def eventFilter(self, control, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(control.rect())
        elif event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange,
                              QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return super().eventFilter(control, event)

    def paintEvent(self, _event):
        control = self.parentWidget()
        if isinstance(control, QPushButton):
            _paint_button_outline(control, self)
        else:
            window = _outline_theme_window(control)
            if window is not None:
                role = "accent" if control.hasFocus() else "border"
                paint_rounded_outline(self, 0 if window.skin == "excel" else 10,
                                      QColor(window._outline_colors[role]))


class ControlAppearance(QObject):
    """Keep text cursors and dialog outlines consistent across skins."""

    _cursor_mouse_events = {QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease}
    _cursor_events = _cursor_mouse_events | {
        QEvent.Type.Enter, QEvent.Type.FocusIn, QEvent.Type.Show, QEvent.Type.EnabledChange,
        QEvent.Type.ReadOnlyChange, QEvent.Type.CursorChange,
    }

    def _update_text_cursor(self, widget, *, reapply=False):
        editor, target = text_input_surface(widget)
        if editor is None:
            return

        editable = editor.isEnabled() and not editor.isReadOnly()
        shape = Qt.CursorShape.IBeamCursor if editable else Qt.CursorShape.ArrowCursor
        if reapply or target.cursor().shape() != shape:
            target.setCursor(shape)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in self._cursor_events:
            reapply = kind == QEvent.Type.Enter or (
                kind in self._cursor_mouse_events and isinstance(watched, QWidget)
                and watched.rect().contains(event.position().toPoint())
            )
            self._update_text_cursor(watched, reapply=reapply)
        if (kind == QEvent.Type.Show and isinstance(watched, QDialog)
                and _outline_theme_window(watched) is self.parent()):
            for control in (*watched.findChildren(QPushButton), *watched.findChildren(QLineEdit),
                            *watched.findChildren(QComboBox)):
                if not control.property("pixelOutline"):
                    _DialogControlOutline(control)
        return False


def text_input_surface(widget):
    if isinstance(widget, QLineEdit):
        return widget, widget
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return widget, widget.viewport()
    if isinstance(widget, QWidget):
        parent = widget.parentWidget()
        if isinstance(parent, (QPlainTextEdit, QTextEdit)) and parent.viewport() is widget:
            return parent, widget
    return None, None


class PlainTextInput(QPlainTextEdit):
    """Hide the placeholder while an input method is composing text."""

    def __init__(self, placeholder, parent=None):
        super().__init__(parent)
        self._placeholder = placeholder
        self.setPlaceholderText(placeholder)

    def inputMethodEvent(self, event):
        composing = bool(event.preeditString())
        if composing and self.placeholderText():
            self.setPlaceholderText("")
        super().inputMethodEvent(event)
        if not composing and not self.placeholderText():
            self.setPlaceholderText(self._placeholder)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if not self.placeholderText():
            self.setPlaceholderText(self._placeholder)


class SearchInput(QLineEdit):
    compositionChanged = Signal(bool)

    def __init__(self, *args):
        super().__init__(*args)
        self.setProperty("pixelOutline", True)

    def inputMethodEvent(self, event):
        super().inputMethodEvent(event)
        self.compositionChanged.emit(bool(event.preeditString()))

    def paintEvent(self, event):
        super().paintEvent(event)
        window = _outline_theme_window(self)
        if window is not None and window.skin != "excel":
            role = "accent" if self.hasFocus() else "border"
            paint_rounded_outline(self, 10, QColor(window._outline_colors[role]))


class _ShortcutConflictHint(QLabel):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.window().skin != "excel":
            paint_rounded_outline(self, 10, self.palette().color(self.foregroundRole()))


class _ShortcutFocusOutline(QWidget):
    def paintEvent(self, event):
        field = self.parentWidget()
        if field.hasFocus() and not field.property("windowsConflict") and self.window().skin != "excel":
            paint_rounded_outline(self, 10)


class ShortcutEditor(QKeySequenceEdit):
    conflictChanged = Signal()

    def __init__(self):
        super().__init__()
        self._line_edit = self.findChild(QLineEdit)
        self._original_margins = self._line_edit.textMargins()
        self._focus_outline = _ShortcutFocusOutline(self._line_edit)
        self._focus_outline.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._hint = _ShortcutConflictHint("与windows快捷键冲突", self._line_edit)
        self._hint.setObjectName("shortcutConflictHint")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._hint.setContentsMargins(0, 0, 8, 0)
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._hint.hide()

    def has_windows_conflict(self):
        return not self._hint.isHidden()

    def set_windows_conflict(self, conflict):
        if self.has_windows_conflict() == conflict:
            return
        self._hint.setVisible(conflict)
        self._line_edit.setProperty("windowsConflict", conflict)
        self._line_edit.style().unpolish(self._line_edit)
        self._line_edit.style().polish(self._line_edit)
        self._line_edit.update()
        self._focus_outline.update()
        self._layout_overlays()
        self.setAccessibleDescription(self._hint.text() if conflict else "")
        self.conflictChanged.emit()

    def _layout_overlays(self):
        width = self._hint.fontMetrics().horizontalAdvance(self._hint.text()) if self.has_windows_conflict() else 0
        self._focus_outline.setGeometry(self._line_edit.rect())
        self._hint.setGeometry(self._line_edit.rect())
        margins = self._original_margins
        self._line_edit.setTextMargins(margins.left(), margins.top(), margins.right() + width, margins.bottom())

    def eventFilter(self, watched, event):
        if getattr(self, "_hint", None) is not None and watched is self._line_edit:
            if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.StyleChange):
                self._layout_overlays()
            elif event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self._focus_outline.update()
        return super().eventFilter(watched, event)


class RecentSearchPopup(QListView):
    """Show search options without a native popup's mouse grab or focus transfer."""
    keywordSelected = Signal(str)
    keywordDeleteRequested = Signal(str)
    clearHistoryRequested = Signal()
    dismissedByKeyboard = Signal()

    def __init__(self, anchor, parent, *, allow_delete=True):
        super().__init__(parent)
        self.anchor = anchor
        self.allow_delete = allow_delete
        self.header = None
        self.setObjectName("recentSearchKeywords")
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pressed.connect(self._choose)
        self.delete_button = QToolButton(self.viewport())
        self.delete_button.setObjectName("recentSearchDeleteButton")
        self.delete_button.setText("\u00d7")
        self.delete_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.delete_button.setIconSize(QSize(18, 18))
        self.delete_button.setAccessibleName("\u5220\u9664\u8be5\u641c\u7d22\u5173\u952e\u8bcd")
        self.delete_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.clicked.connect(self._delete_hovered_keyword)
        self._delete_keyword = None
        self.delete_button.hide()
        if self.allow_delete:
            self.header = QWidget(self)
            self.header.setFixedHeight(28)
            header_layout = QHBoxLayout(self.header)
            header_layout.setContentsMargins(8, 0, 8, 0)
            title = QLabel("搜索历史", self.header)
            title.setObjectName("recentSearchTitle")
            header_layout.addWidget(title)
            header_layout.addStretch()
            clear_button = QToolButton(self.header)
            clear_button.setObjectName("recentSearchClearButton")
            clear_button.setText("清除全部")
            clear_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
            clear_button.clicked.connect(self.clearHistoryRequested.emit)
            header_layout.addWidget(clear_button)
            self.setViewportMargins(0, self.header.height(), 0, 0)
        self.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.header is not None:
            viewport = self.viewport().geometry()
            height = self.header.height()
            self.header.setGeometry(viewport.left(), viewport.top() - height, viewport.width(), height)

    def show_below_input(self):
        if self.isVisible() or self.model().rowCount() == 0:
            return
        top = self.anchor.mapTo(self.parentWidget(), QPoint(0, self.anchor.height()))
        self.setGeometry(top.x(), top.y(), self.anchor.width(), self._popup_height(top.y()))
        self.clearSelection()
        self.setCurrentIndex(self.model().index(-1, 0))
        self.show()
        self.raise_()

    def refresh_after_deletion(self):
        self.delete_button.hide()
        self._delete_keyword = None
        if not self.model().rowCount():
            self.hide()
            return
        self.resize(self.width(), self._popup_height(self.y()))
        self.doItemsLayout()
        self.viewport().update()

    def _popup_height(self, top):
        row_height = max(28, self.sizeHintForRow(0))
        header_height = self.header.height() if self.header is not None else 0
        full_height = header_height + row_height * self.model().rowCount() + 2 * self.frameWidth() + 8
        available_height = self.parentWidget().height() - top
        return max(0, min(full_height, available_height))

    def _show_delete_button(self, position):
        if not self.allow_delete:
            return
        index = self.indexAt(position)
        if not index.isValid():
            self.delete_button.hide()
            self._delete_keyword = None
            return
        self._delete_keyword = index.data()
        row = self.visualRect(index)
        self.delete_button.setGeometry(row.right() - 28, row.center().y() - 12, 24, 24)
        self.delete_button.show()
        self.delete_button.raise_()

    def _delete_hovered_keyword(self):
        keyword = self._delete_keyword
        if keyword is not None:
            self.keywordDeleteRequested.emit(keyword)

    def showEvent(self, event):
        QApplication.instance().installEventFilter(self)
        super().showEvent(event)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.delete_button.hide()
        self._delete_keyword = None
        super().hideEvent(event)

    def _choose(self, index):
        keyword = index.data()
        self.hide()
        if keyword:
            self.keywordSelected.emit(keyword)

    def _dismiss_after_focus_change(self):
        if self.anchor.hasFocus() or not self.isVisible():
            return
        focus = QApplication.focusWidget()
        if focus is self or (focus is not None and self.isAncestorOf(focus)):
            return
        self.hide()

    def eventFilter(self, watched, event):
        if not self.isVisible():
            return False
        kind = event.type()
        if kind in (QEvent.Type.MouseMove, QEvent.Type.HoverMove) and isinstance(watched, QWidget):
            # Hover events propagate from the viewport to its parents. Decide
            # by pointer position, not event recipient, so those events cannot
            # immediately hide the button just shown for the hovered row.
            global_pos = watched.mapToGlobal(event.position().toPoint())
            position = self.viewport().mapFromGlobal(global_pos)
            if self.viewport().rect().contains(position):
                self._show_delete_button(position)
            else:
                self.delete_button.hide()
                self._delete_keyword = None
        if kind == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
            # Native Windows input first passes through QWindow before Qt
            # routes it to a child widget. It is not an outside click yet.
            inside_list = watched is self or (isinstance(watched, QWidget) and self.isAncestorOf(watched))
            inside_input = watched is self.anchor
            if not inside_list and not inside_input:
                self.hide()
        elif watched is self.anchor and kind == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.hide()
                self.dismissedByKeyboard.emit()
                return True
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                row = self.currentIndex().row()
                step = 1 if event.key() == Qt.Key.Key_Down else -1
                if row < 0 and step < 0:
                    row = 0
                row = (row + step) % self.model().rowCount()
                self.setCurrentIndex(self.model().index(row, 0))
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
                self._choose(self.currentIndex())
                return True
        elif kind == QEvent.Type.ApplicationDeactivate or (watched is self.anchor and kind == QEvent.Type.Hide):
            self.hide()
        elif watched is self.anchor and kind == QEvent.Type.FocusOut:
            # Native mouse focus changes can precede the list's press event.
            # Let that event select its keyword before considering dismissal.
            QTimer.singleShot(0, self._dismiss_after_focus_change)
        elif watched is self.parentWidget() and kind == QEvent.Type.Resize:
            self.hide()
        return False


class ThemeToggle(QWidget):
    themeChanged = Signal(str)

    def __init__(self, theme: str, parent=None):
        super().__init__(parent)
        self._theme = theme
        self._offset = self._target_offset(theme)
        self._animation = QPropertyAnimation(self, b"offset", self)
        self._animation.setDuration(220)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.setFixedSize(76, 36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("切换亮色或暗色模式")
        self._update_tooltip()

    @Property(float)
    def offset(self) -> float:
        return self._offset

    @offset.setter
    def offset(self, value: float):
        self._offset = value
        self.update()

    def set_theme(self, theme: str):
        if theme == self._theme:
            return
        self._theme = theme
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(self._target_offset(theme))
        self._animation.start()
        self._update_tooltip()
        self.themeChanged.emit(theme)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_theme("dark" if self._theme == "light" else "light")
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.set_theme("dark" if self._theme == "light" else "light")
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        dark = self._theme == "dark"
        track = QColor("#293548" if dark else "#e7ebf3")
        knob = QColor("#586fe8" if dark else "#ffffff")
        active_icon = QColor("#ffffff" if dark else "#d69a18")
        inactive_icon = QColor("#8190a4" if dark else "#9aa3b2")

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 17, 17)
        self._draw_sun(painter, 18, 18, inactive_icon)
        self._draw_moon(painter, 58, 18, inactive_icon, track)
        painter.setBrush(knob)
        painter.drawEllipse(round(self._offset), 3, 30, 30)
        icon_x = round(self._offset) + 15
        if dark:
            self._draw_moon(painter, icon_x, 18, active_icon, knob)
        else:
            self._draw_sun(painter, icon_x, 18, active_icon)
        painter.end()

    @staticmethod
    def _target_offset(theme: str) -> float:
        return 43.0 if theme == "dark" else 3.0

    @staticmethod
    def _draw_sun(painter: QPainter, x: int, y: int, color: QColor):
        painter.save()
        painter.setPen(color)
        painter.setBrush(color)
        painter.drawEllipse(x - 4, y - 4, 8, 8)
        for angle in range(0, 360, 45):
            painter.save()
            painter.translate(x, y)
            painter.rotate(angle)
            painter.drawLine(0, -7, 0, -10)
            painter.restore()
        painter.restore()

    @staticmethod
    def _draw_moon(
        painter: QPainter, x: int, y: int, color: QColor, cutout: QColor
    ):
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(x - 6, y - 6, 12, 12)
        painter.setBrush(cutout)
        painter.drawEllipse(x - 1, y - 8, 11, 11)
        painter.restore()

    def _update_tooltip(self):
        mode = "暗色" if self._theme == "dark" else "亮色"
        self.setToolTip(f"当前为{mode}模式，点击切换")


class ExcelSheetStack(QStackedWidget):
    cell_height = 28

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("excelGridEnabled"):
            return

        background = QColor(self.property("excelSheetColor"))
        painter = QPainter(self)
        painter.fillRect(self.rect(), background)
        # Borders belong to scrolling rows, never to a stationary page grid.
        painter.end()


def worksheet_column_edges(width, columns=12):
    return tuple((width * index + columns // 2) // columns for index in range(columns + 1))


class WorksheetGridPen:
    """Paint the last device pixel before a shared worksheet edge."""

    def __init__(self, painter, color):
        self.painter = painter
        self.color = color
        self.transform = painter.deviceTransform()

    def vertical(self, edge, top, bottom, width=1, *, inside=False):
        scale = self.transform.m11()
        origin = self.transform.dx()
        pixels = round(width * scale) if width > 1 else 1
        start = round(edge * scale + origin) - (0 if inside else pixels)
        self.painter.fillRect(QRectF((start - origin) / scale, top, pixels / scale, bottom - top), self.color)

    def horizontal(self, edge, left, right, width=1, *, inside=False):
        scale = self.transform.m22()
        origin = self.transform.dy()
        pixels = round(width * scale) if width > 1 else 1
        start = round(edge * scale + origin) - (0 if inside else pixels)
        self.painter.fillRect(QRectF(left, (start - origin) / scale, right - left, pixels / scale), self.color)


def _paint_empty_worksheet_grid(listing, painter, region):
    viewport = listing.viewport()
    painter.setClipRegion(region)
    painter.fillRect(viewport.rect(), QColor(listing.property("sheetColor")))
    grid = WorksheetGridPen(painter, QColor(listing.property("gridColor")))
    for x in listing.property("worksheetColumns") or ():
        grid.vertical(x + 1, 0, viewport.height())
    height = ExcelSheetStack.cell_height
    for y in range(height, viewport.height() + 1, height):
        grid.horizontal(y, 0, viewport.width())
    return grid


class ExcelPageGrid(QGridLayout):
    """Use Qt's row geometry and the worksheet's shared column geometry."""

    def __init__(self, parent, scroll_area):
        super().__init__(parent)
        self.scroll_area = scroll_area
        self.column_edges = None
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(0)

    def set_column_edges(self, edges):
        if edges != self.column_edges:
            self.column_edges = edges
            self._layout_columns()

    def cellRect(self, row, column):
        rect = super().cellRect(row, column)
        if self.column_edges is not None:
            left, right = self.column_edges[column:column + 2]
            rect.setX(left)
            rect.setWidth(right - left)
        return rect

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout_columns()

    def _layout_columns(self):
        if self.column_edges is None:
            return
        for index in range(self.count()):
            item = self.itemAt(index)
            widget = item.widget()
            if item.isEmpty() or widget is self.scroll_area:
                continue
            _, column, _, span = self.getItemPosition(index)
            left = self.column_edges[column]
            right = self.column_edges[column + span]
            rect = item.geometry()
            widget.setGeometry(left, rect.y(), right - left, rect.height())


class ExcelCellPanel(QWidget):
    """A worksheet region that places controls on shared pixel boundaries."""

    def __init__(self, row_heights, columns=12, parent=None):
        super().__init__(parent)
        self.column_count = columns
        self._column_edges = None
        self._cells = {}
        self._set_row_heights(row_heights)

    def _set_row_heights(self, row_heights):
        self.row_edges = [0]
        for height in row_heights:
            self.row_edges.append(self.row_edges[-1] + height)
        self.setFixedHeight(self.row_edges[-1])

    @property
    def column_edges(self):
        if self._column_edges is not None:
            return self._column_edges
        return worksheet_column_edges(self.width(), self.column_count)

    def set_column_edges(self, edges):
        edges = tuple(edges)
        if edges != self._column_edges:
            self._column_edges = edges
            self.setMaximumWidth(edges[-1])
            self.updateGeometry()
            self._layout_cells()
            self.update()

    def sizeHint(self):
        width = self._column_edges[-1] if self._column_edges is not None else 0
        return QSize(width, self.height())

    def minimumSizeHint(self):
        return QSize(0, self.height())

    def set_cells(self, cells, *, row_heights=None):
        self._cells = cells
        for widget in cells:
            if widget.parentWidget() is not self:
                visible = not widget.isHidden()
                widget.setParent(self)
                widget.setVisible(visible)
        if row_heights is not None:
            self._set_row_heights(row_heights)
        self._layout_cells()
        self.update()

    def cell_rect(self, row, column, rows=1, columns=1):
        edges = self.column_edges
        return QRect(edges[column], self.row_edges[row],
                     edges[column + columns] - edges[column],
                     self.row_edges[row + rows] - self.row_edges[row])

    def cell_rect_for(self, widget):
        cell = self._cells.get(widget)
        return self.cell_rect(*cell) if cell is not None else None

    def _layout_cells(self):
        for widget in self._cells:
            rect = self.cell_rect_for(widget).adjusted(0, 0, -1, -1)
            # Fixed-size controls are centered; fields can use the whole cell.
            width = min(rect.width(), widget.maximumWidth())
            height = min(rect.height(), widget.maximumHeight())
            rect.adjust((rect.width() - width) // 2, (rect.height() - height) // 2, 0, 0)
            widget.setGeometry(rect.x(), rect.y(), width, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_cells()

    def paintEvent(self, _event):
        painter = QPainter(self)
        base = self.palette().base().color()
        grid = WorksheetGridPen(painter, QColor(self.property("excelGridColor")))
        painter.fillRect(self.rect(), base)
        for y in self.row_edges[1:]:
            grid.horizontal(y, 0, self.width())
        for x in self.column_edges[1:]:
            grid.vertical(x, 0, self.height())
        for row, column, rows, columns in self._cells.values():
            if rows != 1 or columns != 1:
                rect = self.cell_rect(row, column, rows, columns)
                painter.fillRect(rect.adjusted(0, 0, -1, -1), base)
        painter.end()


class SettingsOptionTile(OutlinedToolButton):
    def _content_rects(self, option):
        icon_size = QSize(0, 0) if option.icon.isNull() else option.icon.actualSize(option.iconSize)
        text_height = option.fontMetrics.height()
        gap = 5 if not icon_size.isEmpty() else 0
        top = (self.height() - icon_size.height() - gap - text_height) // 2
        icon = QRect((self.width() - icon_size.width()) // 2, top,
                     icon_size.width(), icon_size.height())
        text = QRect(0, top + icon_size.height() + gap, self.width(), text_height)
        return icon, text

    def paintEvent(self, event):
        if not isinstance(self.parentWidget(), ExcelCellPanel):
            super().paintEvent(event)
            return
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        icon_rect, text_rect = self._content_rects(option)
        background = QStyleOptionToolButton(option)
        background.icon = QIcon()
        background.text = ""
        painter = QPainter(self)
        self.style().drawComplexControl(QStyle.ComplexControl.CC_ToolButton, background, painter, self)
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        option.icon.paint(painter, icon_rect, Qt.AlignmentFlag.AlignCenter, mode)
        self.style().drawItemText(painter, text_rect, Qt.AlignmentFlag.AlignCenter, option.palette,
                                  self.isEnabled(), option.text, QPalette.ColorRole.ButtonText)
        painter.end()


class WorksheetEdge(QWidget):
    def __init__(self, parent, *, horizontal=False):
        super().__init__(parent)
        self.horizontal = horizontal
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        color = QColor(self.property("gridColor"))
        if not color.isValid():
            return
        painter = QPainter(self)
        grid = WorksheetGridPen(painter, color)
        if self.horizontal:
            grid.horizontal(self.height(), 0, self.width())
        else:
            grid.vertical(self.width(), 0, self.height())
        painter.end()


class ExcelPlaybackCell(QFrame):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        grid.vertical(self.width(), 0, self.height())
        grid.horizontal(self.height(), 0, self.width())
        painter.end()


class SidebarResizeHandle(QWidget):
    width_requested = Signal(int)

    def __init__(self, sidebar):
        super().__init__(sidebar)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setToolTip("拖动调整侧栏宽度")
        self._drag_start = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = (event.globalPosition().x(), self.parentWidget().width())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start is not None:
            start_x, start_width = self._drag_start
            self.width_requested.emit(round(start_width + event.globalPosition().x() - start_x))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            self._drag_start = None
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class ExcelSidebar(QFrame):
    def __init__(self, playlist, add_playlist_button):
        super().__init__()
        self.playlist = playlist
        self.add_playlist_button = add_playlist_button
        self.column_separator = WorksheetEdge(self)
        self.column_separator.hide()
        self.resize_handle = SidebarResizeHandle(self)

    def set_worksheet_grid(self, enabled, grid_color):
        self.setProperty("excelCells", enabled)
        self.setProperty("gridColor", grid_color)
        self.column_separator.setProperty("gridColor", grid_color)
        self.column_separator.setVisible(enabled)
        self.column_separator.raise_()
        self.resize_handle.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.column_separator.setGeometry(self.width() - 1, 0, 1, self.height())
        self.resize_handle.setGeometry(self.width() - 5, 0, 5, self.height())

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("excelCells"):
            return
        painter = QPainter(self)
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        for y in range(ExcelSheetStack.cell_height, self.height() + 1, ExcelSheetStack.cell_height):
            grid.horizontal(y, 0, self.width())
        divider = self.property("firstColumnWidth") or self.width() // 2
        last = self.playlist if self.add_playlist_button.isHidden() else self.add_playlist_button
        start = last.mapTo(self, QPoint(0, last.height())).y()
        grid.vertical(divider, start, self.height())
        painter.end()


class ExcelControlBorders(QWidget):
    """Draw adjacent controls on the worksheet's shared cell edges."""

    def __init__(self, parent, cells, page_grids, playlist, create_playlist, settings_scroll, selection_groups,
                 discovery_cards):
        super().__init__(parent)
        self.cells = cells
        self.page_grids = page_grids
        self.grid_containers = {grid.parentWidget() for grid in page_grids}
        self.discovery_cards = discovery_cards
        self.playlist = playlist
        self.create_playlist = create_playlist
        self.settings_viewport = settings_scroll.viewport()
        self.selection_groups = selection_groups
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(parent.rect())
        for widget in (parent, *cells, *discovery_cards, playlist, playlist.viewport(), create_playlist,
                       self.settings_viewport, settings_scroll.widget()):
            widget.installEventFilter(self)
        playlist.verticalScrollBar().valueChanged.connect(lambda *_: self.update())
        playlist.model().rowsInserted.connect(lambda *_: self.update())
        playlist.model().rowsRemoved.connect(lambda *_: self.update())
        settings_scroll.verticalScrollBar().valueChanged.connect(lambda *_: self.update())
        QApplication.instance().focusChanged.connect(self._on_focus_changed)
        for group in selection_groups:
            group.buttonToggled.connect(lambda *_: self.update())
        self.hide()

    def _on_focus_changed(self, _old, _new):
        if isValid(self.settings_viewport) and self.settings_viewport.isVisible():
            self.update()

    def eventFilter(self, watched, event):
        if isinstance(watched, DiscoveryCard) and event.type() in (
                QEvent.Type.DynamicPropertyChange, QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide):
            if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
                self.setGeometry(watched.rect())
            self.update()
        return super().eventFilter(watched, event)

    @staticmethod
    def _draw_border(painter, rect, color, width=1, *, draw_top=True):
        if width == 1:
            grid = WorksheetGridPen(painter, color)
            if draw_top:
                grid.horizontal(rect.top() + 1, rect.left(), rect.right() + 1)
            grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)
            grid.vertical(rect.left() + 1, rect.top(), rect.bottom() + 1)
            grid.vertical(rect.right() + 1, rect.top(), rect.bottom() + 1)
            return
        grid = WorksheetGridPen(painter, color)
        if draw_top:
            grid.horizontal(rect.top(), rect.left(), rect.right() + 1, width, inside=True)
        grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1, width)
        grid.vertical(rect.left(), rect.top(), rect.bottom() + 1, width, inside=True)
        grid.vertical(rect.right() + 1, rect.top(), rect.bottom() + 1, width)

    def _cell_rect(self, widget):
        panel = widget.parentWidget()
        if isinstance(panel, ExcelCellPanel):
            cell = panel.cell_rect_for(widget)
            if cell is not None:
                # The title widget is inset from the grid; outline the cell itself.
                return cell.translated(panel.mapTo(self.parentWidget(), QPoint())).adjusted(-1, -1, 0, 0)
        return QRect(widget.mapTo(self.parentWidget(), QPoint()), widget.size()).adjusted(-1, -1, 0, 0)

    def _draw_selection(self, painter, rect, accent, *, draw_top=True):
        self._draw_border(painter, rect, accent, 2, draw_top=draw_top)
        handle = QRect(rect.right() - 3, rect.bottom() - 3, 6, 6)
        painter.fillRect(handle.adjusted(-1, -1, 1, 1), self.palette().base().color())
        painter.fillRect(handle, accent)

    def paintEvent(self, event):
        painter = QPainter(self)
        grid_pen = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        for grid in self.page_grids:
            if not grid.parentWidget().isVisible():
                continue
            origin = grid.parentWidget().mapTo(self.parentWidget(), QPoint())
            for index in range(grid.count()):
                item = grid.itemAt(index)
                # Nested grids paint their own cell edges.
                if item.isEmpty() or item.widget() is grid.scroll_area or item.widget() in self.grid_containers:
                    continue
                rect = item.geometry().translated(origin)
                grid_pen.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)
                grid_pen.vertical(rect.right() + 1, rect.top(), rect.bottom() + 1)
        border = QColor(self.property("controlBorderColor"))
        for widget in self.cells:
            if widget.isVisible():
                self._draw_border(painter, self._cell_rect(widget), border)

        if self.playlist.isVisible() and self.playlist.count():
            viewport = self.playlist.viewport()
            origin = viewport.mapTo(self.parentWidget(), QPoint())
            clip = QRect(origin, viewport.size()).adjusted(-1, -1, 0, 0)
            painter.save()
            painter.setClipRect(clip)
            first = max(0, self.playlist.indexAt(QPoint(1, 0)).row())
            for row in range(first, self.playlist.count()):
                item = self.playlist.visualItemRect(self.playlist.item(row))
                if item.top() >= viewport.height():
                    break
                rect = item.translated(origin).adjusted(-1, -1, 0, 0)
                self._draw_border(painter, rect, border)
            painter.restore()

        accent = QColor(self.property("selectionBorderColor"))
        for card in self.discovery_cards:
            if card.isVisible() and card.highlighted():
                self._draw_border(painter, self._cell_rect(card), accent)
        if self.create_playlist.isVisible():
            self._draw_selection(painter, self._cell_rect(self.create_playlist), accent)
        if self.settings_viewport.isVisible():
            origin = self.settings_viewport.mapTo(self.parentWidget(), QPoint())
            painter.setClipRect(QRect(origin, self.settings_viewport.size()).adjusted(-1, 0, 0, 0))
            for group in self.selection_groups:
                selected = group.checkedButton()
                if selected is not None and selected.isVisible() and self.settings_viewport.isAncestorOf(selected):
                    self._draw_selection(painter, self._cell_rect(selected), accent)
            conflict_color = QColor(self.property("shortcutConflictColor"))
            conflict_rects = [
                self._cell_rect(editor) for editor in self.settings_viewport.findChildren(ShortcutEditor)
                if editor.isVisible() and editor.has_windows_conflict()
            ]
            bottom_edges = {(rect.left(), rect.right(), rect.bottom()) for rect in conflict_rects}
            for rect in conflict_rects:
                # The upper cell's bottom border already covers the shared edge.
                draw_top = (rect.left(), rect.right(), rect.top()) not in bottom_edges
                self._draw_selection(painter, rect, conflict_color, draw_top=draw_top)
            focused = QApplication.focusWidget()
            while focused is not None and self.settings_viewport.isAncestorOf(focused):
                if isinstance(focused, ShortcutEditor):
                    if not focused.has_windows_conflict():
                        self._draw_selection(painter, self._cell_rect(focused), accent)
                    break
                focused = focused.parentWidget()
        painter.end()


class ExcelSheetRowHeader(QWidget):
    row_height = ExcelSheetStack.cell_height

    def __init__(self, parent=None, *, first_row=2):
        super().__init__(parent)
        self.setObjectName("excelRowHeader")
        self.setFixedWidth(28)
        self.first_row = first_row

    def set_first_row(self, first_row):
        if self.first_row != first_row:
            self.first_row = first_row
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        background = QColor(self.property("excelSheetColor"))
        grid_color = QColor(self.property("excelGridColor"))
        text_color = QColor(self.property("excelTextColor"))
        painter = QPainter(self)
        painter.fillRect(self.rect(), background)
        grid = WorksheetGridPen(painter, grid_color)
        grid.vertical(self.width(), 0, self.height())
        for row, y in enumerate(range(0, self.height(), self.row_height), self.first_row):
            grid.horizontal(y + self.row_height, 0, self.width())
            painter.setPen(text_color)
            painter.drawText(0, y, self.width() - 1, self.row_height - 1,
                             Qt.AlignmentFlag.AlignCenter, str(row))
        painter.end()


class ExcelRibbonImage(QLabel):
    # Source coordinates shared by the two ribbon images.
    _HEADER_EXCLUSIONS = (QRectF(1008, 6, 570, 60), QRectF(2284, 12, 257, 49))
    _RIBBON_END = QRect(2496, 114, 64, 165)

    def __init__(self, light_image_path: Path, dark_image_path: Path, parent=None):
        super().__init__(parent)
        self.setObjectName("excelRibbonImage")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.setMinimumWidth(0)
        self.setScaledContents(False)
        self._theme_pixmaps = {
            "light": QPixmap(str(light_image_path)),
            "dark": QPixmap(str(dark_image_path)),
        }
        for theme, pixmap in self._theme_pixmaps.items():
            if pixmap.isNull():
                image_path = (
                    light_image_path if theme == "light" else dark_image_path
                )
                raise RuntimeError(f"无法读取 Excel 功能区图片：{image_path}")
        self._source_pixmap = self._theme_pixmaps["light"]
        self._current_theme = "light"
        self._display_width = self._source_pixmap.width()
        self._device_ratio = 1.0
        self._update_pixmap()

    def set_theme(self, theme: str):
        if theme not in self._theme_pixmaps:
            raise ValueError(f"Unknown Excel ribbon theme: {theme}")
        if theme == self._current_theme:
            return
        self._current_theme = theme
        self._source_pixmap = self._theme_pixmaps[theme]
        self._update_pixmap()

    def _update_pixmap(self):
        # Scale to the full-screen content width, never to the current widget
        # width. A smaller window clips the right edge without shrinking it.
        ratio = self._device_ratio
        display_pixels = max(1, int(self._display_width * ratio))
        width = min(display_pixels, *(p.width() for p in self._theme_pixmaps.values()))
        pixmap = self._source_pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(ratio)
        tallest = max(ceil(width * p.height() / p.width()) for p in self._theme_pixmaps.values())
        height = ceil(tallest / ratio)
        self.setFixedHeight(height)
        self.setPixmap(pixmap)

    def set_display_width(self, width: int, device_ratio: float):
        width = max(1, width)
        if (width, device_ratio) != (self._display_width, self._device_ratio):
            self._display_width = width
            self._device_ratio = device_ratio
            self._update_pixmap()

    def _fit_full_width(self):
        window = self.window()
        # A maximized system frame can still occupy a few pixels of work area.
        return window.isFullScreen() or (
            window.isMaximized() and window.frameGeometry().width() >= self._display_width
        )

    def title_band_metrics(self):
        width = self.pixmap().deviceIndependentSize().width()
        if self._fit_full_width():
            width = min(width, self.width())
        return round(width), width / self._source_pixmap.width()

    def paintEvent(self, event):
        pixmap = self.pixmap()
        size = pixmap.deviceIndependentSize()
        fit = self._fit_full_width() and self.width() < size.width()
        width = self.width() if fit else size.width()
        height = size.height() * width / size.width()
        if not fit:
            super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if fit:
            painter.drawPixmap(QRectF(0, 0, width, height), pixmap, QRectF(pixmap.rect()))

        source = self._source_pixmap
        scale_x = width / source.width()
        scale_y = height / source.height()
        for area in self._HEADER_EXCLUSIONS:
            target = QRectF(area.x() * scale_x, area.y() * scale_y,
                            area.width() * scale_x, area.height() * scale_y)
            if target.left() < self.width():
                # Repeat the clear top row to retain the image's horizontal background gradient.
                top_row = QRectF(area.x(), 0, area.width(), 1)
                painter.drawPixmap(target, source, top_row)
        if not fit and self.width() < size.width():
            self._paint_ribbon_end(painter, pixmap)
        painter.end()

    def _paint_ribbon_end(self, painter, pixmap):
        area = self._RIBBON_END
        x_scale = pixmap.width() / self._source_pixmap.width()
        y_scale = pixmap.height() / self._source_pixmap.height()
        pixels = QRectF(area.x() * x_scale, area.y() * y_scale,
                        area.width() * x_scale, area.height() * y_scale)
        ratio = pixmap.devicePixelRatio()
        width = pixels.width() / ratio
        target = QRectF(self.width() - width, pixels.y() / ratio, width, pixels.height() / ratio)
        painter.drawPixmap(target, pixmap, pixels)


class WorksheetScrollMixin:
    """Keep scrollable cells on the same row boundaries as the frozen menu."""

    def set_worksheet_scroll(self, enabled):
        self._worksheet_scroll = enabled
        self._scroll_animation.stop()
        self._align_worksheet_viewport()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._align_worksheet_viewport()

    def _align_worksheet_viewport(self):
        if not getattr(self, "_worksheet_scroll", False):
            self.setViewportMargins(0, 0, 0, 0)
            return
        height = self.contentsRect().height()
        # A partial viewport row would leave a partial-row offset at the bottom.
        self.setViewportMargins(0, 0, 0, height % ExcelSheetStack.cell_height)
        self._align_worksheet_scroll()

    def _align_worksheet_scroll(self):
        if getattr(self, "_worksheet_scroll", False):
            bar = self.verticalScrollBar()
            height = ExcelSheetStack.cell_height
            row = (bar.value() + height // 2) // height
            offset = min(row, bar.maximum() // height) * height
            if offset != bar.value():
                bar.setValue(offset)

    def _move_worksheet_row(self, action):
        if not getattr(self, "_worksheet_scroll", False):
            return
        bar = self.verticalScrollBar()
        height = ExcelSheetStack.cell_height
        if action == QAbstractSlider.SliderAction.SliderSingleStepAdd.value:
            bar.setSliderPosition(bar.value() + height)
        elif action == QAbstractSlider.SliderAction.SliderSingleStepSub.value:
            bar.setSliderPosition(bar.value() - height)


class MenuHoverItemDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        option.state &= ~QStyle.StateFlag.State_MouseOver
        if self.parent().row_highlighted(index):
            option.state |= QStyle.StateFlag.State_MouseOver
        super().paint(painter, option, index)


class SmoothScrollListWidget(WorksheetScrollMixin, QListWidget):
    def __init__(self, parent=None, *, item_delegate=MenuHoverItemDelegate):
        super().__init__(parent)
        self._menu_index = QPersistentModelIndex()
        self.pointer_rows = ListPointerState(self)
        self.setItemDelegate(item_delegate(self))
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._scroll_animation = _make_scroll_animation(self)
        self.verticalScrollBar().valueChanged.connect(self._align_worksheet_scroll)
        self.verticalScrollBar().actionTriggered.connect(self._move_worksheet_row)

    def row_highlighted(self, index):
        if self._menu_index.isValid():
            return self._menu_index == index
        return self.pointer_rows.index == index

    def exec_item_menu(self, menu, item, position, *, row_widget=None):
        viewport = self.viewport()
        if row_widget is None:
            self._menu_index = QPersistentModelIndex(self.indexFromItem(item))
            viewport.update()
        else:
            row_widget.set_menu_highlight(True)
        try:
            return menu.exec(viewport.mapToGlobal(position))
        finally:
            menu.deleteLater()
            self._menu_index = QPersistentModelIndex()
            if row_widget is not None and isValid(row_widget):
                row_widget.set_menu_highlight(False)
            if isValid(viewport):
                viewport.update()

    def wheelEvent(self, event):
        if not _smooth_wheel_scroll(self, event):
            super().wheelEvent(event)


class _LibraryCollectionDelegate(MenuHoverItemDelegate):
    def paint(self, painter, option, index):
        listing = self.parent()
        if listing._drop_row is None or not listing._drag_item.isValid() or index.row() == 0:
            super().paint(painter, option, index)

    def paint_drag_row(self, painter, option, index):
        QStyledItemDelegate.paint(self, painter, option, index)


class LibraryCollectionList(SmoothScrollListWidget):
    def __init__(self, parent=None):
        super().__init__(parent, item_delegate=_LibraryCollectionDelegate)
        self._drag_item = QPersistentModelIndex()
        self._drag_start = QPoint()
        self._drag_point = QPoint()
        self._drag_offset = 0
        self._drop_row = None
        self._offsets_from = {}
        self._offsets_to = {}
        self._row_animation = QVariantAnimation(self, duration=145)
        self._row_animation.setStartValue(0.0)
        self._row_animation.setEndValue(1.0)
        self._row_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._row_animation.valueChanged.connect(lambda _: self.viewport().update())
        self._drag_scroll = QTimer(self, interval=16)
        self._drag_step = 0
        self._drag_distance = 0
        self._drag_scroll.timeout.connect(self._scroll_while_dragging)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_item = QPersistentModelIndex()
            self._drag_start = event.position().toPoint()
            item = self.indexAt(self._drag_start)
            if item.isValid() and item.row() > 0 and item.flags() & Qt.ItemFlag.ItemIsDragEnabled:
                self._drag_item = QPersistentModelIndex(item)
                self._drag_offset = self._drag_start.y() - self.visualRect(item).top()

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if (not self._drag_item.isValid() or not event.buttons() & Qt.MouseButton.LeftButton
                or (self._drop_row is None and (point - self._drag_start).manhattanLength()
                    < QApplication.startDragDistance())):
            super().mouseMoveEvent(event)
            return
        self._drag_point = point
        self._scroll_animation.stop()
        self._update_drop_row()
        self._update_drag_scroll()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return

        source = self._drag_item.row()
        point = event.position().toPoint()
        # Allow a small overshoot when releasing at either end of the list.
        margin = self._drag_margin() if source > 0 else 0
        inside = self.viewport().rect().adjusted(0, -margin, 0, margin).contains(point)
        if source > 0 and self._drop_row is not None and inside:
            self._drag_point = point
            self._update_drop_row()
        target = self._drop_row
        self._clear_drag()
        if target is None:
            super().mouseReleaseEvent(event)
            return
        if source > 0 and inside and target not in (source, source + 1):
            self.model().moveRow(QModelIndex(), source, QModelIndex(), target)
        event.accept()

    def _clear_drag(self):
        self._drag_item = QPersistentModelIndex()
        self._drop_row = None
        self._drag_scroll.stop()
        self._drag_step = self._drag_distance = 0
        self._row_animation.stop()
        self._offsets_from.clear()
        self._offsets_to.clear()
        self.viewport().update()

    def _drag_area(self):
        area = self.viewport().rect()
        area.setTop(max(area.top(), self.visualItemRect(self.item(0)).bottom() + 1))
        return area

    def _floating_rect(self, area):
        rect = self.visualItemRect(self.item(self._drag_item.row()))
        rect.setLeft(area.left())
        rect.setRight(area.right())
        rect.setHeight(min(area.height(), rect.height()))
        top_limit = area.bottom() - rect.height() + 1
        rect.moveTop(max(area.top(), min(self._drag_point.y() - self._drag_offset, top_limit)))
        return rect

    def _update_drop_row(self):
        area = self._drag_area()
        if area.isEmpty():
            return
        lifted = self._floating_rect(area)
        y = lifted.center().y()
        if lifted.top() == area.top():
            y = area.top()
        elif lifted.bottom() == area.bottom():
            y = area.bottom()
        index = self.indexAt(QPoint(area.center().x(), y))
        if index.isValid():
            below = y > self.visualRect(index).center().y()
            target = max(1, index.row() + below)
        else:
            target = self.count()
        if target != self._drop_row:
            self._animate_gap(target)
        self.viewport().update()

    def _offset_for_row(self, row):
        start = self._offsets_from.get(row, 0)
        end = self._offsets_to.get(row, 0)
        return start + (end - start) * self._row_animation.currentValue()

    def _animate_gap(self, target):
        source = self._drag_item.row()
        height = self.sizeHintForRow(source)
        old_rows = self._offsets_from.keys() | self._offsets_to.keys()
        self._offsets_from = {row: offset for row in old_rows if (offset := self._offset_for_row(row))}
        self._row_animation.stop()
        self._drop_row = target
        if target <= source:
            self._offsets_to = dict.fromkeys(range(target, source), height)
        else:
            self._offsets_to = dict.fromkeys(range(source + 1, target), -height)
        self._row_animation.start()

    def _drag_margin(self):
        return min(self.viewport().height() // 3, max(40, self.sizeHintForRow(0)))

    def _update_drag_scroll(self):
        viewport = self.viewport()
        bar = self.verticalScrollBar()
        margin = self._drag_margin()
        x, y = self._drag_point.x(), self._drag_point.y()
        step = 0
        if margin and -8 <= x < self.width() + 8:
            distance = max(0, min(y, viewport.height() - 1 - y))
            if distance < margin:
                speed = 1 + round(8 * (1 - distance / margin) ** 2)
                if y < margin and bar.value() > bar.minimum():
                    step = -speed
                elif y >= viewport.height() - margin and bar.value() < bar.maximum():
                    step = speed
        if step * self._drag_step <= 0:
            self._drag_distance = 0
        self._drag_step = step
        if not step:
            self._drag_scroll.stop()
        elif not self._drag_scroll.isActive():
            self._drag_scroll.start()

    def _scroll_while_dragging(self):
        if (not self._drag_item.isValid() or not self.isVisible()
                or not QApplication.mouseButtons() & Qt.MouseButton.LeftButton):
            self._clear_drag()
            return
        bar = self.verticalScrollBar()
        step = self._drag_step
        if getattr(self, "_worksheet_scroll", False):
            # Accumulate sub-row motion before the worksheet snaps to its grid.
            self._drag_distance += abs(step)
            height = ExcelSheetStack.cell_height
            if self._drag_distance < height:
                return
            self._drag_distance -= height
            step = height if step > 0 else -height
        previous = bar.value()
        bar.setValue(previous + step)
        if bar.value() == previous:
            self._drag_scroll.stop()
            return
        self._update_drop_row()
        self._update_drag_scroll()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drop_row is None or not self._drag_item.isValid():
            return
        area = self._drag_area()
        if area.isEmpty():
            return
        source = self._drag_item.row()
        first = self.visualItemRect(self.item(0))
        height = max(1, first.height())
        start = max(1, (area.top() - first.top()) // height - 1)
        end = min(self.count(), (area.bottom() - first.top()) // height + 3)

        painter = QPainter(self.viewport())
        painter.setClipRect(area)
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus)
        for row in range(start, end):
            if row != source:
                item = self.item(row)
                option.rect = self.visualItemRect(item).translated(0, round(self._offset_for_row(row)))
                self.itemDelegate().paint_drag_row(painter, option, self.indexFromItem(item))
        self._paint_lifted_row(painter, option, area, source)
        painter.end()

    def _paint_lifted_row(self, painter, option, area, source):
        rect = self._floating_rect(area).adjusted(3, 1, -3, -1)
        window = self.window()
        radius = 0 if window.skin == "excel" else 6
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(path.translated(0, 3), QColor(0, 0, 0, 34))
        painter.fillPath(path.translated(0, 1), QColor(0, 0, 0, 24))
        painter.fillPath(path, QColor(window._theme_colors()["badge"]))
        painter.save()
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        option.rect = rect
        option.state |= QStyle.StateFlag.State_Selected
        self.itemDelegate().paint_drag_row(painter, option, self.indexFromItem(self.item(source)))
        painter.restore()
        painter.setPen(QPen(self.palette().highlight().color(), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class SubscriptionUpdateBadge(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("subscriptionUpdateBadge")
        self._fill = QColor("#dc333e")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(22, 22)
        self.hide()

    def set_count(self, count: int, dark: bool):
        self._fill = QColor("#c75514" if dark else "#dc333e")
        self.setText(str(count) if count else "")
        self.setToolTip(f"{count} 个新视频" if count else "")
        self.setVisible(count > 0)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._fill)
        painter.drawEllipse(QRectF(self.rect()))
        font = self.font()
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        width = QFontMetrics(font).horizontalAdvance(self.text())
        if width > self.width() - 4:
            font.setPixelSize(max(1, font.pixelSize() * (self.width() - 4) // width))
        painter.setFont(font)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class SubscriptionListWidget(SmoothScrollListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        viewport = self.viewport()
        painter = QPainter(viewport)
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        dirty = event.rect()
        empty_cells = QRegion(viewport.rect())
        excel = self.property("excelCells")
        first = max(0, self.indexAt(QPoint(1, 0)).row())
        for index in range(first, self.count()):
            rect = self.visualItemRect(self.item(index))
            if rect.top() > dirty.bottom():
                break
            if excel:
                empty_cells -= QRegion(rect)
            grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)
        if excel:
            _paint_empty_worksheet_grid(self, painter, empty_cells)
            painter.setClipping(False)
            grid.vertical(viewport.width(), 0, viewport.height())
        painter.end()

    def _set_keyboard_highlight(self, enabled: bool):
        if bool(self.property("keyboardHighlight")) != enabled:
            self.setProperty("keyboardHighlight", enabled)
            self.style().unpolish(self)
            self.style().polish(self)
            self.viewport().update()

    def focusInEvent(self, event):
        self._set_keyboard_highlight(event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
        ))
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._set_keyboard_highlight(False)
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        self._set_keyboard_highlight(True)
        super().keyPressEvent(event)

    def mouseMoveEvent(self, event):
        self._set_keyboard_highlight(False)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        self._set_keyboard_highlight(False)
        super().mousePressEvent(event)


class ExcelDetailListWidget(SmoothScrollListWidget):
    def __init__(self):
        super().__init__()
        self.rendered_pages = None
        self.left_border = WorksheetEdge(self)
        self.left_border.hide()

    def set_grid_color(self, color):
        self.setProperty("gridColor", color)
        self.left_border.setProperty("gridColor", color)
        self.left_border.update()
        self.viewport().update()

    def set_worksheet_scroll(self, enabled):
        super().set_worksheet_scroll(enabled)
        self.left_border.setVisible(enabled)
        self.left_border.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.left_border.setGeometry(0, 0, 1, self.viewport().height())

    def paintEvent(self, event):
        super().paintEvent(event)
        if not getattr(self, "_worksheet_scroll", False):
            return
        viewport = self.viewport()
        painter = QPainter(viewport)
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        first = max(0, self.indexAt(QPoint(1, 0)).row())
        for row in range(first, self.count()):
            rect = self.visualItemRect(self.item(row))
            if rect.top() >= viewport.height():
                break
            grid.horizontal(rect.bottom() + 1, 0, viewport.width())
        painter.end()


class ExcelLibraryListWidget(SmoothScrollListWidget):
    """Draw worksheet cells exclusively in space not occupied by song rows."""

    menu_width = 38
    checkbox_width = 34
    cover_size = 112

    active_track_id = None

    def __init__(self, parent=None):
        super().__init__(parent, item_delegate=LibraryTrackDelegate)
        self._cover_cache: OrderedDict[str, QPixmap] = OrderedDict()
        self.multi_select = False
        self._selection_press = QPersistentModelIndex()
        self._selection_button = Qt.MouseButton.NoButton
        self._selection_pos = QPoint()
        self._selection_dragged = False
        self._selection_scroll = QTimer(self)
        self._selection_scroll.setInterval(40)
        self._selection_scroll.timeout.connect(self._scroll_selection_drag)
        self.setUniformItemSizes(True)

    def set_multi_select(self, enabled):
        self.multi_select = enabled
        self._stop_selection_drag()
        if not enabled:
            self.clearSelection()
        self.viewport().update()

    def mousePressEvent(self, event):
        if self.multi_select and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            if self._selection_button == Qt.MouseButton.NoButton:
                self._selection_pos = event.position().toPoint()
                self._selection_press = QPersistentModelIndex(self.indexAt(self._selection_pos))
                self._selection_button = event.button()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.multi_select:
            self.mousePressEvent(event)
        else:
            super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        if self.multi_select and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            if event.button() == self._selection_button:
                point = event.position().toPoint()
                self._move_selection_drag(point)
                index = self.indexAt(point)
                if not self._selection_dragged and index.isValid() and index == self._selection_press:
                    item = self.item(index.row())
                    item.setSelected(not item.isSelected())
                self._stop_selection_drag()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        if self.multi_select and self._selection_button != Qt.MouseButton.NoButton:
            if event.buttons() & self._selection_button:
                self._move_selection_drag(event.position().toPoint())
                event.accept()
                return
            self._stop_selection_drag()
        super().mouseMoveEvent(event)

    def hideEvent(self, event):
        self._stop_selection_drag()
        super().hideEvent(event)

    def _stop_selection_drag(self):
        self._selection_scroll.stop()
        self._selection_button = Qt.MouseButton.NoButton
        self._selection_dragged = False
        self._selection_press = QPersistentModelIndex()

    def _move_selection_drag(self, point):
        if not self._selection_dragged:
            index = self.indexAt(point)
            if ((point - self._selection_pos).manhattanLength() < QApplication.startDragDistance()
                    and (not index.isValid() or index == self._selection_press)):
                return
            self._selection_dragged = True
        self._select_dragged_rows(self._selection_pos, point)
        self._selection_pos = point
        if self._selection_scroll_step():
            if not self._selection_scroll.isActive():
                self._selection_scroll.start()
        else:
            self._selection_scroll.stop()

    def _select_dragged_rows(self, start, end):
        viewport = self.viewport().rect()
        left, right = viewport.left(), viewport.right()
        if max(start.x(), end.x()) < left or min(start.x(), end.x()) > right:
            return
        start_y, end_y = start.y(), end.y()
        if start.x() != end.x():
            slope = (end_y - start_y) / (end.x() - start.x())
            start_y += slope * (max(left, min(right, start.x())) - start.x())
            end_y += slope * (max(left, min(right, end.x())) - end.x())
        top_y, bottom_y = sorted((round(start_y), round(end_y)))
        top_y = max(top_y, viewport.top())
        bottom_y = min(bottom_y, viewport.bottom())
        if top_y > bottom_y:
            return
        x = viewport.center().x()
        first = self.indexAt(QPoint(x, top_y))
        if first.isValid():
            last = self.indexAt(QPoint(x, bottom_y))
            if not last.isValid():
                last = self.model().index(self.count() - 1, 0)
            self.selectionModel().select(QItemSelection(first, last), QItemSelectionModel.SelectionFlag.Select)

    def _selection_scroll_step(self):
        viewport = self.viewport().rect()
        point = self._selection_pos
        if not viewport.left() <= point.x() <= viewport.right():
            return 0
        edge = min(18, viewport.height() // 3)
        if point.y() < viewport.top() + edge:
            return -ExcelSheetStack.cell_height
        if point.y() > viewport.bottom() - edge:
            return ExcelSheetStack.cell_height
        return 0

    def _scroll_selection_drag(self):
        step = self._selection_scroll_step()
        scrollbar = self.verticalScrollBar()
        old_value = scrollbar.value()
        scrollbar.setValue(old_value + step)
        moved = scrollbar.value() - old_value
        if moved:
            point = self._selection_pos
            edge = QPoint(point.x(), max(0, min(self.viewport().height() - 1, point.y())))
            self._select_dragged_rows(edge - QPoint(0, moved), edge)
        else:
            self._selection_scroll.stop()

    def set_active_track(self, track_id):
        if track_id != self.active_track_id:
            self.active_track_id = track_id
            self.viewport().update()

    def uploader_at(self, position):
        if self.multi_select:
            return None
        item = self.itemAt(position)
        if item is not None:
            rect = self.visualItemRect(item)
            column = (_worksheet_library_metadata(rect)[1] if self.property("excelCells")
                      else _library_columns(rect)[2])
            if column.contains(position):
                track = item.data(Qt.ItemDataRole.UserRole)
                return track if track is not None and not track.is_local else None
        return None

    def row_content_rect(self, rect):
        return rect.adjusted(self.checkbox_width, 0, 0, 0) if self.multi_select else rect

    def player_columns(self, rect):
        return _library_columns(self.row_content_rect(rect), menu_width=0 if self.multi_select else self.menu_width)

    def cover_pixmap(self, bvid: str):
        image = self._cover_cache.get(bvid)
        if image is not None:
            self._cover_cache.move_to_end(bvid)
        return image

    def cache_cover(self, bvid: str, thumbnail: QPixmap):
        self._cover_cache[bvid] = thumbnail
        self._cover_cache.move_to_end(bvid)
        if len(self._cover_cache) > 256:
            self._cover_cache.popitem(last=False)

    def cover_cache_bytes(self) -> int:
        return sum(image.width() * image.height() * image.depth() // 8 for image in self._cover_cache.values())

    def clear_cover_cache(self):
        self._cover_cache.clear()
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("excelCells"):
            return
        viewport = self.viewport()
        region = QRegion(viewport.rect())
        first_item = self.itemAt(1, 0)
        first = self.row(first_item) if first_item is not None else 0
        for index in range(first, self.count()):
            rect = self.visualItemRect(self.item(index))
            if rect.top() > viewport.height():
                break
            region -= QRegion(rect)
        painter = QPainter(viewport)
        painter.setClipRegion(region)
        painter.fillRect(viewport.rect(), QColor(self.property("sheetColor")))
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        for x in self.property("worksheetColumns") or ():
            grid.vertical(x + 1, 0, viewport.height())
        height = ExcelSheetStack.cell_height
        offset = self.verticalScrollBar().value()
        for y in range(height - 1 - offset % height, viewport.height(), height):
            grid.horizontal(y + 1, 0, viewport.width())
        painter.end()


def _library_columns(rect: QRect, *, menu_width=ExcelLibraryListWidget.menu_width):
    left = rect.left() + 66
    right = rect.right() - menu_width
    duration = right - 62
    space = max(0, duration - left)
    artist = left + space * 52 // 100
    uploader = left + space * 76 // 100
    return (
        QRect(left, rect.top(), max(0, artist - left - 12), rect.height()),
        QRect(artist, rect.top(), max(0, uploader - artist - 8), rect.height()),
        QRect(uploader, rect.top(), max(0, duration - uploader - 8), rect.height()),
        QRect(duration, rect.top(), 62, rect.height()),
    )


_WORKSHEET_TRACK_INSET = 10  # 1 px margin, 3 px playback marker, 6 px gap


def _worksheet_library_metadata(rect: QRect):
    height = ExcelSheetStack.cell_height
    top = rect.top() + (rect.height() - 2 * height) // 2 + height
    left = rect.left() + _WORKSHEET_TRACK_INSET
    duration = rect.right() - 65
    column_start = rect.left() + 4
    uploader = column_start + max(0, duration - column_start) * 55 // 100
    return (
        QRect(left, top, max(0, uploader - left), height),
        QRect(uploader, top, max(0, duration - uploader - 8), height),
        QRect(duration, top, 62, height),
    )


class LibraryColumnHeader(QWidget):
    def __init__(self, listing):
        super().__init__()
        self.listing = listing
        self.setFixedHeight(30)

    def paintEvent(self, _event):
        painter = QPainter(self)
        palette = self.palette()
        painter.setPen(QColor(self.listing.property("gridColor")))
        viewport = self.listing.viewport().geometry()
        painter.drawLine(viewport.left(), self.height() - 1, viewport.right(), self.height() - 1)
        painter.setPen(palette.placeholderText().color())
        rect = QRect(viewport.left(), 0, viewport.width(), self.height())
        for label, column in zip(("标题", "歌手", "UP", "时长"), self.listing.player_columns(rect)):
            align = Qt.AlignmentFlag.AlignRight if label == "时长" else Qt.AlignmentFlag.AlignLeft
            painter.drawText(column, align | Qt.AlignmentFlag.AlignVCenter, label)
        painter.end()


class LibraryTrackDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        if self.parent().property("excelCells"):
            return QSize(0, 2 * ExcelSheetStack.cell_height)
        return QSize(0, max(52, option.fontMetrics.height() + 18))

    def paint(self, painter, option, index):
        listing = self.parent()
        track = index.data(Qt.ItemDataRole.UserRole)
        rect = option.rect
        palette = option.palette
        hovered = listing.row_highlighted(index)
        checked = listing.multi_select and listing.selectionModel().isSelected(index)
        excel = listing.property("excelCells")
        if not excel:
            self._paint_player_row(painter, option, track, hovered, checked)
            return

        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.fillRect(rect, QColor(listing.property("sheetColor")))
        if hovered:
            painter.fillRect(rect, listing.property("rowHoverColor"))
        grid = WorksheetGridPen(painter, QColor(listing.property("gridColor")))
        grid.vertical(rect.right() + 1, rect.top(), rect.bottom() + 1)
        grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)

        if track.playlist_id == listing.active_track_id:
            indicator = QRect(rect.left() + 1, rect.top() + (rect.height() - 48) // 2, 3, 48)
            painter.fillRect(indicator, palette.highlight())

        content = listing.row_content_rect(rect)
        line_height = ExcelSheetStack.cell_height
        text_rect = content.adjusted(_WORKSHEET_TRACK_INSET, 0, -1, 0)
        text_rect.setHeight(line_height)
        text_rect.moveTop(rect.top() + (rect.height() - 2 * line_height) // 2)
        title_font = QFont(option.font)
        title_font.setWeight(QFont.Weight.DemiBold)
        alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.setFont(title_font)
        painter.setPen(palette.text().color())
        painter.drawText(text_rect, alignment, QFontMetrics(title_font).elidedText(
            track.title, Qt.TextElideMode.ElideRight, text_rect.width(),
        ))
        self._paint_metadata(painter, option, track, _worksheet_library_metadata(content))
        if listing.multi_select:
            self._paint_checkbox(painter, rect, palette, checked)
        painter.restore()

    def _paint_checkbox(self, painter, rect, palette, checked):
        x = rect.left() + self.parent().checkbox_width // 2
        indicator = QRect(x - 8, rect.center().y() - 8, 16, 16)
        paint_selection_checkbox(painter, indicator, palette, checked)

    def _paint_metadata(self, painter, option, track, columns):
        painter.setFont(option.font)
        painter.setPen(option.palette.placeholderText().color())
        positions = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight)
        uploader = "—" if track.is_local else track.author or "未知"
        for text, column, align in zip((track.display_artist, uploader, track.duration), columns, positions):
            elided = option.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, column.width())
            painter.drawText(column, align | Qt.AlignmentFlag.AlignVCenter, elided)

    def _paint_player_row(self, painter, option, track, hovered, checked):
        listing = self.parent()
        rect = option.rect
        palette = option.palette
        active = track.playlist_id == listing.active_track_id
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        if active:
            painter.fillRect(rect, listing.property("activeRowColor"))
        elif hovered:
            painter.fillRect(rect, listing.property("rowHoverColor"))
        grid = WorksheetGridPen(painter, QColor(listing.property("gridColor")))
        grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)
        if active:
            painter.fillRect(QRect(rect.left(), rect.top() + 1, 3, rect.height() - 2), palette.highlight())

        cover = QRect(listing.row_content_rect(rect).left() + 15, rect.center().y() - 18, 36, 36)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(cover), 4, 4)
        painter.save()
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        image = listing.cover_pixmap(track.bvid)
        if image:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(cover, image)
        else:
            painter.fillRect(cover, QColor(listing.property("coverColor")))
            painter.setFont(option.font)
            painter.setPen(palette.placeholderText().color())
            painter.drawText(cover, Qt.AlignmentFlag.AlignCenter, "♪")
        painter.restore()

        title_font = QFont(option.font)
        title_font.setWeight(QFont.Weight.DemiBold)
        title, *metadata = listing.player_columns(rect)
        painter.setFont(title_font)
        painter.setPen(palette.text().color())
        elided = QFontMetrics(title_font).elidedText(track.title, Qt.TextElideMode.ElideRight, title.width())
        painter.drawText(title, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)
        self._paint_metadata(painter, option, track, metadata)
        if listing.multi_select:
            self._paint_checkbox(painter, rect, palette, checked)
        else:
            menu = QRect(rect.right() - listing.menu_width + 1, rect.top(), listing.menu_width, rect.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(palette.placeholderText())
            for offset in (-5, 0, 5):
                painter.drawEllipse(menu.center() + QPoint(offset, 0), 1, 1)
        painter.restore()


class ExcelSearchListWidget(SmoothScrollListWidget):
    """Paint worksheet cells around result rows."""

    scrolled_beyond_bottom = Signal()

    viewport_changed = Signal()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.viewport_changed.emit()

    def wheelEvent(self, event):
        delta = event.pixelDelta().y() or event.angleDelta().y()
        scrollbar = self.verticalScrollBar()
        if delta < 0 and scrollbar.value() == scrollbar.maximum():
            self.scrolled_beyond_bottom.emit()
        super().wheelEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("excelCells"):
            return
        viewport = self.viewport()
        region = QRegion(viewport.rect())
        markers = []
        # Visit visible rows only, even after many search pages have loaded.
        item = self.itemAt(1, 0)
        first = self.row(item) if item is not None else 0
        for index in range(first, self.count()):
            item = self.item(index)
            rect = self.visualItemRect(item)
            if rect.top() > viewport.height():
                break
            if self.itemWidget(item) is not None:
                region -= QRegion(rect)
            else:
                markers.append((rect, item.text()))
        painter = QPainter(viewport)
        grid = _paint_empty_worksheet_grid(self, painter, region)
        columns = self.property("worksheetColumns") or ()
        for rect, text in markers:
            grid.horizontal(rect.bottom() + 1, rect.left(), rect.right() + 1)
            painter.setPen(QColor(self.property("textColor")))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        if columns:
            painter.setClipping(False)
            grid.vertical(columns[-1] + 1, 0, viewport.height())
        painter.end()


class SearchResultDetails(QWidget):
    """Paint empty cells beside collection details in their own scroll coordinates."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("excelCells") or self.layout() is None:
            return
        width = self.layout().contentsMargins().left()
        painter = QPainter(self)
        if self.property("sheetColor"):
            painter.fillRect(self.rect(), QColor(self.property("sheetColor")))
        painter.setClipRect(0, 0, width, self.height())
        grid = WorksheetGridPen(painter, QColor(self.property("gridColor")))
        details = self.findChild(QListWidget)
        offset = details.verticalScrollBar().value() if details is not None else 0
        for y in range(ExcelSheetStack.cell_height - 1 - offset % ExcelSheetStack.cell_height,
                       self.height(), ExcelSheetStack.cell_height):
            grid.horizontal(y + 1, 0, width)
        divider = self.property("coverColumnDivider")
        if divider is not None and divider >= 0:
            grid.vertical(divider + 1, 0, self.height())
        grid.horizontal(self.height(), 0, width)
        painter.end()


class SearchResultContainer(QWidget):
    """Keep a full-width separator above the following result, including blank cells."""

    def __init__(self, parent=None, *, row_divider=False):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.row_divider = row_divider
        self.bottom_border = WorksheetEdge(self, horizontal=True)
        self.bottom_border.hide()

    def set_excel(self, excel, grid_color):
        self.findChild(SearchResultRow).set_excel(excel, grid_color)
        self.bottom_border.setVisible(excel or self.row_divider)
        self.bottom_border.setProperty("gridColor", grid_color)
        self.bottom_border.update()
        for panel in self.findChildren(SearchResultDetails):
            panel.setProperty("excelCells", excel)
            panel.setProperty("gridColor", grid_color)
            panel.update()
        for listing in self.findChildren(ExcelDetailListWidget):
            listing.set_grid_color(grid_color)
        self._position_border()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_border()

    def _position_border(self):
        self.bottom_border.setGeometry(0, self.height() - 1, self.width(), 1)
        self.bottom_border.raise_()


class SearchResultRow(QFrame):
    """Switch between a normal result card and two merged spreadsheet cells."""

    cover_sizes = (QSize(104, 58), QSize(92, 52))

    def __init__(self, parent=None, *, show_add_button=True):
        super().__init__(parent)
        self._show_add_button = show_add_button

    def set_menu_highlight(self, enabled):
        self.setProperty("menuHighlight", enabled)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def bind_controls(self, reference, cover, title, metadata, badge, indicator, button, panel, metadata_layout):
        self.reference = reference
        self.cover = cover
        self.title = title
        self.metadata = metadata
        self.metadata_layout = metadata_layout
        self.badge = badge
        self.indicator = indicator
        self.button = button
        self.button.setObjectName("searchResultAddButton")
        self.panel = panel
        self.excel = False
        self.cover_cell = WorksheetEdge(self)
        self.cover_cell.setObjectName("searchCoverCell")
        self.cover_cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.row_divider = WorksheetEdge(self, horizontal=True)
        cover_layout = QVBoxLayout(self.cover_cell)
        cover_layout.setContentsMargins(0, 0, 0, 0)
        cover_layout.addWidget(cover, 0, Qt.AlignmentFlag.AlignCenter)
        self.layout().removeWidget(cover)
        self.layout().insertWidget(1, self.cover_cell)
        self.title.setMinimumWidth(0)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title.setToolTip(self.title.text())

    def set_excel(self, excel, grid_color):
        self.excel = excel
        margins = (0, 0, 0, 0) if excel else (10, 6, 8, 6)
        self.layout().setContentsMargins(*margins)
        self.layout().setSpacing(0 if excel else 6)
        self.setMinimumHeight(56 if excel else 0)
        self.setMaximumHeight(56 if excel else 16777215)
        self.metadata.setVisible(not excel)
        self.metadata_layout.setContentsMargins(4 if excel else 0, 0, 0, 0)
        self.button.setVisible(self._show_add_button)
        self.button.setSizePolicy(QSizePolicy.Policy.Minimum,
                                  QSizePolicy.Policy.Expanding if excel else QSizePolicy.Policy.Fixed)
        if not excel:
            self.button.setMinimumWidth(0)
            self.button.setMaximumWidth(16777215)
        self.indicator.setVisible(not excel)
        self.badge.setVisible(bool(self.badge.property("hasPages")))
        self.title.setWordWrap(not excel)
        self.title.setContentsMargins(4 if excel else 0, 0, 4 if excel else 0, 0)
        self.title.setStyleSheet("font-weight: 400;" if excel else "font-weight: 600;")
        size = self.cover_sizes[int(excel)]
        if self.cover.size() != size:
            self.cover.setFixedSize(size)
            source = getattr(self.cover, "source_pixmap", None)
            if source is not None:
                self.cover.setPixmap(source.scaled(size, Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))
        color = grid_color if excel else None
        self.cover_cell.setProperty("gridColor", color)
        self.row_divider.setProperty("gridColor", color)
        self.row_divider.setVisible(excel)
        self._place_divider()
        self._sync_columns()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "cover_cell"):
            self._place_divider()
            self._sync_columns()

    def _place_divider(self):
        self.row_divider.setGeometry(0, self.height() - 1, self.width(), 1)
        self.row_divider.raise_()

    def _sync_columns(self):
        grid = self.reference.layout()
        width = grid.cellRect(0, 2).left() if self.excel else 104
        if self.excel and width <= 0:
            width = self.reference.width() // 6
        self.cover_cell.setFixedWidth(width)
        if self.excel:
            if self._show_add_button:
                # Keep the button at the last two columns when the list has a scrollbar.
                cell = grid.cellRect(1, 10)
                left = self.mapFrom(self.reference, QPoint(cell.left() - 1, 0)).x()
                self.button.setFixedWidth(max(1, self.contentsRect().right() - left + 1))
        panel_layout = self.panel.layout()
        if panel_layout is None:
            return
        if self.excel:
            self.panel.setProperty("coverColumnDivider", grid.cellRect(0, 1).left() - 1)
        # Both borders must occupy the same pixel, rather than drawing the
        # details border one pixel to the right of the cover cell's border.
        left = self.x() + self.contentsRect().left() + width - 1 if self.excel else 144
        panel_layout.setContentsMargins(left, 0, 0 if self.excel else 8, 0 if self.excel else 8)
        self.panel.update()


class SmoothScrollArea(WorksheetScrollMixin, QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._scroll_animation = _make_scroll_animation(self)
        self.verticalScrollBar().valueChanged.connect(self._align_worksheet_scroll)
        self.verticalScrollBar().actionTriggered.connect(self._move_worksheet_row)

    def wheelEvent(self, event):
        if not _smooth_wheel_scroll(self, event):
            super().wheelEvent(event)


def _make_scroll_animation(widget):
    animation = QPropertyAnimation(widget.verticalScrollBar(), b"value", widget)
    animation.setDuration(150)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    return animation


def _smooth_wheel_scroll(widget, event):
    delta = event.pixelDelta().y() or round(event.angleDelta().y() * 0.6)
    if not delta:
        return False
    scrollbar = widget.verticalScrollBar()
    if getattr(widget, "_worksheet_scroll", False):
        height = ExcelSheetStack.cell_height
        rows = max(1, round(abs(delta) / height))
        target = scrollbar.value() + (rows if delta < 0 else -rows) * height
        scrollbar.setValue(min(target, scrollbar.maximum() // height * height))
        event.accept()
        return True
    animation = widget._scroll_animation
    start = scrollbar.value()
    end = animation.endValue() if animation.state() == QPropertyAnimation.State.Running else start
    base = end if (end - start) * delta < 0 else start
    target = max(scrollbar.minimum(), min(scrollbar.maximum(), base - delta))
    if target == end and target != start:
        event.accept()
        return True
    animation.stop()
    if target == start:
        _forward_wheel_event_to_parent_scroll_area(widget, event)
    else:
        animation.setStartValue(start)
        animation.setEndValue(target)
        animation.start()
        event.accept()
    return True


def _forward_wheel_event_to_parent_scroll_area(widget, event):
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, SmoothScrollArea):
            parent.wheelEvent(event)
            return
        parent = parent.parentWidget()
    event.ignore()


class SettingsDetailLabel(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setObjectName("settingsDetail")
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._update_alignment()

    def setText(self, text: str):
        super().setText(text)
        self._update_alignment()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_alignment()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
        ):
            self._update_alignment()

    def _update_alignment(self):
        content_width = max(1, self.contentsRect().width())
        is_multiline = (
            "\n" in self.text()
            or self.fontMetrics().horizontalAdvance(self.text()) > content_width
        )
        vertical_alignment = (
            Qt.AlignmentFlag.AlignTop
            if is_multiline
            else Qt.AlignmentFlag.AlignVCenter
        )
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | vertical_alignment)


class PlaybackStatusLabel(QLabel):
    def paintEvent(self, event):
        if getattr(self.window(), "skin", None) == "excel":
            rect = self.contentsRect()
            text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
            if text != self.text():
                painter = QPainter(self)
                self.style().drawItemText(painter, rect, self.alignment(), self.palette(),
                                          self.isEnabled(), text, self.foregroundRole())
                painter.end()
                return
        super().paintEvent(event)


class MarqueeLabel(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._scroll_offset = 0
        self._gap = 48
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(30)
        self._scroll_timer.timeout.connect(self._advance_scroll)

    def setText(self, text: str):
        super().setText(text)
        self._scroll_offset = 0
        self._update_scroll_state()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scroll_state()

    def paintEvent(self, event):
        if not self._needs_scrolling():
            super().paintEvent(event)
            return

        painter = QPainter(self)
        painter.setClipRect(self.contentsRect())
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        metrics = QFontMetrics(self.font())
        baseline = self.contentsRect().top() + (
            self.contentsRect().height() - metrics.height()
        ) // 2 + metrics.ascent()
        text_width = metrics.horizontalAdvance(self.text())
        x = self.contentsRect().left() - self._scroll_offset
        painter.drawText(x, baseline, self.text())
        painter.drawText(x + text_width + self._gap, baseline, self.text())

    def _needs_scrolling(self) -> bool:
        return QFontMetrics(self.font()).horizontalAdvance(self.text()) > self.contentsRect().width()

    def _update_scroll_state(self):
        if self.isVisible() and self._needs_scrolling():
            if not self._scroll_timer.isActive():
                self._scroll_timer.start()
        else:
            self._scroll_timer.stop()
            self._scroll_offset = 0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_scroll_state()

    def hideEvent(self, event):
        self._scroll_timer.stop()
        super().hideEvent(event)

    def _advance_scroll(self):
        text_width = QFontMetrics(self.font()).horizontalAdvance(self.text())
        self._scroll_offset = (self._scroll_offset + 1) % (text_width + self._gap)
        self.update()



