from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from echoplay.models import Track


class PlaybackQueuePopup(QFrame):
    def __init__(self, anchor, parent):
        # An overlay keeps the anchor's second click on the normal button path.
        super().__init__(parent)
        self.anchor = anchor
        self.setObjectName("playbackQueuePopup")
        self.setAccessibleName("待播列表")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(360)
        self._displayed_queue = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        header = QHBoxLayout()
        title = QLabel("待播列表")
        title.setStyleSheet("font-weight: 600;")
        header.addWidget(title)
        header.addStretch()
        self.mode_label = QLabel()
        self.mode_label.setObjectName("mutedText")
        header.addWidget(self.mode_label)
        layout.addLayout(header)

        self.tracks = QListWidget()
        self.tracks.setObjectName("playbackQueueTracks")
        self.tracks.setAccessibleName("待播歌曲")
        self.tracks.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tracks.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tracks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.tracks)
        self.empty_message = QLabel("暂无待播歌曲。")
        self.empty_message.setObjectName("mutedText")
        self.empty_message.setWordWrap(True)
        layout.addWidget(self.empty_message)
        self.hide()

    def set_queue(self, mode: str, tracks: list[Track], *, titles: list[str] | None = None):
        captions = tuple(titles) if titles is not None else tuple(
            "  ·  ".join(filter(None, (track.title, track.display_artist))) for track in tracks
        )
        content = (mode, tuple(tracks), captions)
        if content == self._displayed_queue:
            return
        self._displayed_queue = content
        self.mode_label.setText(mode)
        self.tracks.clear()
        row_height = max(30, self.tracks.fontMetrics().height() + 12)
        for track, caption in zip(tracks, captions):
            item = QListWidgetItem(caption)
            item.setToolTip(caption)
            item.setData(Qt.ItemDataRole.UserRole, track)
            item.setSizeHint(QSize(0, row_height))
            self.tracks.addItem(item)
        self.tracks.setFixedHeight(min(8, len(tracks)) * row_height)
        self.tracks.setVisible(bool(tracks))
        self.empty_message.setVisible(not tracks)
        self.adjustSize()
        if self.isVisible():
            self.move_above_button()

    def move_above_button(self):
        parent = self.parentWidget()
        corner = self.anchor.mapTo(parent, QPoint(self.anchor.width(), 0))
        x = max(0, min(corner.x() - self.width(), parent.width() - self.width()))
        self.move(x, max(0, corner.y() - self.height() - 6))

    def showEvent(self, event):
        QApplication.instance().installEventFilter(self)
        super().showEvent(event)
        self.adjustSize()
        self.move_above_button()
        QTimer.singleShot(0, self, self.move_above_button)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible():
            self.move_above_button()

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        event_type = event.type()
        if event_type == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
            point = event.globalPosition().toPoint()
            inside_queue = self.rect().contains(self.mapFromGlobal(point))
            inside_anchor = self.anchor.rect().contains(self.anchor.mapFromGlobal(point))
            if not inside_queue and not inside_anchor:
                self.hide()
        elif (event_type == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape
              and isinstance(watched, QWidget) and watched.window() is self.parentWidget()):
            self.hide()
            return True
        elif watched is self.parentWidget() and event_type in (
            QEvent.Type.Hide, QEvent.Type.Resize, QEvent.Type.WindowDeactivate
        ):
            self.hide()
        return super().eventFilter(watched, event)
