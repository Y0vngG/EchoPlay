from datetime import datetime, timedelta, timezone
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget,
)

from echoplay.services.playlist_import import (
    QQ_RISING_CHART_ID, fetch_netease_charts, fetch_netease_chart_songs, fetch_qq_chart,
)
from echoplay.ui.widgets import OutlinedPushButton
from echoplay.ui.workers import Worker


class ChartSongDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        option.state &= ~QStyle.StateFlag.State_MouseOver
        if index.row() == self.parent()._hover_row and not (option.state & QStyle.StateFlag.State_Selected):
            dark = self.parent().window().theme == "dark"
            painter.fillRect(option.rect, QColor("#383e49" if dark else "#edeff1"))
        super().paint(painter, option, index)


class ChartSongModel(QAbstractTableModel):
    columns = ["排名", "歌曲", "歌手", "时长"]

    def __init__(self, parent):
        super().__init__(parent)
        self.songs = ()

    def replace(self, songs=()):
        self.beginResetModel()
        self.songs = songs
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.songs)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole) or not index.isValid():
            return None
        column = index.column()
        if role == Qt.ItemDataRole.ToolTipRole and column not in (1, 2):
            return None
        if column == 0:
            return str(index.row() + 1)
        song = self.songs[index.row()]
        if not song:
            return "暂无曲目信息" if column == 1 else ""
        if column == 1:
            return song.title
        if column == 2:
            return song.artist
        minutes, seconds = divmod(song.duration, 60)
        return f"{minutes}:{seconds:02d}" if song.duration else "\u2014"


class ChartSongTable(QTableView):
    def __init__(self):
        super().__init__()
        self._pointer_y = -1
        self._hover_row = -1
        self.setMouseTracking(True)
        self.setItemDelegate(ChartSongDelegate(self))
        self.setModel(ChartSongModel(self))
        self.model().modelReset.connect(self._sync_hover)
        self.verticalScrollBar().valueChanged.connect(self._sync_hover)

    def viewportEvent(self, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.MouseMove):
            self._pointer_y = event.position().toPoint().y()
            self._sync_hover()
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
            self._pointer_y = -1
            self._sync_hover()
        return super().viewportEvent(event)

    def _sync_hover(self):
        row = self.rowAt(self._pointer_y) if self._pointer_y >= 0 else -1
        if row == self._hover_row:
            return
        previous, self._hover_row = self._hover_row, row
        for changed in (previous, row):
            if 0 <= changed < self.model().rowCount():
                self.viewport().update(0, self.rowViewportPosition(changed),
                                       self.viewport().width(), self.rowHeight(changed))


