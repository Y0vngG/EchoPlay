"""Create an empty playlist or preview tracks before importing a source."""

from pathlib import Path
import sqlite3
from threading import Event

from PySide6.QtCore import QEvent, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QVBoxLayout,
)

from echoplay.services.playlist_import import (
    AUDIO_EXTENSIONS, BiliFavoritePreviewCache, fetch_bili_favorite_folders, prepare_bili_favorite_import,
    prepare_playlist_import,
)
from echoplay.services.playlist_import_job import ImportSource, latest_import_source, run_import_job
from echoplay.ui.widgets import OutlinedPushButton, PlainTextInput, PlaylistDestinationCombo, paint_selection_checkbox
from echoplay.ui.workers import Worker


_SOURCES = (
    ("favorites", "B站收藏夹"),
    ("online", "在线歌单"),
    ("text", "歌曲列表"),
    ("files", "本地音乐文件"),
)
_FOLDER_ROLE = Qt.ItemDataRole.UserRole + 1


class _ImportCheckDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        super().paint(painter, option, index)
        if option.features & QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator:
            indicator = option.widget.style().subElementRect(
                QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, option.widget,
            )
            paint_selection_checkbox(painter, indicator, option.palette, option.checkState == Qt.CheckState.Checked)


class _FavoriteFolderDelegate(_ImportCheckDelegate):
    def editorEvent(self, event, model, option, index):
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            return False
        if event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() != Qt.MouseButton.LeftButton or not option.rect.contains(event.position().toPoint()):
                return False
            checked = Qt.CheckState(index.data(Qt.ItemDataRole.CheckStateRole)) == Qt.CheckState.Checked
            return model.setData(index, Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked,
                                 Qt.ItemDataRole.CheckStateRole)
        return super().editorEvent(event, model, option, index)


