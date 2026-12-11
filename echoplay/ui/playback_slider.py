from html import escape

from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QSlider, QStyle, QStyleOptionSlider, QStylePainter, QToolTip

from echoplay.models import VideoChapter


class PlaybackProgressSlider(QSlider):
    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setMouseTracking(True)
        self.setSingleStep(1000)
        self.setPageStep(10000)
        self._chapters: tuple[VideoChapter, ...] = ()
        self._duration_ms = 0
        self._tooltip_chapter = None
        self._position_animation = QPropertyAnimation(self, b"value", self)
        self.sliderPressed.connect(self._position_animation.stop)

    def set_chapters(self, chapters: tuple[VideoChapter, ...]):
        self._chapters = chapters
        self._show_chapter_tooltip(None, QPoint())
        self.update()

    def set_duration(self, duration_ms: int):
        self._position_animation.stop()
        self._duration_ms = max(0, duration_ms)
        self.setRange(0, self._duration_ms)
        self.update()

    def set_position(self, position_ms: int, *, smooth=False):
        position_ms = max(self.minimum(), min(position_ms, self.maximum()))
        animation = self._position_animation
        current = self.value()
        animation.stop()
        if not smooth or position_ms <= current or not self.isVisible():
            self.setValue(position_ms)
            return

        # Follow confirmed playback positions without predicting through a stall.
        animation.setDuration(min(150, position_ms - current))
        animation.setStartValue(current)
        animation.setEndValue(position_ms)
        animation.start()

    def _handle_center(self, value):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        option.sliderPosition = value
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, self,
        ).center().x()

    def _chapter_at(self, point):
        if not self._chapters or not self._duration_ms or not self.rect().contains(point):
            return None
        start_x = self._handle_center(self.minimum())
        end_x = self._handle_center(self.maximum())
        if start_x == end_x:
            return None
        fraction = (point.x() - start_x) / (end_x - start_x)
        position = max(0, min(fraction * self._duration_ms, self._duration_ms - 1))
        return next((chapter for chapter in self._chapters
                     if chapter.start_ms <= position < chapter.end_ms), None)

    def _show_chapter_tooltip(self, chapter, global_pos):
        if chapter is not None:
            QToolTip.showText(global_pos, f"<span>{escape(chapter.title)}</span>", self)
        elif self._tooltip_chapter is not None:
            QToolTip.hideText()
        self._tooltip_chapter = chapter

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            self._show_chapter_tooltip(self._chapter_at(event.pos()), event.globalPos())
            return True
        if event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
            self._show_chapter_tooltip(None, QPoint())
        return super().event(event)

    def mouseMoveEvent(self, event):
        if self._tooltip_chapter is not None and QToolTip.isVisible():
            chapter = self._chapter_at(event.position().toPoint())
            if chapter != self._tooltip_chapter:
                self._show_chapter_tooltip(chapter, event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        boundary_times = {time for chapter in self._chapters for time in (chapter.start_ms, chapter.end_ms)
                          if 0 < time < self._duration_ms}
        if not boundary_times or self.maximum() == self.minimum():
            super().paintEvent(event)
            return

        option = QStyleOptionSlider()
        self.initStyleOption(option)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderGroove, self,
        )
        start_x = self._handle_center(self.minimum())
        end_x = self._handle_center(self.maximum())
        cuts = sorted(start_x + (end_x - start_x) * time / self._duration_ms for time in boundary_times)
        edges = [groove.left(), *cuts, groove.right() + 1]
        played_to = self._handle_center(self.sliderPosition())
        if self.sliderPosition() == self.minimum():
            played_to = edges[-1] if option.upsideDown else edges[0]
        elif self.sliderPosition() == self.maximum():
            played_to = edges[0] if option.upsideDown else edges[-1]
        played_left, played_right = (played_to, edges[-1]) if option.upsideDown else (edges[0], played_to)
        colors = self.window()._theme_colors()
        painter = QStylePainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index, (left, right) in enumerate(zip(edges, edges[1:])):
            # Keep shorter chapters visible even when only a few pixels wide.
            inset = min(1, (right - left) / 3)
            left += inset if index else 0
            right -= inset if index < len(cuts) else 0
            rect = QRectF(left, groove.y(), right - left, groove.height())
            path = QPainterPath()
            path.addRoundedRect(rect, 2, 2)
            painter.fillPath(path, QColor(colors["progress_unplayed"]))
            painter.save()
            painter.setClipRect(QRectF(played_left, groove.y(), played_right - played_left, groove.height()))
            painter.fillPath(path, QColor(colors["accent"]))
            painter.restore()
        option.subControls = QStyle.SubControl.SC_SliderHandle
        painter.drawComplexControl(QStyle.ComplexControl.CC_Slider, option)
        painter.end()