class MusicCharts(QWidget):
    searchRequested = Signal(str)

    def __init__(self, start_worker):
        super().__init__()
        self._start_worker = start_worker
        self._cancel = Event()
        self._charts = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.boards = QListWidget()
        self.boards.setMinimumWidth(138)
        self.boards.setObjectName("chartBoards")
        self.boards.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.boards.currentRowChanged.connect(self._select)
        layout.addWidget(self.boards, 1)
        right = QVBoxLayout()
        layout.addLayout(right, 4)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setObjectName("chartTitle")
        header.addWidget(self.title, 1)
        self.retry = OutlinedPushButton("重新加载")
        self.retry.clicked.connect(self._retry)
        header.addWidget(self.retry)
        self.search = OutlinedPushButton("在 B 站搜索")
        self.search.clicked.connect(self._search)
        header.addWidget(self.search)
        right.addLayout(header)
        self.info = QLabel()
        self.info.setObjectName("mutedText")
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        right.addWidget(self.info)
        self.table = ChartSongTable()
        self.table.setObjectName("chartSongs")
        self.table.setAccessibleName("榜单歌曲")
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for column in (1, 2):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 56)
        self.table.setColumnWidth(3, 70)
        self.table.selectionModel().currentRowChanged.connect(self._sync_search)
        self.table.activated.connect(self._search)
        right.addWidget(self.table, 1)

    def apply_skin(self, excel):
        self.layout().setSpacing(0 if excel else 16)
        self.table.setShowGrid(excel)
        self.table.verticalHeader().setDefaultSectionSize(28 if excel else 40)

    def reset(self):
        self._cancel.set()
        self._charts = []
        self.boards.clear()
        self.table.model().replace()
        self.search.setEnabled(False)

    def load(self, platform):
        self.reset()
        self.platform = platform
        self.title.setText(platform + "排行榜")
        self.title.setToolTip("")
        self.boards.setAccessibleName(self.title.text())
        if platform == "QQ音乐":
            self._request(fetch_qq_chart, lambda result: self._populate(*result, selected_id=QQ_RISING_CHART_ID),
                          QQ_RISING_CHART_ID)
        else:
            self._request(fetch_netease_charts, self._populate)

    def _request(self, function, done, chart_id=None):
        self._cancel.set()
        self._cancel = token = Event()
        worker = Worker(function) if chart_id is None else Worker(function, chart_id, token)
        self.info.setText("正在加载…")
        self.retry.hide()
        self.search.setEnabled(False)
        worker.signals.succeeded.connect(lambda result: None if token.is_set() else done(result))
        worker.signals.failed.connect(lambda error: None if token.is_set() else self._failed())
        self._start_worker(worker)

    def _failed(self):
        self.info.setText("榜单加载失败，请稍后重试。")
        self.retry.show()

    def _retry(self):
        if self._charts:
            self._select(self.boards.currentRow())
        else:
            self.load(self.platform)

    def _populate(self, charts, songs=None, selected_id=None):
        self._charts = charts
        group = None
        row = 1
        for i, chart in enumerate(charts):
            if chart.group != group:
                group = chart.group
                heading = QListWidgetItem(group)
                heading.setFlags(Qt.ItemFlag.NoItemFlags)
                font = heading.font()
                font.setBold(True)
                heading.setFont(font)
                self.boards.addItem(heading)
            item = QListWidgetItem(chart.name)
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setToolTip(chart.name + "  " + chart.frequency)
            self.boards.addItem(item)
            if chart.id == selected_id:
                row = self.boards.count() - 1
        # QQ includes the default chart's songs in the directory response.
        self.boards.blockSignals(True)
        self.boards.setCurrentRow(row)
        self.boards.blockSignals(False)
        self._select(row, songs)

    def _select(self, row, songs=None):
        item = self.boards.item(row)
        index = item.data(Qt.ItemDataRole.UserRole) if item else None
        if index is None or not self._charts:
            return
        chart = self._charts[index]
        self.title.setText(self.platform + " · " + chart.name)
        self.title.setToolTip(chart.description)
        if songs is not None:
            self._show_songs(chart, songs)
            return
        self.table.model().replace()
        if self.platform == "QQ音乐":
            def show_qq(result):
                charts, tracks = result
                current = next(item for item in charts if item.id == chart.id)
                self._show_songs(current, tracks)
            self._request(fetch_qq_chart, show_qq, chart.id)
        else:
            self._request(fetch_netease_chart_songs, lambda songs: self._show_songs(chart, songs), chart.id)

    def _show_songs(self, chart, songs):
        fields = [f"共 {chart.total} 首，已加载 {len(songs)} 首" if chart.total > len(songs) else f"{len(songs)} 首"]
        self.retry.setVisible(chart.total > len(songs))
        if chart.updated_ms:
            date = datetime.fromtimestamp(chart.updated_ms / 1000, timezone(timedelta(hours=8)))
            fields.append(f"{date:%Y-%m-%d} 更新")
        if chart.frequency and chart.frequency != "刚刚更新":
            fields.append(chart.frequency)
        if chart.plays:
            count = (f"{chart.plays / 1e8:.2f} 亿" if chart.plays >= 1e8 else
                     f"{chart.plays / 1e4:.1f} 万" if chart.plays >= 1e4 else str(chart.plays))
            fields.append(f"播放 {count} 次")
        self.info.setText("  ·  ".join(fields))
        self.table.model().replace(songs)
        self.table.scrollToTop()
        self._sync_search()

    def _current_song(self):
        row = self.table.currentIndex().row()
        songs = self.table.model().songs
        return songs[row] if 0 <= row < len(songs) else None

    def _sync_search(self):
        self.search.setEnabled(self._current_song() is not None)

    def _search(self):
        if song := self._current_song():
            self.searchRequested.emit(f"{song.title} {song.artist}".strip())