class PlaylistCreateDialog(QDialog):
    _favorite_progress = Signal(str)
    _job_progress = Signal(object)

    def __init__(self, parent, cookies, start_worker, checkpoint_path=None, *, playlists=(), favorites=False):
        super().__init__(parent)
        self._cookies = cookies
        self._start_worker = start_worker
        self._cancelled = Event()
        self._checkpoint_path = checkpoint_path
        self._job_cancel = Event()
        self._job_id = None
        self._job_completed = False
        self._resume_folders = set()
        self._loading = False
        self._files = []
        self._folders_loaded = False
        self._favorite_previews = ()
        self._favorite_cache = BiliFavoritePreviewCache()
        self._favorite_excluded = set()
        self._suggested_name = ""
        self._playlist_names = {name for _, name in playlists}
        self._favorites = favorites
        self._favorite_job_kind = "favorite-folders" if favorites else "favorites"
        kind = "收藏夹" if favorites else "歌单"
        self.destination_selected = False
        self.destination_playlist_id = None
        self.setWindowTitle(f"新建{kind}")
        self.setMinimumWidth(500)
        layout = QVBoxLayout(self)

        caption = QLabel(f"{kind}名称")
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(f"输入{kind}名称或选择{kind}导入")
        caption.setBuddy(self.name_input)
        layout.addWidget(caption)
        name_row = QHBoxLayout()
        name_row.addWidget(self.name_input, 1)
        self.destination = PlaylistDestinationCombo(
            playlists, self.name_input, default_label="全部收藏" if favorites else "全部歌曲", arrow_only=True,
        )
        self.destination.setAccessibleName(f"选择导入目标{kind}")
        self.destination.setToolTip(self.destination.accessibleName())
        self.name_input.setTextMargins(0, 0, self.destination.width(), 0)
        name_actions = QHBoxLayout(self.name_input)
        name_actions.setContentsMargins(0, 2, 2, 2)
        name_actions.addStretch()
        name_actions.addWidget(self.destination)
        sources = (("favorites", "B站收藏夹"), ("files", "本地文件")) if favorites else _SOURCES
        self.source = PlaylistDestinationCombo(sources, self, default_label=None if favorites else "空白歌单")
        if favorites:
            self.source.setPlaceholderText("选择导入来源")
            self.source.setCurrentIndex(-1)
        self.source.setAccessibleName(f"{kind}来源")
        name_row.addWidget(self.source)
        layout.addLayout(name_row)
        self.name_error = QLabel(f"已存在同名{kind}。可修改名称或从下拉菜单选择该{kind}。")
        self.name_error.setObjectName("settingsDescription")
        self.name_error.setWordWrap(True)
        self.name_error.hide()
        layout.addWidget(self.name_error)

        self.link = QLineEdit()
        self.link.setAccessibleName("来源链接")
        self.link.setPlaceholderText("粘贴网易云音乐或 QQ 音乐的公开歌单链接")
        layout.addWidget(self.link)
        self.favorite_folders = QListWidget()
        self.favorite_folders.setObjectName("biliFavoriteFolders")
        self.favorite_folders.setAccessibleName("选择 B 站收藏夹")
        self.favorite_folders.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.favorite_folders.setItemDelegate(_FavoriteFolderDelegate(self.favorite_folders))
        self.favorite_folders.setMinimumHeight(120)
        self.favorite_folders.setMaximumHeight(190)
        self.favorite_folders.itemChanged.connect(self._reset_preview)
        layout.addWidget(self.favorite_folders)
        self.retry_folders = OutlinedPushButton("重新读取收藏夹")
        self.retry_folders.clicked.connect(self._load_folders)
        layout.addWidget(self.retry_folders)
        self.song_list = PlainTextInput("每行输入一首，格式为「歌名 - 歌手」，也可输入 B 站视频链接或 BV 号")
        self.song_list.setObjectName("playlistImportText")
        self.song_list.setAccessibleName("歌曲列表")
        self.song_list.setFixedHeight(110)
        layout.addWidget(self.song_list)
        self.file_button = OutlinedPushButton("选择音乐文件")
        self.file_button.clicked.connect(self._choose_files)
        layout.addWidget(self.file_button)

        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("settingsDescription")
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setObjectName("playlistImportProgress")
        self.progress.setAccessibleName(f"{kind}导入进度")
        self.progress.setFormat("%v / %m")
        self.progress.hide()
        layout.addWidget(self.progress)
        self.results = QListWidget()
        self.results.setObjectName("playlistImportPreview")
        self.results.setAccessibleName("导入预览")
        self.results.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.results.setItemDelegate(_ImportCheckDelegate(self.results))
        self.results.setUniformItemSizes(True)
        self.results.setMinimumHeight(140)
        self.results.itemChanged.connect(self._update_buttons)
        layout.addWidget(self.results)

        buttons = QDialogButtonBox()
        self.confirm = OutlinedPushButton("创建")
        self.confirm.setDefault(True)
        buttons.addButton(self.confirm, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(OutlinedPushButton("取消"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.preview = OutlinedPushButton("预览导入")
        self.preview.setAutoDefault(False)
        self.preview.clicked.connect(self._load_preview)
        buttons.addButton(self.preview, QDialogButtonBox.ButtonRole.ActionRole)
        self.pause = OutlinedPushButton("暂停")
        self.pause.setAutoDefault(False)
        self.pause.clicked.connect(self._pause_import)
        buttons.addButton(self.pause, QDialogButtonBox.ButtonRole.ActionRole)
        self.pause.hide()
        layout.addWidget(buttons)

        self.name_input.textChanged.connect(self._update_buttons)
        self.name_input.textEdited.connect(self._use_new_playlist)
        self.destination.activated.connect(self._choose_destination)
        self.link.textChanged.connect(self._reset_preview)
        self.song_list.textChanged.connect(self._reset_preview)
        self.source.currentIndexChanged.connect(self._change_source)
        self._favorite_progress.connect(self._show_favorite_progress, Qt.ConnectionType.QueuedConnection)
        self._job_progress.connect(self._show_job_progress, Qt.ConnectionType.QueuedConnection)
        self._change_source()
        self.name_input.setFocus()

    @property
    def tracks(self):
        return list(self._checked_tracks().get(None, {}).values())

    @property
    def destination_tracks(self):
        if self.source.currentData() != "favorites":
            return self.tracks
        return list({
            track.playlist_id: track
            for _, tracks in self.favorite_playlists
            for track in tracks
        }.values())

    def _choose_destination(self, index):
        self.destination_selected = True
        self.destination_playlist_id = self.destination.itemData(index)
        self.name_input.setText(self.destination.itemText(index))
        if self.source.findText("空白歌单") >= 0:
            had_source = self.source.currentData() is not None
            blocked = self.source.blockSignals(True)
            self.source.removeItem(0)
            if not had_source:
                self.source.setCurrentIndex(0)
            self.source.blockSignals(blocked)
            if not had_source:
                self._change_source()
        elif self.source.currentIndex() < 0:
            self.source.setCurrentIndex(0)
        self._update_buttons()
        if self.source.currentData() == "favorites" and self.results.isHidden() and not self._loading:
            self._show_folder_instruction()
        self.adjustSize()

    def _use_new_playlist(self, _text):
        if not self.destination_selected:
            return
        self.destination_selected = False
        self.destination_playlist_id = None
        if not self._favorites and self.source.findText("空白歌单") < 0:
            blocked = self.source.blockSignals(True)
            self.source.insertItem(0, "空白歌单")
            self.source.blockSignals(blocked)
        self._update_buttons()
        if self.source.currentData() == "favorites" and self.results.isHidden() and not self._loading:
            self._show_folder_instruction()
        self.adjustSize()

    @property
    def completed_job_id(self):
        return self._job_id if self._job_completed else None

    @property
    def favorite_playlists(self):
        if self.source.currentData() != "favorites":
            return []
        single_folder = len(self._favorite_previews) == 1
        selected = self._checked_tracks()
        playlists = []
        for index, preview in enumerate(self._favorite_previews):
            tracks = list(selected.get(index, {}).values())
            if tracks or (not preview.error and not preview.matches):
                name = self.name_input.text().strip() if single_folder else preview.folder.title
                playlists.append((name, tracks))
        return playlists

    def _checked_tracks(self):
        tracks = {}
        for row in range(self.results.count()):
            item = self.results.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                track = item.data(Qt.ItemDataRole.UserRole)
                tracks.setdefault(item.data(_FOLDER_ROLE), {}).setdefault(track.playlist_id, track)
        return tracks

    def accept(self):
        if self.confirm.isEnabled():
            super().accept()

    def done(self, result):
        self._cancelled.set()
        self._job_cancel.set()
        super().done(result)

    def _change_source(self):
        source = self.source.currentData()
        self.link.setVisible(source == "online")
        self.link.clear()
        self.retry_folders.hide()
        self.favorite_folders.setVisible(source == "favorites" and self.favorite_folders.count() > 0)
        self.song_list.setVisible(source == "text")
        self.file_button.setVisible(source == "files")
        self.preview.setVisible(source is not None)
        self._reset_preview()
        self._restore_import_source(source)
        if source == "favorites" and not self._folders_loaded:
            self._load_folders()
        elif source == "favorites":
            self._show_folder_instruction()
        self.adjustSize()

    def _restore_import_source(self, source):
        self._resume_folders.clear()
        if self._checkpoint_path is None or source not in ("favorites", "online", "text"):
            return
        try:
            saved = latest_import_source(self._checkpoint_path, self._favorite_job_kind if source == "favorites" else source)
        except (OSError, sqlite3.Error):
            return
        if saved is None:
            return
        if source == "online":
            self.link.setText(saved.text)
        elif source == "text" and not self.song_list.toPlainText():
            self.song_list.setPlainText(saved.text)
        elif source == "favorites":
            self._resume_folders = {folder.id for folder in saved.folders}
            for index in range(self.favorite_folders.count()):
                item = self.favorite_folders.item(index)
                folder = item.data(Qt.ItemDataRole.UserRole)
                item.setCheckState(Qt.CheckState.Checked if folder.id in self._resume_folders
                                   else Qt.CheckState.Unchecked)
        self.preview.setText("继续预览")

    def _checked_folders(self):
        return tuple(self.favorite_folders.item(index).data(Qt.ItemDataRole.UserRole)
                     for index in range(self.favorite_folders.count())
                     if self.favorite_folders.item(index).checkState() == Qt.CheckState.Checked)

    def _load_folders(self):
        self.retry_folders.hide()
        if not self._cookies.get("SESSDATA"):
            self.status.setText("请先在 EchoPlay 设置中登录 B 站账号。")
            self.status.show()
            return
        self.status.setText("正在读取账号的 B 站收藏夹…")
        self.status.show()
        self._set_loading(True)
        self._run_worker(fetch_bili_favorite_folders, self._show_folders, self._show_folder_error,
                         self._cookies, self._cancelled)

    @Slot(object)
    def _show_folders(self, folders):
        if self._cancelled.is_set():
            return
        self._folders_loaded = True
        self.favorite_folders.blockSignals(True)
        self.favorite_folders.clear()
        for folder in folders:
            label = f"{folder.title}  ·  {folder.count} 个视频" if folder.count is not None else folder.title
            item = QListWidgetItem(label, self.favorite_folders)
            item.setData(Qt.ItemDataRole.UserRole, folder)
            item.setCheckState(Qt.CheckState.Checked if folder.id in self._resume_folders else Qt.CheckState.Unchecked)
        self.favorite_folders.blockSignals(False)
        self.favorite_folders.setVisible(bool(folders))
        self._show_folder_instruction()
        self._set_loading(False)
        self.adjustSize()

    def _show_folder_instruction(self):
        if not self._folders_loaded:
            return
        instruction = ("勾选一个或多个收藏夹，所选曲目会加入当前导入目标。" if self.destination_selected
                       else "勾选一个或多个收藏夹，每个 B 站收藏夹分别导入一个本地收藏夹。" if self._favorites
                       else "勾选一个或多个收藏夹，每个收藏夹分别导入一份歌单。")
        self.status.setText(instruction
                            if self.favorite_folders.count() else "当前 B 站账号没有收藏夹。")
        self.status.show()

    @Slot(str)
    def _show_folder_error(self, message):
        if not self._cancelled.is_set():
            self._show_error(message)
            self.retry_folders.show()
            self.adjustSize()

    def _choose_files(self):
        patterns = " ".join(f"*.{extension}" for extension in AUDIO_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(self, "选择音乐文件", "", f"音乐文件 ({patterns})")
        if files:
            self._files = files
            self.file_button.setText(f"已选择 {len(files)} 个文件 · 重新选择")
            self.file_button.setToolTip("\n".join(Path(file).name for file in files[:10]))
            self._reset_preview()

    def _update_buttons(self, *_):
        source = self.source.currentData()
        name = self.name_input.text().strip()
        if source == "favorites":
            folders = self._checked_folders()
            self.name_input.setReadOnly(not self.destination_selected and len(folders) > 1)
            has_input = bool(folders)
            can_confirm = bool(self.favorite_playlists) and (len(folders) > 1 or bool(name))
        else:
            self.name_input.setReadOnly(False)
            has_input = bool(self._files if source == "files" else self.song_list.toPlainText().strip()
                             if source == "text" else self.link.text().strip())
            can_confirm = bool(name) and (source is None or bool(self.tracks))
        duplicate = (not self.destination_selected and name in self._playlist_names
                     and (source != "favorites" or len(folders) <= 1))
        if self.name_error.isHidden() == duplicate:
            self.name_error.setVisible(duplicate)
            self.adjustSize()
        if self.destination_selected:
            can_confirm = source is not None and bool(self.destination_tracks)
        self.confirm.setText("导入" if self.destination_selected else "导入并创建" if source else "创建")
        self.preview.setEnabled(source is not None and has_input and not duplicate and not self._loading)
        self.confirm.setEnabled(can_confirm and not duplicate and not self._loading)

    def _reset_preview(self):
        was_preview_visible = not self.results.isHidden()
        self._favorite_previews = ()
        self.results.clear()
        self.results.hide()
        self.progress.hide()
        self._job_id = None
        self._job_completed = False
        self.preview.setText("预览导入")
        self.status.clear()
        self.status.hide()
        if self.source.currentData() == "favorites":
            self._show_folder_instruction()
        self._update_buttons()
        if was_preview_visible:
            layout = self.layout()
            layout.activate()
            width = self.width()
            height = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else self.sizeHint().height()
            self.resize(width, height)

    def _set_loading(self, loading):
        self._loading = loading
        for widget in (self.destination, self.source, self.link, self.favorite_folders, self.song_list, self.file_button):
            widget.setEnabled(not loading)
        self.pause.setVisible(loading and self._job_id is not None)
        self._update_buttons()

    def _load_preview(self):
        source = self.source.currentData()
        text = self.song_list.toPlainText().strip() if source == "text" else self.link.text().strip()
        self._favorite_excluded = set()
        if source == "favorites":
            for row in range(self.results.count()):
                item = self.results.item(row)
                track = item.data(Qt.ItemDataRole.UserRole)
                if track is not None and item.checkState() == Qt.CheckState.Unchecked:
                    folder = self._favorite_previews[item.data(_FOLDER_ROLE)].folder
                    self._favorite_excluded.add((folder.id, track.playlist_id))
        self._reset_preview()
        self.status.setText("正在读取所选收藏夹的曲目…" if source == "favorites"
                            else "正在读取本地文件…" if source == "files"
                            else "正在读取来源并匹配 B 站音源…")
        self.status.show()
        if self._checkpoint_path is not None and source in ("favorites", "online", "text"):
            request = ImportSource(self._favorite_job_kind if source == "favorites" else source,
                                   "" if source == "favorites" else text,
                                   self._checked_folders() if source == "favorites" else ())
            self._job_id = request.key
            self._job_cancel = Event()
            self.progress.setRange(0, 0)
            self.progress.show()
            self.pause.setEnabled(True)
            self._set_loading(True)
            self.adjustSize()
            self._run_worker(run_import_job, self._show_job_outcome, self._show_error,
                             self._checkpoint_path, request, self._cookies, self._job_cancel,
                             self._job_progress.emit)
        elif source == "favorites":
            self._set_loading(True)
            self._run_worker(prepare_bili_favorite_import, self._show_favorite_preview, self._show_error,
                             self._checked_folders(), self._cookies, self._cancelled,
                             self._favorite_cache, self._favorite_progress.emit,
                             **({"expand_parts": False} if self._favorites else {}))
        else:
            self._set_loading(True)
            self._run_worker(prepare_playlist_import, self._show_preview, self._show_error,
                             source, text, tuple(self._files), self._cancelled)

    def _pause_import(self):
        self._job_cancel.set()
        self.pause.setEnabled(False)
        self.status.setText("正在暂停并保存进度…")

    @Slot(object)
    def _show_job_progress(self, progress):
        if not self._cancelled.is_set():
            self.progress.setRange(0, progress.total)
            self.progress.setValue(min(progress.completed, progress.total))
            self.status.setText(progress.message)

    @Slot(object)
    def _show_job_outcome(self, outcome):
        if self._cancelled.is_set():
            return
        self._show_job_progress(outcome.progress)
        if outcome.preview is None:
            if outcome.progress.total == 0:
                self.progress.setRange(0, 1)
                self.progress.setValue(0)
            self.preview.setText("继续预览")
            self._set_loading(False)
        else:
            self._job_completed = True
            if self.source.currentData() == "favorites":
                self._show_favorite_preview(outcome.preview)
            else:
                self._show_preview(outcome.preview)

    def _run_worker(self, function, succeeded, failed, *args, **kwargs):
        worker = Worker(function, *args, **kwargs)
        worker.signals.succeeded.connect(succeeded, Qt.ConnectionType.QueuedConnection)
        worker.signals.failed.connect(failed, Qt.ConnectionType.QueuedConnection)
        self._start_worker(worker)

    @Slot(str)
    def _show_favorite_progress(self, message):
        if self._loading and not self._cancelled.is_set():
            self.status.setText(message)

    @Slot(object)
    def _show_favorite_preview(self, previews):
        if self._cancelled.is_set():
            return
        self._favorite_previews = previews
        if len(previews) == 1:
            self._suggest_name(previews[0].folder.title)
        elif not self.destination_selected:
            self.name_input.clear()
        matched = unavailable = failed = 0
        self.results.blockSignals(True)
        self.results.setUpdatesEnabled(False)
        for index, preview in enumerate(previews):
            heading = QListWidgetItem(preview.folder.title, self.results)
            font = heading.font()
            font.setBold(True)
            heading.setFont(font)
            if preview.error:
                outcome = "部分内容未读到" if preview.matches else "读取未完成"
                QListWidgetItem(f"{outcome} · {preview.error}", self.results)
                failed += 1
            elif not preview.matches:
                QListWidgetItem("空收藏夹", self.results)
            for label, track in preview.matches:
                item = self._add_preview_row(label, track)
                item.setData(_FOLDER_ROLE, index)
                if track is not None and (preview.folder.id, track.playlist_id) in self._favorite_excluded:
                    item.setCheckState(Qt.CheckState.Unchecked)
                matched += track is not None
                unavailable += track is None
        self.results.blockSignals(False)
        self.results.show()
        self.results.setUpdatesEnabled(True)
        detail = f"，{failed} 个收藏夹未读完" if failed else ""
        self.status.setText(f"可导入 {matched} 条，{unavailable} 条不可用{detail}。")
        if failed:
            self.preview.setText("重试未读内容")
        self._set_loading(False)
        self.adjustSize()

    def _suggest_name(self, name):
        if not self.destination_selected and self.name_input.text().strip() in ("", self._suggested_name):
            self.name_input.setText(name)
            self._suggested_name = name

    def _add_preview_row(self, label, track):
        if track is None:
            return QListWidgetItem(f"{label} · 未匹配", self.results)
        candidate = track.video_title or track.title
        item = QListWidgetItem(f"{label}  →  {candidate}" if label != candidate else label, self.results)
        item.setData(Qt.ItemDataRole.UserRole, track)
        item.setCheckState(Qt.CheckState.Checked)
        if self.source.currentData() != "favorites":
            item.setToolTip(f"{candidate}\n{track.page_url}")
        return item

    @Slot(object)
    def _show_preview(self, preview):
        if self._cancelled.is_set():
            return
        self._suggest_name(preview.name)
        matched = 0
        self.results.blockSignals(True)
        for label, track in preview.matches:
            self._add_preview_row(label, track)
            matched += track is not None
        self.results.blockSignals(False)
        self.results.show()
        if self.source.currentData() == "files":
            self.status.setText(f"可导入 {matched} 首本地歌曲。可取消勾选。")
        else:
            self.status.setText(f"匹配 {matched} 条，未匹配 {len(preview.matches) - matched} 条。可取消勾选。")
        self._set_loading(False)
        self.adjustSize()

    @Slot(str)
    def _show_error(self, message):
        if not self._cancelled.is_set():
            self.status.setText(message)
            if self._job_id is not None:
                self.preview.setText("继续预览")
            self._set_loading(False)
