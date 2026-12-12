from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum, IntEnum
from html import escape
from math import ceil
from pathlib import Path
from threading import Event
from time import monotonic, time
import logging
from random import shuffle
import re
import sqlite3
import sys
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from PySide6.QtCore import (
    QByteArray,
    QBuffer,
    QCollator,
    QStringListModel,
    QIODevice,
    QEvent,
    QItemSelectionModel,
    QLocale,
    QPoint,
    QRect,
    QSettings,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QIcon,
    QImage,
    QImageReader,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMainWindow,
    QFrame,
    QMessageBox,
    QPushButton,
    QSlider,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from echoplay.library_naming import (
    TitleSuggestions,
    library_add_phrases,
    name_collection_tracks,
    suggest_library_title,
)
from echoplay.models import CreatorSubscription, Track, VideoChapter
from echoplay.services.auth import clear_session, load_session, save_session
from echoplay.services.bilibili import (
    SEARCH_PAGE_URL,
    SEARCH_PAUSE_MESSAGES,
    BilibiliError,
    check_creator_updates,
    fetch_account_avatar,
    fetch_account_profile,
    fetch_cover,
    fetch_creator_profile,
    fetch_creator_videos,
    fetch_music_chart,
    cached_cover,
    fetch_search_suggestions,
    fetch_video_from_url,
    fetch_video_pages,
    is_video_link,
    normalize_video_id,
    search_creator_public_videos,
    search_keyword_candidates,
    search_videos,
)
from echoplay.services.playback import (
    AudioStream,
    StreamingAudioDevice,
    fetch_video_chapters,
    resolve_audio_stream,
)
from echoplay.services.prefetch import AudioPrefetch
from echoplay.services.range_audio import RangeAudioDevice
from echoplay.services.single_instance import activate_window
from echoplay.services.stream_quality import STREAM_QUALITIES, DEFAULT_STREAM_QUALITY
from echoplay.storage import LibraryStore, PLAYBACK_HISTORY_LIMIT
from echoplay.ui.icons import _set_taskbar_large_icon, _asset_path, _make_brand_logo, _make_control_icon
from echoplay.ui.library_add_dialog import LibraryAddDialog, choose_playlist_destination
from echoplay.services.playlist_import_job import finish_import_job
from echoplay.ui.playlist_create_dialog import PlaylistCreateDialog
from echoplay.ui.music_charts import MusicCharts
from echoplay.ui.library_helpers import item_for_widget
from echoplay.ui.playback_queue_popup import PlaybackQueuePopup
from echoplay.ui.playback_slider import PlaybackProgressSlider
from echoplay.ui.settings import SettingsMixin
from echoplay.ui.theme import ThemeMixin
from echoplay.ui.widgets import (
    DiscoveryCard,
    RecommendationCard,
    ExcelCellPanel,
    ExcelDetailListWidget,
    LibraryCollectionList,
    ExcelPlaybackCell,
    PlaybackStatusLabel,
    OutlinedPushButton,
    OutlinedToolButton,
    ButtonPointerState,
    ControlAppearance,
    ExcelControlBorders,
    ExcelPageGrid,
    ThemeToggle,
    ExcelSheetStack,
    ExcelSheetRowHeader,
    ExcelSidebar,
    ExcelRibbonImage,
    SubscriptionListWidget,
    SubscriptionUpdateBadge,
    SmoothScrollArea,
    SettingsDetailLabel,
    MarqueeLabel,
    SearchResultRow,
    SearchResultContainer,
    SearchResultDetails,
    SearchInput,
    RecentSearchPopup,
    AddToLibraryButton,
    ExcelSearchListWidget,
    ExcelLibraryListWidget,
    LibraryColumnHeader,
    worksheet_column_edges,
)
from echoplay.ui.workers import Worker
from echoplay.ui.window_frame import WindowTitleBar, WindowsTextInputCursor, WindowsWindowFrame

if TYPE_CHECKING:
    from echoplay.ui.login_dialog import BilibiliLoginDialog


_BVID_PATTERN = re.compile(r"BV[0-9A-Za-z]{10}")
_PLAYBACK_INFO_MIN_WIDTH = 112
_LOOP_ICONS = {"列表循环": "repeat_all", "单曲循环": "repeat_one"}
_PLAYBACK_RATES = (2.5, 2.0, 1.75, 1.5, 1.25, 1.0)
_LONG_VIDEO_MS = 10 * 60 * 1000
_LIBRARY_COVER_RETRY_SECONDS = 15
_BILIBILI_TIMEZONE = timezone(timedelta(hours=8))
_CREATOR_RETRY_MS = 800
_CREATOR_RESTRICTION_RETRY_MS = 1000
_SUBSCRIPTION_CHECK_INTERVAL_MS = 5 * 60 * 1000


class _PlaybackStatus(Enum):
    READY = "就绪"
    RESOLVING = "解析中"
    LOADING = "正在加载"
    DECODING = "解码中"
    AUDIO_READY = "音频就绪"
    BUFFERING = "缓冲中"
    SEEKING = "跳转中"
    SEEK_PAUSED = "跳转暂停"
    WAITING_FOR_DATA = "等待数据"
    LOADING_PARTS = "正在获取分 P…"
    PLAYING = "正在播放"
    PAUSED = "已暂停"
    STOPPED = "已停止"
    ENDED = "播放已结束"
    FAILED = "播放失败"


class _LibraryMode(IntEnum):
    PLAYLISTS = 0
    ARTISTS = 1
    FAVORITES = 2


@dataclass(frozen=True)
class _FavoritesScope:
    folder_id: int | None


class MainWindow(SettingsMixin, ThemeMixin, QMainWindow):
    _subscription_update_found = Signal(object)
    _audio_stream_ready = Signal(object, object)
    _audio_stream_failed = Signal(str, str)
    _audio_device_ready = Signal(object, object, object)
    _audio_download_complete = Signal(str, int, object)
    _audio_download_failed = Signal(str, str, object)
    _audio_download_progress = Signal(str, int, int)
    SHORTCUT_DEFAULTS = {
        "previous": "Ctrl+Alt+Left",
        "next": "Ctrl+Alt+Right",
        "play_pause": "Ctrl+Alt+Space",
        "minimize": "Ctrl+Alt+M",
    }
    SHORTCUT_LABELS = {
        "previous": "上一首",
        "next": "下一首",
        "play_pause": "播放/暂停",
        "minimize": "最小化/恢复窗口",
    }
    TASKBAR_ICON_PRESETS = (
        ("current", "EchoPlay", "echoplay.png"),
        ("excel", "Excel", "microsoft_office_excel_logo_icon.png"),
        ("word", "Word", "microsoft_office_word_logo_icon.png"),
        ("wps_spreadsheet", "WPS 表格", "wpsofficeetmain.png"),
        ("wps_writer", "WPS 文字", "wpsofficewpsmain.png"),
    )

    def __init__(self, store: LibraryStore):
        super().__init__()
        self.store = store
        self._audio_stream_ready.connect(
            self._on_audio_stream_ready, Qt.ConnectionType.QueuedConnection
        )
        self._audio_stream_failed.connect(
            self._on_audio_stream_failed, Qt.ConnectionType.QueuedConnection
        )
        self._audio_device_ready.connect(
            self._on_audio_device_ready, Qt.ConnectionType.QueuedConnection
        )
        self._audio_download_complete.connect(
            self._on_audio_download_complete, Qt.ConnectionType.QueuedConnection
        )
        self._audio_download_failed.connect(
            self._on_audio_download_failed, Qt.ConnectionType.QueuedConnection
        )
        self._audio_download_progress.connect(
            self._on_audio_download_progress, Qt.ConnectionType.QueuedConnection
        )
        self.bilibili_cookies = load_session()
        self.pool = QThreadPool.globalInstance()
        self.search_pool = QThreadPool(self)
        self.search_pool.setMaxThreadCount(2)
        self.cover_pool = QThreadPool(self)
        self.cover_pool.setMaxThreadCount(6)
        self.metadata_pool = QThreadPool(self)
        self.metadata_pool.setMaxThreadCount(2)
        self._result_epoch = 0
        self._displayed_history: tuple[Track, ...] = ()
        self._library_cover_pending: set[str] = set()
        self._library_cover_retry_after: dict[str, float] = {}
        self._library_cover_timer = QTimer(self)
        self._library_cover_timer.setSingleShot(True)
        self._library_cover_timer.timeout.connect(self._load_visible_library_covers)
        self._workers: set[Worker] = set()
        self._chapter_source: tuple[str, int] | None = None
        self._chapter_requests: set[tuple[str, int]] = set()
        self._chapter_cache: OrderedDict[tuple[str, int], tuple[VideoChapter, ...]] = OrderedDict()
        self._next_audio_prefetch = None
        self._preloaded_audio = None
        self._creator_generation = 0
        self._creator_id: int | None = None
        self._creator_avatar_url = ""
        self._creator_followers_count: int | None = None
        self._subscription_rows: dict[int, QListWidgetItem] = {}
        self._pending_subscription_profiles: set[int] = set()
        self._pending_subscription_avatars: set[str] = set()
        self._subscription_avatars: OrderedDict[str, QPixmap] = OrderedDict()
        self._subscription_counts = self.store.subscription_update_counts()
        self._subscription_check_cancelled: Event | None = None
        self._subscription_check_timer = QTimer(self)
        self._subscription_check_timer.setSingleShot(True)
        self._subscription_check_timer.timeout.connect(self._check_subscription_updates)
        self._subscription_update_found.connect(self._subscription_update_count_loaded, Qt.ConnectionType.QueuedConnection)
        self._creator_opened_at = 0
        self._creator_source: Track | None = None
        self._creator_keyword = ""
        self._creator_page = 1
        self._creator_loading = False
        self._creator_has_more = False
        self._creator_retry_timer = QTimer(self)
        self._creator_retry_timer.setSingleShot(True)
        self._creator_retry_timer.timeout.connect(self._auto_retry_creator_page)
        self._creator_scroll_value = 0
        self._creator_order = "pubdate"
        self._creator_public = False
        self._creator_total: int | None = None
        self._creator_seen: set[str] = set()
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.70)
        self.media_devices = QMediaDevices(self)
        self.media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)
        self.media_player = QMediaPlayer(self)
        self.media_player.setAudioOutput(self.audio_output)
        self.media_player.positionChanged.connect(self._on_position_changed)
        self.media_player.durationChanged.connect(self._on_duration_changed)
        self.media_player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.media_player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.media_player.bufferProgressChanged.connect(self._on_media_buffer_progress)
        self.media_player.errorOccurred.connect(self._on_media_error)
        self._playback_start_timer = QTimer(self)
        self._playback_start_timer.setSingleShot(True)
        self._playback_start_timer.setInterval(20000)
        self._playback_start_timer.timeout.connect(self._on_playback_start_timeout)
        self.audio_buffer: StreamingAudioDevice | RangeAudioDevice | None = None
        self._retired_audio_buffers: list[StreamingAudioDevice | RangeAudioDevice] = []
        self.current_track: Track | None = None
        self.playlist: list[Track] = []
        self._playback_uses_library_scope = False
        self._playback_library_scope: int | str | _FavoritesScope | None = None
        self._playback_result_tracks: tuple[Track, ...] | None = None
        self._playing_favorite: Track | None = None
        self._favorite_completed = False
        self._favorite_resume_ms = 0
        self._favorite_save_at = 0.0
        self._pending_result_playback_item: QListWidgetItem | Track | None = None
        # An empty tail stays visible as an empty queue until the next round.
        self._playback_queue_tail: list[tuple[str, int, bool]] | None = None
        self._shuffle_playlist_ids: set[tuple[str, int, bool]] = set()
        self._shuffle_remaining: list[tuple[str, int, bool]] = []
        self._seeking = False
        self._pending_seek_position: int | None = None
        self._resume_after_download = False
        self.pending_play_id: str | None = None
        self.active_play_id: str | None = None
        self.library_row_items: dict[tuple[str, int, bool], QListWidgetItem] = {}
        self._library_scope_cache = OrderedDict()
        self._displayed_library_tracks: list[Track] | None = None
        self._displayed_favorites: list[Track] | None = None
        self.library_collection_bvids: set[str] = set()
        self.selected_library_playlist_id: int | None = None
        self.selected_favorite_folder_id: int | None = None
        self._library_mode = _LibraryMode.PLAYLISTS
        self.selected_library_artist: str | None = None
        empty_page_pixmap = QPixmap(16, 16)
        empty_page_pixmap.fill(Qt.GlobalColor.transparent)
        self.empty_page_icon = QIcon(empty_page_pixmap)
        self.search_result_row_items: dict[int, QListWidgetItem] = {}
        self._result_rows_by_video: dict[str, set[int]] = defaultdict(set)
        self._highlighted_result_bvid: str | None = None
        self.search_result_play_indicators: dict[int, QFrame] = {}
        self.search_result_collection_badges: dict[int, QLabel] = {}
        self.search_result_containers: dict[int, QWidget] = {}
        self.search_result_page_panels: dict[int, QWidget] = {}
        self.search_result_page_lists: dict[int, QListWidget] = {}
        self.search_result_pages: dict[int, list[Track]] = {}
        self._video_pages_cache: OrderedDict[str, list[Track]] = OrderedDict()
        self._video_page_requests = {}
        self._pending_uploader_profiles: set[str] = set()
        self._uploader_open_request = None
        self.search_result_pages_pending: set[int] = set()
        self.search_result_pages_active: set[int] = set()
        self._expand_after_prefetch: set[int] = set()
        self._search_page_prefetch_failures: set[int] = set()
        self._search_page_prefetch_timer = QTimer(self)
        self._search_page_prefetch_timer.setSingleShot(True)
        self._search_page_prefetch_timer.setInterval(50)
        self._search_page_prefetch_timer.timeout.connect(self._prefetch_search_result_pages)
        self.search_keyword: str | None = None
        self._search_request_keyword: str | None = None
        self._search_result_keyword: str | None = None
        self._remaining_search_keywords: list[str] = []
        self._search_attempt_error: str | None = None
        self.search_generation = 0
        self._active_chart = None
        self._can_return_to_chart = False
        self.next_search_page = 1
        self._search_request_generation: int | None = None
        self._search_manual_retry_page: int | None = None
        self.search_has_more = False
        self._library_add_request: object | None = None
        self.search_result_bvids: set[str] = set()
        self.pending_search_result_click: QListWidgetItem | None = None
        self.search_result_click_timer = QTimer(self)
        self.search_result_click_timer.setSingleShot(True)
        self.search_result_click_timer.setInterval(
            QGuiApplication.styleHints().mouseDoubleClickInterval()
        )
        self.search_result_click_timer.timeout.connect(
            self._process_pending_search_result_click
        )
        self.login_dialog: BilibiliLoginDialog | None = None
        self.account_nickname: str | None = None
        self.account_is_vip = False
        self._account_avatar_ready = False
        self.setWindowTitle("EchoPlay")
        self.setMinimumSize(800, 550)
        self.settings = QSettings()
        self._preferred_sidebar_width = self.settings.value("appearance/sidebar_width", 0, type=int)
        saved_quality = self.settings.value("playback/stream_quality", DEFAULT_STREAM_QUALITY, type=str)
        self._preferred_stream_quality = (
            saved_quality if saved_quality in STREAM_QUALITIES else DEFAULT_STREAM_QUALITY
        )
        self.stream_quality = DEFAULT_STREAM_QUALITY
        self._taskbar_icon_source = self.settings.value(
            "appearance/taskbar_icon_source", "current", type=str
        )
        self._custom_taskbar_icon_path = self.settings.value(
            "appearance/custom_taskbar_icon_path", "", type=str
        )
        if self._taskbar_icon_source == "wps":
            self._taskbar_icon_source = "wps_writer"
        if self._taskbar_icon_source not in {
            "current",
            "excel",
            "word",
            "wps_spreadsheet",
            "wps_writer",
            "custom",
        }:
            self._taskbar_icon_source = "current"
        self._taskbar_icon_handle: int | None = None
        self._taskbar_shell_identity = None
        self._taskbar_shell_hwnd = None
        self._taskbar_icon_refresh_timer = QTimer(self)
        self._taskbar_icon_refresh_timer.setSingleShot(True)
        self._taskbar_icon_refresh_timer.setInterval(0)
        self._taskbar_icon_refresh_timer.timeout.connect(self._refresh_taskbar_icon)
        self.windowIconChanged.connect(lambda _icon: self._taskbar_icon_refresh_timer.start())
        saved_theme = self.settings.value("appearance/theme", "light", type=str)
        self.theme = saved_theme if saved_theme in ("light", "dark") else "light"
        saved_skin = self.settings.value("appearance/skin", "default", type=str)
        self.skin = saved_skin if saved_skin in ("default", "excel") else "default"
        self.library_notification = QLabel(self)
        self.library_notification.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.library_notification.setContentsMargins(16, 9, 16, 9)
        self.library_notification.setObjectName("libraryNotification")
        self.library_notification.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.library_notification.hide()
        self.library_notification_timer = QTimer(self)
        self.library_notification_timer.setSingleShot(True)
        self.library_notification_timer.setInterval(2500)
        self.library_notification_timer.timeout.connect(
            self.library_notification.hide
        )

        root = QWidget()
        root.setObjectName("mainRoot")
        self.window_title_bar = None
        if sys.platform == "win32":
            window_layout = QVBoxLayout(root)
            window_layout.setContentsMargins(0, 0, 0, 0)
            window_layout.setSpacing(0)
            self._window_layout = window_layout
            self.window_title_bar = WindowTitleBar(self)
            window_layout.addWidget(self.window_title_bar)
            body_root = QWidget()
            window_layout.addWidget(body_root, 1)
        else:
            body_root = root
        layout = QVBoxLayout(body_root)
        self.root_layout = layout
        self.excel_ribbon = self._make_excel_ribbon()
        self.excel_ribbon.setParent(root)
        self.excel_ribbon.setVisible(self.skin == "excel")
        layout.addWidget(self.excel_ribbon)
        self.excel_ribbon.installEventFilter(self)

        self.settings_account_label = SettingsDetailLabel(parent=root)
        self.account_avatar = QLabel(root)
        self.account_avatar.setObjectName("accountAvatar")
        self.account_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.account_avatar.setFixedSize(40, 40)
        self.login_button = OutlinedPushButton(root)
        self.login_button.clicked.connect(self.open_login_dialog)
        self.logout_button = OutlinedPushButton("退出登录", root)
        self.logout_button.clicked.connect(self.logout_bilibili)
        self.theme_toggle = ThemeToggle(self.theme, root)
        self.theme_toggle.themeChanged.connect(self._set_theme)

        self._update_account_status()

        self.search_tab = self._make_search_tab()
        self.library_tab = self._make_library_tab()
        self.settings_tab = self._make_settings_tab()
        self.history_tab = self._make_history_tab()
        self.creator_tab = self._make_creator_tab()
        self.subscriptions_tab = self._make_subscriptions_tab()
        self.page_stack = ExcelSheetStack()
        self.page_stack.setObjectName("pageStack")
        for page in (self.search_tab, self.library_tab, self.settings_tab, self.history_tab,
                     self.creator_tab, self.subscriptions_tab):
            self.page_stack.addWidget(page)

        self.sidebar = self._make_sidebar()
        self.page_stack.setCurrentWidget(self.library_tab)

        self.excel_headers = ExcelCellPanel((18, ExcelSheetStack.cell_height), 15)
        self.excel_corner = QLabel("◢", self.excel_headers)
        self.excel_corner.setObjectName("excelColumnHeader")
        self.excel_corner.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.excel_column_labels = []
        for index in range(14):
            label = QLabel(chr(ord("A") + index), self.excel_headers)
            label.setObjectName("excelColumnHeader")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.excel_column_labels.append(label)
        self.excel_first_row_number = ExcelSheetRowHeader(self.excel_headers, first_row=1)
        self.excel_first_row_number.setFixedHeight(ExcelSheetStack.cell_height)
        self.excel_first_row_number.setAccessibleName("1")
        self.excel_sheet_title = QLabel("EchoPlay", self.excel_headers)
        self.excel_sheet_title.setObjectName("excelSheetTitle")
        self.excel_sheet_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        sheet_content = QWidget()
        sheet_content_layout = QHBoxLayout(sheet_content)
        sheet_content_layout.setContentsMargins(0, 0, 0, 0)
        sheet_content_layout.setSpacing(0)
        self.excel_row_header = self._make_excel_row_header()
        self.excel_row_header.setParent(sheet_content)
        self.excel_row_header.setVisible(self.skin == "excel")
        sheet_content_layout.addWidget(self.excel_row_header)
        sheet_content_layout.addWidget(self.page_stack, 1)
        self.excel_sheet_content_layout = sheet_content_layout
        self.excel_sheet_content = sheet_content

        self.excel_content_scroll_area = SmoothScrollArea()
        self.excel_content_scroll_area.setObjectName("excelContentScrollArea")
        self.excel_content_scroll_area.setWidgetResizable(True)
        self.excel_content_scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.excel_content_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.excel_content_scroll_area.setWidget(sheet_content)
        self.page_stack.currentChanged.connect(
            self._update_excel_sheet_content_minimum_height
        )
        self.page_stack.currentChanged.connect(lambda _: self._search_page_prefetch_timer.start())
        self.page_stack.currentChanged.connect(self._sync_cache_monitor)

        self.excel_sheet_area = QWidget()
        self.excel_sheet_area.setObjectName("excelSheetArea")
        self.excel_sheet_layout = QVBoxLayout(self.excel_sheet_area)
        self.excel_sheet_layout.setContentsMargins(0, 0, 0, 0)
        self.excel_sheet_layout.setSpacing(0)
        self.excel_top_padding = QWidget()
        self.excel_top_padding.setObjectName("excelTopPadding")
        self.excel_top_padding.setFixedHeight(0)
        self.excel_sheet_layout.addWidget(self.excel_top_padding)
        self.excel_sheet_layout.addWidget(self.excel_headers, 0, Qt.AlignmentFlag.AlignLeft)
        self.excel_sheet_layout.addWidget(self.excel_content_scroll_area, 1)

        body = QHBoxLayout()
        self.body_layout = body
        body.setSpacing(0)
        body.addWidget(self.sidebar)
        body.addWidget(self.excel_sheet_area, 1)
        layout.addLayout(body, 1)
        layout.addWidget(self._make_playback_bar())
        self.excel_grid_timer = QTimer(self)
        self.excel_grid_timer.setSingleShot(True)
        self.excel_grid_timer.timeout.connect(self._sync_excel_grid_columns)
        self.excel_content_viewport = self.excel_content_scroll_area.viewport()
        self.excel_content_viewport.installEventFilter(self)
        self.excel_sheet_content.installEventFilter(self)
        self._excel_column_geometry = None
        for sheet in (self.page_stack, self.excel_search_view, self.excel_history_view,
                      self.library_excel_view, self.settings_excel_cells):
            sheet.installEventFilter(self)
        self.setCentralWidget(root)
        self.button_pointer_state = ButtonPointerState(self)
        self.result_row_pointer_state = ButtonPointerState(self)
        self.control_appearance = ControlAppearance(self)
        QGuiApplication.instance().installEventFilter(self.control_appearance)
        self._native_text_cursor = None
        if QGuiApplication.platformName() == "windows":
            self._native_text_cursor = WindowsTextInputCursor()
            QGuiApplication.instance().installNativeEventFilter(self._native_text_cursor)
        for button in self.findChildren(QAbstractButton):
            button.installEventFilter(self.button_pointer_state)
        outline_cells = (
            self.search_nav_button, self.subscriptions_nav_button, self.sidebar_history_button, self.settings_nav_button,
            *self.library_browse_modes.buttons(), self.excel_sheet_title,
            self.search_input, self.history_search_input, self.creator_search_input,
            self.library_filter, self.artist_search_input,
        )
        self.excel_control_borders = ExcelControlBorders(
            root, outline_cells, (self.excel_search_layout, self.discovery_grid, self.excel_history_layout,
                                  self.library_excel_layout, self.subscriptions_grid),
            self.library_playlist_list, self.add_playlist_button,
            self.settings_excel_scroll, (self.taskbar_icon_group, self.skin_option_group),
            (*self.discovery_cards, *self.recommendation_cards),
        )
        self._setup_shortcuts()
        self._apply_theme()
        self._sync_cache_monitor()
        self.media_player.seekableChanged.connect(self._on_seekable_changed)
        self.progress_slider.setEnabled(False)
        self.refresh_library()
        self._size_initial_window_for_playback_status()
        if self.window_title_bar is not None and QGuiApplication.platformName() == "windows":
            self._windows_frame = WindowsWindowFrame(self, self.window_title_bar)
            self._windows_frame.install()
        geometry = self.settings.value("window/geometry")
        if isinstance(geometry, QByteArray) and self.restoreGeometry(geometry):
            if self.isMinimized():
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self._reserve_playback_status_space()
        if self.bilibili_cookies.get("SESSDATA"):
            self._fetch_account_profile()

    def _make_sidebar(self):
        sidebar = ExcelSidebar(self.library_playlist_list, self.add_playlist_button)
        sidebar.setObjectName("appSidebar")
        sidebar.resize_handle.width_requested.connect(self._resize_sidebar)
        layout = QVBoxLayout(sidebar)
        self.sidebar_layout = layout

        self.sidebar_brand = QWidget()
        brand = QHBoxLayout(self.sidebar_brand)
        brand.setContentsMargins(4, 4, 0, 10)
        brand.setSpacing(8)
        self.sidebar_logo = QLabel()
        self.sidebar_logo.setFixedSize(26, 26)
        self.sidebar_logo.installEventFilter(self)
        brand.addWidget(self.sidebar_logo)
        title = QLabel("EchoPlay")
        title.setObjectName("brandTitle")
        brand.addWidget(title, 1)
        layout.addWidget(self.sidebar_brand)

        self.navigation_group = QButtonGroup(self)
        self.search_nav_button = QPushButton("发现")
        self.subscriptions_nav_button = QPushButton("订阅")
        self.subscriptions_nav_badge = SubscriptionUpdateBadge(self.subscriptions_nav_button)
        badge_layout = QHBoxLayout(self.subscriptions_nav_button)
        badge_layout.setContentsMargins(0, 0, 10, 0)
        badge_layout.addStretch()
        badge_layout.addWidget(self.subscriptions_nav_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.library_nav_button = QPushButton("曲库", sidebar)
        self.library_nav_button.hide()
        self.settings_nav_button = QPushButton("设置")
        self.sidebar_history_button = QPushButton("浏览记录")
        for button, page in (
            (self.search_nav_button, self.search_tab),
            (self.subscriptions_nav_button, self.subscriptions_tab),
            (self.library_nav_button, self.library_tab),
            (self.sidebar_history_button, self.history_tab),
            (self.settings_nav_button, self.settings_tab),
        ):
            button.setCheckable(True)
            self.navigation_group.addButton(button, self.page_stack.indexOf(page))
            button.toggled.connect(self._refresh_navigation_icons)
            button.setObjectName("navigationTab")
            button.setAccessibleName(button.text())
            if button is not self.library_nav_button:
                layout.addWidget(button)
        self.navigation_group.idClicked.connect(self._open_sidebar_page)
        self.page_stack.currentChanged.connect(self._sync_sidebar_selection)

        self.sidebar_separator = QFrame()
        self.sidebar_separator.setObjectName("sidebarSeparator")
        self.sidebar_separator.setFixedHeight(1)
        self.sidebar_section_spacing = QSpacerItem(0, 6)
        layout.addItem(self.sidebar_section_spacing)
        layout.addWidget(self.sidebar_separator)
        self.sidebar_list_spacing = QSpacerItem(0, 6)
        layout.addItem(self.sidebar_list_spacing)
        layout.addWidget(self.library_playlist_sidebar, 1)
        layout.addStretch()
        return sidebar

    def _open_sidebar_page(self, index: int):
        page = self.page_stack.widget(index)
        if page is self.search_tab:
            if self.search_input.text():
                self.search_input.clear()
            else:
                self._show_discovery_home()
        if page is self.history_tab:
            self.show_playback_history()
        elif page is self.subscriptions_tab:
            self.page_stack.setCurrentWidget(page)
            self._refresh_subscriptions()
            self._schedule_subscription_check()
        elif page is self.library_tab:
            self._open_library_view()
        else:
            self.page_stack.setCurrentIndex(index)

    def _sync_sidebar_selection(self, index: int):
        button = self.navigation_group.button(index)
        if button is not None:
            button.setChecked(True)
        self._sync_library_sidebar_highlight()

    def _set_theme(self, theme: str):
        self.theme = theme
        self.settings.setValue("appearance/theme", theme)
        self._apply_theme()

    def _set_skin(self, skin: str):
        if skin not in ("default", "excel"):
            raise ValueError(f"Unknown skin: {skin}")
        self.skin = skin
        self.settings.setValue("appearance/skin", skin)
        for option, button in self.skin_buttons.items():
            button.setChecked(option == skin)
        self._apply_theme()

    def _update_excel_sheet_content_minimum_height(self, *_):
        if self.skin == "excel":
            minimum_height = max(
                self.page_stack.minimumHeight(),
                self.page_stack.minimumSizeHint().height(),
            )
        else:
            minimum_height = 0
        self.excel_sheet_content.setMinimumHeight(minimum_height)

    def _theme_colors(self):
        dark = self.theme == "dark"
        if self.skin == "excel":
            hover_color = QColor("#333333" if dark else "#e2f0d9")
            return {
                "window": "#202020" if dark else "#f3f3f3",
                "panel": "#292929" if dark else "#ffffff",
                "foreground": "#f0f0f0" if dark else "#242424",
                "muted": "#b0b0b0" if dark else "#666666",
                "border": "#505050" if dark else "#c6c6c6",
                "accent": "#21a366" if dark else "#217346",
                "hover": hover_color.name(),
                "hover_color": hover_color,
                "cover": "#333333" if dark else "#e7e6e6",
                "badge": "#333333" if dark else "#e2f0d9",
                "progress_track": "#505050" if dark else "#d9e2d3",
                "progress_unplayed": "#3c3c3c" if dark else "#e7e6e6",
                "scroll_track": "#303632" if dark else "#e8ede9",
                "scroll_handle": "#879c8e" if dark else "#637f6e",
                "scroll_hover": "#6eb58d" if dark else "#347a51",
                "scroll_pressed": "#91cea9" if dark else "#215c3a",
            }
        hover_color = QColor(255, 255, 255, 18) if dark else QColor(30, 45, 70, 18)
        return {
            "window": "#171a21" if dark else "#f5f6f8",
            "panel": "#222733" if dark else "#ffffff",
            "foreground": "#e7eaf0" if dark else "#20242b",
            "muted": "#a0a8b7" if dark else "#69717d",
            "border": "#3b4352" if dark else "#d8dce4",
            "accent": "#586fe8" if dark else "#3978d4",
            "hover": "rgba({}, {}, {}, {})".format(*hover_color.getRgb()),
            "hover_color": hover_color,
            "cover": "#303745" if dark else "#e9edf3",
            "badge": "#39445a" if dark else "#e8edf7",
            "progress_track": "#303846" if dark else "#c5ccd6",
            "progress_unplayed": "#374151" if dark else "#d5dbe4",
            "scroll_track": "#252d3a" if dark else "#e8edf3",
            "scroll_handle": "#586fe8" if dark else "#3978d4",
            "scroll_hover": "#7488f0" if dark else "#2f68bc",
            "scroll_pressed": "#91a0f5" if dark else "#25569f",
        }

    def _refresh_sidebar_logo(self):
        logo = self.sidebar_logo
        logo.setPixmap(_make_brand_logo(logo.width(), logo.devicePixelRatioF(), self.theme == "dark"))

    def _refresh_navigation_icons(self, *_):
        colors = self._theme_colors()
        muted = QColor(colors["muted"])
        accent = QColor(colors["accent"])
        for button, name in (
            (self.search_nav_button, "search"),
            (self.subscriptions_nav_button, "bookmark"),
            (self.library_nav_button, "library"),
            (self.settings_nav_button, "settings"),
            (self.sidebar_history_button, "history"),
        ):
            color = accent if button.isChecked() else muted
            button.setIcon(QIcon() if self.skin == "excel" else _make_control_icon(name, color))

    def _refresh_play_pause_icon(self):
        is_playing = self.play_pause_action == "pause"
        colors = self._theme_colors()
        color = QColor(colors["foreground"] if self.skin == "excel" else "#ffffff")
        action_label = (
            "暂停"
            if is_playing
            else "继续"
            if self.active_play_id is not None
            else "播放"
        )
        self.play_pause_button.setIcon(
            _make_control_icon(self.play_pause_action, color)
        )
        self.play_pause_button.setToolTip(action_label)
        self.play_pause_button.setAccessibleName(action_label)

    def _refresh_track_control_icons(self):
        color = QColor(self._theme_colors()["foreground"])
        self.previous_button.setIcon(_make_control_icon("previous", color))
        self.next_button.setIcon(_make_control_icon("next", color))

    def _set_play_pause_action(self, action: str):
        if action not in ("play", "pause"):
            raise ValueError(f"Unknown playback control action: {action}")
        self.play_pause_action = action
        self._refresh_play_pause_icon()

    def _refresh_volume_icon(self):
        volume = self.volume_slider.value()
        icon_name = (
            "volume_mute"
            if volume == 0
            else "volume_low"
            if volume <= 33
            else "volume_medium"
            if volume <= 66
            else "volume_high"
        )
        color = QColor(self._theme_colors()["muted"])
        self.volume_button.setIcon(_make_control_icon(icon_name, color))
        if volume == 0:
            description = "已静音，点击恢复音量"
        else:
            description = f"音量 {volume}%，点击静音"
        self.volume_button.setToolTip(description)
        self.volume_button.setAccessibleName(description)

    def _refresh_playback_order_icons(self):
        colors = self._theme_colors()
        muted = QColor(colors["muted"])
        accent = QColor(colors["accent"])
        shuffling = self.playback_order == "随机播放"
        self.repeat_button.setIcon(_make_control_icon(_LOOP_ICONS[self.loop_order], muted if shuffling else accent))
        self.repeat_button.setChecked(not shuffling)
        self.repeat_button.setAccessibleName(self.loop_order)
        self.repeat_button.setToolTip(f"{self.loop_order} · 点击切换循环模式")
        self.shuffle_button.setIcon(_make_control_icon("shuffle", accent if shuffling else muted))
        self.shuffle_button.setChecked(shuffling)
        self.playback_queue_button.setIcon(_make_control_icon("playback_queue", muted))

    def _toggle_loop_order(self):
        if self.playback_order == "随机播放":
            self._set_playback_order(self.loop_order)
        else:
            self._set_playback_order("单曲循环" if self.loop_order == "列表循环" else "列表循环")

    def _toggle_shuffle(self):
        self._set_playback_order(self.loop_order if self.playback_order == "随机播放" else "随机播放")

    def _set_playback_order(self, mode: str):
        if mode not in _LOOP_ICONS and mode != "随机播放":
            raise ValueError(f"Unknown playback order: {mode}")
        if mode != self.playback_order:
            self._playback_queue_tail = None
            self._shuffle_remaining.clear()
            self._shuffle_playlist_ids.clear()
        self.playback_order = mode
        if mode in _LOOP_ICONS:
            self.loop_order = mode
            self.settings.setValue("playback/loop_order", mode)
        self._refresh_playback_order_icons()
        self._refresh_playback_queue_popup()
        self.settings.setValue("playback/order", mode)
        self.settings.sync()

    def _selected_playback_order(self) -> str:
        return self.playback_order

    def _effective_playback_order(self) -> str:
        if self._playback_result_tracks is not None and len(self._playback_result_tracks) == 1:
            return "单曲循环"
        return self._selected_playback_order()

    def _show_playback_rate_menu(self):
        button = self.playback_speed_button
        menu = self.playback_rate_menu
        menu.ensurePolished()
        size = menu.sizeHint()
        menu.popup(button.mapToGlobal(QPoint(button.width() - size.width(), -size.height())))

    def _set_playback_rate(self, rate: float):
        self.playback_rate = rate
        self.media_player.setPlaybackRate(rate)
        label = f"{rate:g}×"
        self.playback_speed_button.setText(label)
        self.playback_speed_button.setToolTip(f"播放倍速 {label}")
        self.playback_speed_button.setAccessibleName(self.playback_speed_button.toolTip())
        self._refresh_playback_rate_selection()
        self.settings.setValue("playback/rate", rate)
        self.settings.sync()

    def _refresh_playback_rate_selection(self):
        check = _make_control_icon("check", QColor(self._theme_colors()["accent"]))
        for rate, action in self.playback_rate_actions.items():
            selected = rate == self.playback_rate
            action.setChecked(selected)
            action.setIcon(check if selected else QIcon())

    def toggle_mute(self):
        if self.volume_slider.value() > 0:
            self._last_nonzero_volume = self.volume_slider.value()
            self.volume_slider.setValue(0)
        else:
            self.volume_slider.setValue(
                max(1, min(100, self._last_nonzero_volume))
            )


    def _make_excel_ribbon(self) -> ExcelRibbonImage:
        return ExcelRibbonImage(
            _asset_path("assets", "excel_ribbon.png"),
            _asset_path("assets", "excel_ribbon_dark.png"),
        )

    def _queue_excel_grid_sync(self, *_):
        if self.skin == "excel":
            self.excel_grid_timer.start(0)

    def _excel_window_height_base(self):
        return (self.height() - self.excel_content_scroll_area.contentsRect().height()
                - self.excel_top_padding.height())

    def _snap_excel_window_height(self, height):
        base = self._excel_window_height_base()
        step = ExcelSheetStack.cell_height
        minimum = max(0, (self.minimumHeight() - base + step - 1) // step)
        maximum = max(minimum, (self.maximumHeight() - base) // step)
        rows = (height - base + step // 2) // step
        return base + max(minimum, min(rows, maximum)) * step

    def _sync_excel_window_height(self):
        if not self.isVisible() or self.isMinimized():
            return
        self.centralWidget().layout().activate()
        self.root_layout.activate()
        if self.isMaximized() or self.isFullScreen():
            # The monitor sets the window height. Keep any remainder above the sheet.
            height = (self.height() - self._excel_window_height_base()) % ExcelSheetStack.cell_height
            if self.excel_top_padding.height() != height:
                self.excel_top_padding.setFixedHeight(height)
                self.excel_sheet_layout.activate()
            return
        if self.excel_top_padding.height():
            self.excel_top_padding.setFixedHeight(0)
            self.excel_sheet_layout.activate()
        height = self._snap_excel_window_height(self.height())
        if height != self.height():
            self.resize(self.width(), height)

    def _sync_excel_grid_columns(self):
        if self.skin != "excel":
            return
        self._sync_excel_column_geometry()
        self._sync_excel_window_height()
        visible_rows = self.excel_content_viewport.height() // ExcelSheetStack.cell_height
        self.excel_playback_row_header.set_first_row(self.excel_row_header.first_row + visible_rows)

    def _sync_excel_column_geometry(self):
        gutter = self.excel_row_header.width()
        scrollbar_width = self.results.verticalScrollBar().sizeHint().width()
        width = self.excel_sheet_content.width() - gutter - scrollbar_width
        geometry = (width, gutter, self._preferred_sidebar_width)
        if width < 14 or self._excel_column_geometry == geometry:
            return
        self._excel_column_geometry = geometry
        if self._preferred_sidebar_width:
            sidebar_width = self._bounded_sidebar_width(self._preferred_sidebar_width)
            sidebar_width = min(sidebar_width, width - 12)
            worksheet_edges = (*worksheet_column_edges(sidebar_width, 2),
                               *(sidebar_width + edge for edge in worksheet_column_edges(width - sidebar_width)[1:]))
        else:
            worksheet_edges = worksheet_column_edges(width, 14)
            sidebar_width = worksheet_edges[2]
        self.sidebar.setProperty("firstColumnWidth", worksheet_edges[1])
        mode_edges = worksheet_column_edges(sidebar_width, len(_LibraryMode))
        for mode in _LibraryMode:
            self.library_browse_modes.button(mode).setFixedWidth(mode_edges[mode + 1] - mode_edges[mode])
        if self.sidebar.width() != sidebar_width:
            self.sidebar.setFixedWidth(sidebar_width)
            self.excel_playback_info.setFixedWidth(sidebar_width)
            self.excel_sheet_content_layout.activate()
        edges = tuple(edge - sidebar_width for edge in worksheet_edges[2:])
        for grid in (self.excel_search_layout, self.discovery_grid, self.excel_history_layout,
                     self.library_excel_layout, self.subscriptions_grid):
            grid.set_column_edges(edges)
        self.creator_grid.set_column_edges(edges)
        for container in self.search_result_containers.values():
            container.layout().itemAt(0).widget()._sync_columns()
        self.settings_excel_cells.set_column_edges(edges)
        self._position_taskbar_icon_tiles()
        self.excel_headers.set_column_edges((0, *(gutter + edge for edge in worksheet_edges)))
        if self.excel_headers.cell_rect_for(self.excel_first_row_number) is None:
            headers = {label: (0, index + 1, 1, 1)
                       for index, label in enumerate(self.excel_column_labels)}
            headers[self.excel_corner] = (0, 0, 1, 1)
            headers[self.excel_first_row_number] = (1, 0, 1, 1)
            headers[self.excel_sheet_title] = (1, 1, 1, 2)
            self.excel_headers.set_cells(headers)
        for listing in (self.results, self.history_results, self.creator_results, self.favorite_results,
                        self.library_items, self.subscription_list):
            listing.setProperty("worksheetColumns", tuple(edge - 1 for edge in edges[1:]))
            listing.viewport().update()
        self.excel_transport.set_column_edges(edges)
        if self.excel_transport.cell_rect_for(self.previous_button) is None:
            self._place_excel_playback_controls()
        self.excel_transport.parentWidget().layout().activate()
        self.excel_control_borders.update()

    def _bounded_sidebar_width(self, width: int) -> int:
        return max(150, min(width, 420, self.width() // 2))

    def _resize_sidebar(self, width: int):
        width = self._bounded_sidebar_width(width)
        if width == self.sidebar.width():
            return
        self._preferred_sidebar_width = width
        self.settings.setValue("appearance/sidebar_width", width)
        if self.skin == "excel":
            self._sync_excel_column_geometry()
        else:
            self._apply_default_sidebar_width()

    def _apply_default_sidebar_width(self):
        width = self._bounded_sidebar_width(self._preferred_sidebar_width or 190)
        if width != self.sidebar.width():
            self.sidebar.setFixedWidth(width)
        if self.window_title_bar is not None:
            self.window_title_bar.brand_area.setFixedWidth(width)

    @staticmethod
    def _make_excel_row_header() -> ExcelSheetRowHeader:
        return ExcelSheetRowHeader()

    def _make_search_tab(self) -> QWidget:
        page = QStackedWidget()
        page.setObjectName("searchPage")
        default_view = QWidget()
        default_view.setObjectName("searchDefaultView")
        layout = QVBoxLayout(default_view)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)
        self.chart_back = OutlinedPushButton()
        self.chart_back.setObjectName("chartBackButton")
        self.chart_back.setAccessibleName("返回音乐榜单")
        self.chart_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chart_back.setIconSize(QSize(20, 20))
        self.chart_back.clicked.connect(self._return_to_chart)
        self.chart_back.hide()
        layout.addWidget(self.chart_back, 0, Qt.AlignmentFlag.AlignLeft)
        self.discovery_title = QLabel("发现")
        self.discovery_title.setObjectName("pageTitle")
        heading = QHBoxLayout()
        heading.addWidget(self.discovery_title, 0, Qt.AlignmentFlag.AlignBottom)
        heading.addStretch(1)
        layout.addLayout(heading)

        self.search_controls = QWidget()
        self.search_controls_layout = QHBoxLayout(self.search_controls)
        self.search_controls_layout.setContentsMargins(0, 0, 0, 0)
        self.search_controls_layout.setSpacing(10)
        self.search_input = SearchInput()
        self.search_input.setObjectName("searchInput")
        self.search_input.setPlaceholderText("搜索关键词、BV 号或 B 站视频链接")
        self.search_input.returnPressed.connect(self.search)
        self.search_history_model = QStringListModel(self)
        self.search_history_popup = RecentSearchPopup(self.search_input, self)
        self.search_history_popup.setModel(self.search_history_model)
        self.search_history_popup.keywordSelected.connect(self._search_recent_keyword)
        self.search_history_popup.keywordDeleteRequested.connect(self._delete_recent_keyword)
        self.search_history_popup.clearHistoryRequested.connect(self._clear_recent_searches)
        self._suggestion_model = QStringListModel(self)
        self._suggestion_popup = RecentSearchPopup(self.search_input, self, allow_delete=False)
        self._suggestion_popup.setAccessibleName("B 站搜索建议")
        self._suggestion_popup.setModel(self._suggestion_model)
        self._suggestion_popup.keywordSelected.connect(self._search_recent_keyword)
        self._suggestion_timer = QTimer(self)
        self._suggestion_timer.setSingleShot(True)
        self._suggestion_timer.setInterval(300)
        self._suggestion_timer.timeout.connect(self._request_search_suggestions)
        self._suggestion_generation = 0
        self._suggestion_running = False
        self._suggestion_waiting = False
        self._suggestion_composing = False
        self._suggestion_cache = OrderedDict()
        self.search_history_popup.dismissedByKeyboard.connect(self._dismiss_search_suggestions)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.compositionChanged.connect(self._search_composition_changed)
        self.search_input.installEventFilter(self)
        self.search_history_model.setStringList(self.store.list_search_history())
        self.search_button = OutlinedPushButton()
        self.search_button.setToolTip('\u67e5\u627e')
        self.search_button.setAccessibleName('\u67e5\u627e')
        self.search_button.setObjectName("searchButton")
        self.search_button.clicked.connect(self.search)
        self._history_recorded_play_id = None
        self._record_current_play_in_history = False
        self.search_controls_layout.addWidget(self.search_input, 1)
        self.search_controls_layout.addWidget(self.search_button)
        layout.addWidget(self.search_controls)

        self._initial_search_hint = "输入关键词开始查找。建议登录 B 站账号。"
        self.search_status = QLabel(self._initial_search_hint)
        self.search_status.setObjectName("excelSearchStatusCell")
        self.search_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.search_status.linkActivated.connect(self._activate_search_status_link)
        layout.addWidget(self.search_status)
        self.discovery_cards = (
            DiscoveryCard("Bilibili", "#0988c2", action="全站音乐榜"),
            DiscoveryCard("QQ音乐", "#079764", action="排行榜"),
            DiscoveryCard("网易云音乐", "#df3845", action="排行榜"),
        )
        self.discovery_row = QWidget()
        self.discovery_grid = ExcelPageGrid(self.discovery_row, None)
        self.discovery_heading = QLabel("榜单")
        self.recommendation_heading = QLabel("推荐")
        for row, label in ((0, self.discovery_heading), (2, self.recommendation_heading)):
            label.setFixedHeight(ExcelSheetStack.cell_height)
            self.discovery_grid.addWidget(label, row, 0, 1, 12)
        for column in range(12):
            self.discovery_grid.setColumnStretch(column, 1)
        for index, card in enumerate(self.discovery_cards):
            self.discovery_grid.addWidget(card, 1, 4 * index, 1, 4)
        self.recommendation_cards = tuple(RecommendationCard() for _ in range(7))
        for index, card in enumerate(self.recommendation_cards):
            self.discovery_grid.addWidget(card, 3 + index // 3, 4 * (index % 3), 1, 4)
            card.clicked.connect(lambda checked=False, button=card: self._open_recommendation(button.target))
            card.playRequested.connect(lambda button=card: self._play_recommendation(button.target))
        self.recommendation_tail = [QLabel() for _ in range(8)]
        for cell in self.recommendation_tail:
            cell.setObjectName("excelSearchBlankCell")
            cell.hide()
        self._refresh_recommendations()
        self.discovery_cards[0].clicked.connect(self._open_music_chart)
        for card in self.discovery_cards[1:]:
            card.clicked.connect(lambda checked=False, platform=card.text(): self._open_platform_charts(platform))
        layout.addWidget(self.discovery_row)

        self.results = self._make_result_list()
        self.results.verticalScrollBar().valueChanged.connect(
            self._maybe_load_next_search_page
        )
        self.results.scrolled_beyond_bottom.connect(self._load_next_search_page)
        layout.addWidget(self.results, 1)
        self.music_charts = MusicCharts(lambda worker: self._start_worker(worker))
        self.music_charts.searchRequested.connect(self._search_from_chart)
        self.music_charts.hide()
        layout.addWidget(self.music_charts, 1)

        self.search_default_layout = layout
        page.addWidget(default_view)

        self.excel_search_view = QWidget()
        self.excel_search_view.setObjectName("excelSearchView")
        self.excel_search_layout = ExcelPageGrid(self.excel_search_view, self.results)
        self.excel_chart_back_tail = []
        for column in range(1, 12):
            cell = QLabel()
            cell.setObjectName("excelSearchBlankCell")
            cell.hide()
            self.excel_search_layout.addWidget(cell, 0, column)
            self.excel_chart_back_tail.append(cell)
        self.excel_search_input_tail = []
        for _ in range(3):
            cell = QLabel()
            cell.setObjectName("excelSearchBlankCell")
            self.excel_search_input_tail.append(cell)
        title_cell = QLabel("发现")
        title_cell.setObjectName("excelSearchTitleCell")
        title_cell.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        title_cell.setContentsMargins(4, 0, 0, 0)
        title_cell.setFixedHeight(ExcelSheetStack.cell_height)
        self.excel_search_layout.addWidget(title_cell, 1, 0, 1, 2)
        for column in range(2, 12):
            blank_cell = QLabel()
            blank_cell.setObjectName("excelSearchBlankCell")
            blank_cell.setFixedHeight(ExcelSheetStack.cell_height)
            self.excel_search_layout.addWidget(blank_cell, 1, column)
        for column in range(12):
            self.excel_search_layout.setColumnStretch(column, 1)
        self.excel_search_layout.setRowStretch(5, 1)
        page.addWidget(self.excel_search_view)
        self.discovery_title.installEventFilter(self)
        return page

    def _make_result_list(self):
        listing = ExcelSearchListWidget()
        listing.cover_labels = {}
        listing.cover_requests = set()
        listing.cover_epoch = 0
        listing.viewport_changed.connect(self._search_page_prefetch_timer.start)
        listing.setObjectName("searchResults")
        listing.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        listing.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        listing.itemDoubleClicked.connect(self.play_search_result)
        listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        listing.customContextMenuRequested.connect(self.show_search_result_context_menu)
        listing.verticalScrollBar().valueChanged.connect(lambda _: self._search_page_prefetch_timer.start())
        return listing

    def _make_creator_tab(self):
        page = QWidget()
        page.setObjectName("creatorPage")
        self.creator_results = self._make_result_list()
        self.creator_results.verticalScrollBar().valueChanged.connect(self._maybe_load_next_creator_page)
        self.creator_results.scrolled_beyond_bottom.connect(self._load_next_creator_page)
        self.creator_grid = ExcelPageGrid(page, self.creator_results)
        self.creator_grid.setContentsMargins(18, 12, 18, 12)
        self.creator_grid.setVerticalSpacing(8)
        for column in range(12):
            self.creator_grid.setColumnStretch(column, 1)

        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        self.creator_avatar = QLabel()
        self.creator_avatar.setObjectName("creatorAvatar")
        self.creator_avatar.setFixedSize(60, 60)
        self.creator_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self.creator_avatar)
        labels = QVBoxLayout()
        labels.setSpacing(4)
        self.creator_name = QLabel()
        self.creator_name.setObjectName("pageTitle")
        self.creator_name.setTextFormat(Qt.TextFormat.PlainText)
        self.creator_name.setWordWrap(True)
        self.creator_followers = QLabel()
        self.creator_followers.setObjectName("mutedText")
        labels.addWidget(self.creator_name)
        labels.addWidget(self.creator_followers)
        header_layout.addLayout(labels, 1)
        self.creator_subscribe_button = OutlinedPushButton("订阅")
        self.creator_subscribe_button.setObjectName("creatorSubscribeButton")
        self.creator_subscribe_button.setCheckable(True)
        self.creator_subscribe_button.clicked.connect(self._toggle_creator_subscription)
        header_layout.addWidget(self.creator_subscribe_button, 0, Qt.AlignmentFlag.AlignTop)
        self.creator_grid.addWidget(header, 0, 0, 1, 12)

        toolbar = QWidget()
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        self.creator_search_input = SearchInput()
        self.creator_search_input.setObjectName("searchInput")
        self.creator_search_input.setAccessibleName("搜索该 UP 的视频")
        self.creator_search_input.setPlaceholderText("搜索该 UP 的视频")
        self.creator_search_input.setToolTip("按回车搜索该 UP 的视频")
        self.creator_search_input.setClearButtonEnabled(True)
        self.creator_search_input.returnPressed.connect(self._submit_creator_search)
        self.creator_search_input.textChanged.connect(self._restore_creator_videos_if_search_cleared)
        toolbar_layout.addWidget(self.creator_search_input, 1)
        self.creator_status = QLabel()
        self.creator_status.setObjectName("mutedText")
        self.creator_status.setTextFormat(Qt.TextFormat.RichText)
        self.creator_status.setWordWrap(True)
        self.creator_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.creator_status.linkActivated.connect(self._retry_creator_page)
        self.creator_order = OutlinedPushButton("最新发布 ▾")
        self.creator_order.installEventFilter(self)
        self.creator_order.setAccessibleName("投稿排序")
        self.creator_order.clicked.connect(self._show_creator_sort_menu)
        toolbar_layout.addWidget(self.creator_order)
        self.creator_public_search = OutlinedPushButton("搜索该 UP 的公开视频")
        self.creator_public_search.clicked.connect(self._open_creator_public_search)
        toolbar_layout.addWidget(self.creator_public_search)
        self.creator_grid.addWidget(toolbar, 1, 0, 1, 12)
        self.creator_grid.addWidget(self.creator_status, 2, 0, 1, 12)
        self.creator_grid.addWidget(self.creator_results, 3, 0, 1, 12)
        self.creator_grid.setRowStretch(3, 1)
        return page

    def _make_subscriptions_tab(self):
        page = QWidget()
        self.subscription_list = SubscriptionListWidget()
        self.subscription_list.setObjectName("creatorSubscriptions")
        self.subscription_list.itemClicked.connect(self._open_subscribed_creator)
        self.subscription_list.itemActivated.connect(self._open_subscribed_creator)
        self.subscription_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.subscription_list.customContextMenuRequested.connect(self._show_subscription_context_menu)
        self.subscriptions_grid = ExcelPageGrid(page, self.subscription_list)
        self.subscriptions_title = QLabel("订阅")
        self.subscriptions_empty = QLabel("暂无订阅。在 UP 主页点击「订阅」后，可在这里查看。")
        self.subscriptions_empty.setWordWrap(True)
        self.subscriptions_blank_cells = []
        for column in range(2, 12):
            blank = QLabel()
            blank.setObjectName("excelSearchBlankCell")
            self.subscriptions_grid.addWidget(blank, 0, column)
            self.subscriptions_blank_cells.append(blank)
        self.subscriptions_grid.addWidget(self.subscriptions_empty, 1, 0, 1, 12)
        self.subscriptions_grid.addWidget(self.subscription_list, 2, 0, 1, 12)
        for column in range(12):
            self.subscriptions_grid.setColumnStretch(column, 1)
        self.subscriptions_grid.setRowStretch(2, 1)
        return page

    def _set_subscription_layout(self, excel: bool):
        grid = self.subscriptions_grid
        grid.setContentsMargins(*((0, 0, 0, 0) if excel else (18, 14, 18, 14)))
        grid.setSpacing(0 if excel else 6)
        if not excel:
            grid.set_column_edges(None)
        title = self.subscriptions_title
        grid.removeWidget(title)
        grid.addWidget(title, 0, 0, 1, 2 if excel else 12)
        title.setObjectName("excelSearchTitleCell" if excel else "pageTitle")
        title.setContentsMargins(4 if excel else 0, 0, 0, 0)
        title.setMinimumHeight(ExcelSheetStack.cell_height if excel else 0)
        title.setMaximumHeight(ExcelSheetStack.cell_height if excel else 16777215)
        for blank in self.subscriptions_blank_cells:
            blank.setVisible(excel)
        self.subscriptions_empty.setObjectName("excelSearchStatusCell" if excel else "mutedText")
        self.subscriptions_empty.setMaximumHeight(ExcelSheetStack.cell_height if excel else 16777215)

    def _refresh_subscriptions(self):
        creators = self.store.list_creator_subscriptions()
        self._subscription_counts = self.store.subscription_update_counts()
        self._subscription_rows.clear()
        self.subscription_list.clear()
        for creator in creators:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 2 * ExcelSheetStack.cell_height if self.skin == "excel" else 64))
            self.subscription_list.addItem(item)
            self._subscription_rows[creator.uploader_id] = item
            self._render_subscription(item, creator)
            if (self.page_stack.currentWidget() is self.subscriptions_tab
                    and (creator.followers is None or not creator.avatar_url)):
                self._load_subscription_profile(creator.uploader_id)
        self.subscriptions_empty.setVisible(not creators)
        self._render_subscription_badges()

    def _render_subscription(self, item, creator: CreatorSubscription):
        item.setData(Qt.ItemDataRole.UserRole, creator)
        row = self.subscription_list.itemWidget(item)
        if row is None:
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(8, 4, 8, 4)
            avatar = QLabel()
            avatar.setObjectName("subscriptionAvatar")
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar.setFixedSize(40, 40)
            layout.addWidget(avatar)
            labels = QVBoxLayout()
            labels.setSpacing(2)
            name = QLabel()
            name.setObjectName("subscriptionName")
            name.setTextFormat(Qt.TextFormat.PlainText)
            followers = QLabel()
            followers.setObjectName("mutedText")
            labels.addWidget(name)
            labels.addWidget(followers)
            layout.addLayout(labels, 1)
            layout.addWidget(SubscriptionUpdateBadge(row), 0, Qt.AlignmentFlag.AlignVCenter)
            self.subscription_list.setItemWidget(item, row)
        avatar = row.findChild(QLabel, "subscriptionAvatar")
        name = row.findChild(QLabel, "subscriptionName")
        followers = row.findChild(QLabel, "mutedText")
        name.setText(creator.name)
        followers.setText(f"{creator.followers:,} 粉丝" if creator.followers is not None else "粉丝数暂不可用")
        self._render_subscription_row_badge(item)
        pixmap = self._subscription_avatars.get(creator.avatar_url)
        if pixmap is None:
            avatar.setText(creator.name[:1] or "UP")
            if creator.avatar_url and self.page_stack.currentWidget() is self.subscriptions_tab:
                self._load_subscription_avatar(creator.avatar_url)
        else:
            self._subscription_avatars.move_to_end(creator.avatar_url)
            avatar.setPixmap(pixmap)

    def _render_subscription_row_badge(self, item):
        creator = item.data(Qt.ItemDataRole.UserRole)
        row = self.subscription_list.itemWidget(item)
        badge = row.findChild(SubscriptionUpdateBadge)
        count = self._subscription_counts.get(creator.uploader_id, 0)
        badge.set_count(count, self.theme == "dark")
        followers = row.findChild(QLabel, "mutedText").text()
        updates = f"，{count} 个新视频" if count else ""
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{creator.name}，{followers}{updates}")

    def _render_subscription_badges(self):
        total = sum(self._subscription_counts.values())
        self.subscriptions_nav_badge.set_count(total, self.theme == "dark")
        self.subscriptions_nav_button.setAccessibleName(f"订阅，{total} 个新视频" if total else "订阅")
        for item in self._subscription_rows.values():
            self._render_subscription_row_badge(item)

    def _schedule_subscription_check(self):
        if not self._subscription_check_timer.isActive():
            self._subscription_check_timer.start(750)

    def _check_subscription_updates(self):
        targets = self.store.subscription_update_targets()
        if not targets:
            return
        self._subscription_check_timer.start(_SUBSCRIPTION_CHECK_INTERVAL_MS)
        if not self.isVisible() or self.isMinimized() or self._subscription_check_cancelled is not None:
            return
        cancelled = Event()
        self._subscription_check_cancelled = cancelled
        worker = Worker(check_creator_updates, targets, dict(self.bilibili_cookies), cancelled,
                        self._subscription_update_found.emit)
        worker.signals.finished.connect(self._subscription_check_finished, Qt.ConnectionType.QueuedConnection)
        self._start_worker(worker)

    def _subscription_check_finished(self, _worker):
        self._subscription_check_cancelled = None

    def _subscription_update_count_loaded(self, update):
        cancelled = self._subscription_check_cancelled
        if cancelled is not None and not cancelled.is_set() and self.store.set_subscription_update_count(*update):
            self._subscription_counts = self.store.subscription_update_counts()
            self._render_subscription_badges()

    def _load_subscription_profile(self, uploader_id: int):
        if uploader_id in self._pending_subscription_profiles:
            return
        self._pending_subscription_profiles.add(uploader_id)
        worker = Worker(fetch_creator_profile, uploader_id)
        worker.signals.succeeded.connect(lambda profile: self._subscription_profile_loaded(uploader_id, profile))
        worker.signals.finished.connect(lambda _: self._pending_subscription_profiles.discard(uploader_id))
        self._start_worker(worker)

    def _subscription_profile_loaded(self, uploader_id, profile):
        item = self._subscription_rows.get(uploader_id)
        if item is None or not self.isVisible():
            return
        old = item.data(Qt.ItemDataRole.UserRole)
        name, avatar, followers = profile
        creator = CreatorSubscription(
            uploader_id, name or old.name, avatar or old.avatar_url,
            followers if followers is not None else old.followers,
        )
        self.store.update_creator_subscription(creator)
        self._render_subscription(item, creator)

    def _load_subscription_avatar(self, url: str):
        if url in self._pending_subscription_avatars:
            return
        self._pending_subscription_avatars.add(url)
        worker = Worker(fetch_account_avatar, url)
        worker.signals.succeeded.connect(lambda data: self._subscription_avatar_loaded(url, data))
        worker.signals.finished.connect(lambda _: self._pending_subscription_avatars.discard(url))
        self._start_worker(worker)

    def _subscription_avatar_loaded(self, url: str, data: bytes):
        avatar = self._avatar_pixmap(data, QSize(40, 40))
        if avatar.isNull() or not self.isVisible():
            return
        self._subscription_avatars[url] = avatar
        self._subscription_avatars.move_to_end(url)
        if len(self._subscription_avatars) > 128:
            self._subscription_avatars.popitem(last=False)
        for item in self._subscription_rows.values():
            if item.data(Qt.ItemDataRole.UserRole).avatar_url == url:
                row = self.subscription_list.itemWidget(item)
                row.findChild(QLabel, "subscriptionAvatar").setPixmap(avatar)

    def _open_subscribed_creator(self, item):
        self._open_creator_profile(item.data(Qt.ItemDataRole.UserRole))

    def _show_subscription_context_menu(self, position):
        item = self.subscription_list.itemAt(position)
        if item is None:
            return
        creator = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        unsubscribe = menu.addAction("取消订阅")
        chosen = self.subscription_list.exec_item_menu(menu, item, position)
        if chosen is unsubscribe:
            self._set_creator_subscription(creator, False)

    def _make_history_tab(self):
        page = QStackedWidget()
        normal = QWidget()
        self.history_default_layout = QVBoxLayout(normal)
        self.history_default_layout.setContentsMargins(18, 14, 18, 14)
        self.history_default_layout.setSpacing(8)
        title = QLabel("浏览记录")
        title.setObjectName("pageTitle")
        self.history_default_layout.addWidget(title)
        self.history_search_input = SearchInput()
        self.history_search_input.setObjectName("searchInput")
        self.history_search_input.setAccessibleName("搜索浏览记录")
        self.history_search_input.setPlaceholderText("搜索浏览记录")
        self.history_search_input.textChanged.connect(self._filter_playback_history)
        self.history_default_layout.addWidget(self.history_search_input)
        self.history_status = QLabel("暂无浏览记录。播放发现中的结果后会自动记录。")
        self.history_status.setObjectName("excelSearchStatusCell")
        self.history_default_layout.addWidget(self.history_status)
        self.history_results = self._make_result_list()
        self.history_default_layout.addWidget(self.history_results, 1)
        page.addWidget(normal)

        self.excel_history_view = QWidget()
        self.excel_history_view.setObjectName("excelSearchView")
        grid = ExcelPageGrid(self.excel_history_view, self.history_results)
        self.excel_history_layout = grid
        title_cell = QLabel("浏览记录")
        title_cell.setObjectName("excelSearchTitleCell")
        title_cell.setContentsMargins(4, 0, 0, 0)
        title_cell.setFixedHeight(ExcelSheetStack.cell_height)
        grid.addWidget(title_cell, 0, 0, 1, 2)
        for column in range(12):
            grid.setColumnStretch(column, 1)
            if column >= 2:
                blank = QLabel()
                blank.setObjectName("excelSearchBlankCell")
                grid.addWidget(blank, 0, column)
        grid.setRowStretch(3, 1)
        page.addWidget(self.excel_history_view)
        return page

    def _set_excel_history_page(self, excel: bool):
        if self.history_tab.currentIndex() == int(excel):
            return
        for widget in (self.history_search_input, self.history_status, self.history_results):
            self.history_default_layout.removeWidget(widget)
            self.excel_history_layout.removeWidget(widget)
        if excel:
            self.excel_history_layout.addWidget(self.history_search_input, 1, 0, 1, 12)
            self.excel_history_layout.addWidget(self.history_status, 2, 0, 1, 12)
            self.excel_history_layout.addWidget(self.history_results, 3, 0, 1, 12)
        else:
            self.history_default_layout.addWidget(self.history_search_input)
            self.history_default_layout.addWidget(self.history_status)
            self.history_default_layout.addWidget(self.history_results, 1)
        self.history_tab.setCurrentIndex(int(excel))

    def _set_excel_search_page(self, excel: bool):
        if self.search_tab.currentIndex() == int(excel):
            return
        if excel:
            self.excel_search_layout.addWidget(self.chart_back, 0, 0)
            self.excel_search_layout.addWidget(self.search_input, 2, 0, 1, 8)
            self.excel_search_layout.addWidget(self.search_button, 2, 8)
            for column, cell in enumerate(self.excel_search_input_tail, 9):
                self.excel_search_layout.addWidget(cell, 2, column)
            self.excel_search_layout.addWidget(self.search_status, 3, 0, 1, 12)
            self.excel_search_layout.addWidget(self.discovery_row, 4, 0, 1, 12)
            self.excel_search_layout.addWidget(self.results, 5, 0, 1, 12)
            self.excel_search_layout.addWidget(self.music_charts, 5, 0, 1, 12)
        else:
            self.search_default_layout.insertWidget(0, self.chart_back, 0, Qt.AlignmentFlag.AlignLeft)
            self.search_controls_layout.addWidget(self.search_input, 1)
            self.search_controls_layout.addWidget(self.search_button)
            self.search_default_layout.addWidget(self.search_status)
            self.search_default_layout.addWidget(self.discovery_row)
            self.search_default_layout.addWidget(self.results, 1)
            self.search_default_layout.addWidget(self.music_charts, 1)
        self._layout_discovery_cards(excel)
        self.search_tab.setCurrentIndex(int(excel))
        self._sync_discovery_controls()

    def _layout_discovery_cards(self, excel: bool):
        for label in (self.discovery_heading, self.recommendation_heading):
            label.setObjectName("excelSearchTitleCell" if excel else "discoveryHeading")
            label.setContentsMargins(4 if excel else 0, 0, 0, 0)
        spacing = 0 if excel else 12
        self.discovery_grid.setSpacing(spacing)
        card_height = 2 * ExcelSheetStack.cell_height if excel else 88
        self.discovery_grid.setRowMinimumHeight(1, card_height)
        rows = (self.recommendation_count + 2) // 3
        empty_columns = 4 * (3 * rows - self.recommendation_count) if excel else 0
        for index, cell in enumerate(self.recommendation_tail):
            if index < empty_columns:
                self.discovery_grid.addWidget(cell, 2 + rows, 11 - index)
            cell.setVisible(index < empty_columns)
        height = 2 * self.discovery_heading.height() + card_height
        recommendation_height = 2 * ExcelSheetStack.cell_height if excel else 60
        height += rows * recommendation_height
        self.discovery_row.setFixedHeight(height + spacing * (2 + rows))
        if not excel:
            self.discovery_grid.set_column_edges(None)

    def _refresh_recommendations(self):
        try:
            entries = self.store.discovery_recommendations()
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not read discovery recommendations")
            entries = [(None, "全部歌曲", 0)]
        self.recommendation_count = len(entries)
        for index, card in enumerate(self.recommendation_cards):
            card.setVisible(index < len(entries))
            if index < len(entries):
                card.target, title, count = entries[index]
                if isinstance(card.target, Track):
                    card.symbol = "bookmark"
                    card.subtitle = "收藏" + (f" · {card.target.author}" if card.target.author else "")
                else:
                    card.symbol = "music_note" if card.target is None else "playlist"
                    card.subtitle = f"{'曲库' if card.target is None else '歌单'} · {count} 首"
                card.setText(title)
                card.setAccessibleName(f"{title}，{card.subtitle}")
                card.update()
        self._layout_discovery_cards(self.skin == "excel")

    def _play_recommendation(self, target):
        if isinstance(target, Track):
            part = self._favorite_resume_part(target, self._cached_video_pages(target.bvid))
            if part:
                self._play_result_track(part, None, favorite=target)
                return
            track, scope = target, _FavoritesScope(None)
        else:
            tracks = self._list_library_tracks(target)
            if not tracks:
                if target is None:
                    self._open_recommendation(None)
                else:
                    self._refresh_recommendations()
                return
            track, scope = tracks[0], target
        self._request_play_track(track, require_library=True, from_library_view=True, source_scope=scope)

    def _open_recommendation(self, target):
        favorite = isinstance(target, Track)
        self._set_library_browse_mode(_LibraryMode.FAVORITES if favorite else _LibraryMode.PLAYLISTS)
        self.library_filter.clear()
        self._set_library_collection_id(None if favorite else target)
        self._refresh_library_playlists()
        self.refresh_library(contents_changed=False)
        self._open_library_view()
        if favorite:
            listing = self.favorite_results
            for index in range(listing.count()):
                item = listing.item(index)
                if item.data(Qt.ItemDataRole.UserRole).playlist_id == target.playlist_id:
                    listing.setCurrentItem(item)
                    listing.scrollToItem(item)
                    self.play_library_track(item)
                    break

    def show_search_result_context_menu(self, position):
        listing = self.sender() or self.results
        if listing is self.favorite_results:
            self._show_favorite_context_menu(position)
            return
        item = listing.itemAt(position)
        track = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(track, Track):
            return
        menu = QMenu(self)
        play = menu.addAction("播放")
        add = menu.addAction("加入曲库")
        favorite_actions = self._add_favorite_menu(menu)
        pages = menu.addAction("展开 / 收起分 P")
        container = listing.itemWidget(item)
        row = container.findChild(SearchResultRow) if container is not None else None
        action = listing.exec_item_menu(menu, item, position, row_widget=row)
        if action == play:
            self.play_search_result(item)
        elif action == add:
            self.add_to_library(track)
        elif action in favorite_actions:
            pages = self.search_result_pages.get(id(item))
            if pages:
                track = replace(track, page_count=len(pages))
            self._add_favorite(track, favorite_actions[action])
        elif action == pages:
            self.toggle_search_result_pages(item)

    def _set_excel_library_page(self, excel: bool):
        target_view = (
            self.library_excel_view if excel else self.library_default_view
        )
        if self.library_tab.currentWidget() is target_view:
            return

        listing = self.library_excel_layout.scroll_area
        self.library_content_controls.removeWidget(self.library_filter)
        self.library_default_view.layout().removeWidget(listing)
        self.library_default_view.layout().removeWidget(self.library_batch_bar)
        self.library_excel_layout.removeWidget(self.library_filter)
        self.library_excel_layout.removeWidget(listing)
        self.library_excel_layout.removeWidget(self.library_batch_bar)

        if excel:
            self.library_excel_layout.addWidget(self.library_filter, 1, 0, 1, 12)
            self.library_excel_layout.addWidget(listing, 2, 0, 1, 12)
            self.library_excel_layout.addWidget(self.library_batch_bar, 3, 0, 1, 12)
        else:
            self.library_content_controls.addWidget(self.library_filter, 1)
            self.library_default_view.layout().insertWidget(2, listing, 1)
            self.library_default_view.layout().addWidget(self.library_batch_bar)
        self.library_tab.setCurrentWidget(target_view)
        self.library_filter.show()
        listing.show()
        self.library_batch_bar.setVisible(self.library_items.multi_select)

    def _update_library_listing(self):
        current = self.library_excel_layout.scroll_area
        listing = self.favorite_results if self._viewing_favorites else self.library_items
        if current is listing:
            return
        self.library_default_view.layout().removeWidget(current)
        self.library_excel_layout.removeWidget(current)
        current.hide()
        self.library_excel_layout.scroll_area = listing
        self.library_columns.setVisible(not self._viewing_favorites)
        if self.skin == "excel":
            self.library_excel_layout.addWidget(listing, 2, 0, 1, 12)
        else:
            self.library_default_view.layout().insertWidget(2, listing, 1)
        listing.show()

    def _make_library_tab(self) -> QWidget:
        page = QStackedWidget()
        page.setObjectName("libraryPage")
        self.library_default_view = QWidget()
        self.library_default_view.setObjectName("libraryDefaultView")
        layout = QVBoxLayout(self.library_default_view)
        layout.setContentsMargins(24, 20, 24, 12)
        layout.setSpacing(6)

        playlist_sidebar = QWidget()
        playlist_layout = QVBoxLayout(playlist_sidebar)
        playlist_layout.setContentsMargins(0, 0, 0, 0)
        playlist_layout.setSpacing(4)
        mode_switch = QFrame()
        mode_switch.setObjectName("libraryBrowseModes")
        mode_layout = QHBoxLayout(mode_switch)
        mode_layout.setContentsMargins(1, 1, 1, 1)
        mode_layout.setSpacing(0)
        self.library_browse_modes = QButtonGroup(mode_switch)
        self.library_mode_layout = mode_layout
        for mode, text in zip(_LibraryMode, ("歌单", "歌手", "收藏")):
            button = QPushButton(text)
            button.setObjectName("libraryBrowseMode")
            button.setCheckable(True)
            button.setFixedHeight(28)
            self.library_browse_modes.addButton(button, mode)
            mode_layout.addWidget(button, 1)
        self.library_browse_modes.button(self._library_mode).setChecked(True)
        self.library_browse_modes.idClicked.connect(self._open_library_browse_mode)
        playlist_layout.addWidget(mode_switch)
        self.artist_search_row = QWidget(playlist_sidebar)
        self.artist_search_input = SearchInput(self.artist_search_row)
        self.artist_search_input.setObjectName("artistSearchInput")
        self.artist_search_input.setPlaceholderText("搜索")
        self.artist_search_input.setAccessibleName("搜索歌手名称")
        self.artist_search_input.textChanged.connect(self._on_artist_search_changed)
        self._library_artist_entries: list[tuple[str, str]] = []
        playlist_layout.addWidget(self.artist_search_row)
        self.artist_search_row.hide()

        self.add_playlist_button = OutlinedPushButton("新建歌单")
        self.add_playlist_button.setObjectName("playlistAddButton")
        self.add_playlist_button.setIconSize(QSize(21, 18))
        self.add_playlist_button.setToolTip("新建歌单")
        self.add_playlist_button.setAccessibleName("新建歌单")
        self.add_playlist_button.clicked.connect(self._create_library_playlist)
        self.add_playlist_button.setFixedHeight(32)
        self.add_playlist_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.library_playlist_list = LibraryCollectionList()
        self.library_playlist_list.setObjectName("libraryPlaylistList")
        self.library_playlist_list.setMouseTracking(True)
        self.library_sidebar_viewport = self.library_playlist_list.viewport()
        self.library_sidebar_viewport.setMouseTracking(True)
        self.library_sidebar_viewport.installEventFilter(self)
        self.library_playlist_list.setIconSize(QSize(18, 18))
        self.library_playlist_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.library_playlist_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.library_playlist_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.library_playlist_list.itemSelectionChanged.connect(
            self._on_library_playlist_selected
        )
        self.library_playlist_list.model().rowsMoved.connect(self._save_library_sidebar_order)
        self.library_playlist_list.itemClicked.connect(self._open_library_view)
        self.library_playlist_list.itemActivated.connect(self._open_library_view)
        self.library_playlist_list.customContextMenuRequested.connect(
            self.show_library_playlist_context_menu
        )
        playlist_layout.addWidget(self.library_playlist_list, 1)
        playlist_layout.addWidget(self.add_playlist_button)
        playlist_layout.addStretch()
        self.library_playlist_sidebar = playlist_sidebar

        controls = QHBoxLayout()
        self.library_title = MarqueeLabel("全部歌曲")
        self.library_title.setObjectName("pageTitle")
        self.library_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        controls.addWidget(self.library_title, 1)
        self.library_filter = SearchInput()
        self.library_filter.setObjectName("libraryFilter")
        self.library_filter.setPlaceholderText("筛选当前歌单")
        self.library_filter.setMaximumWidth(280)
        self._library_filter_timer = QTimer(self)
        self._library_filter_timer.setSingleShot(True)
        self._library_filter_timer.setInterval(180)
        self._library_filter_timer.timeout.connect(lambda: self.refresh_library(contents_changed=False))
        self.library_filter.textChanged.connect(lambda _text: self._library_filter_timer.start())
        controls.addWidget(self.library_filter, 1)
        layout.addLayout(controls)
        self.library_content_controls = controls
        self.library_items = ExcelLibraryListWidget()
        self.library_items.setObjectName("libraryItems")
        # Keep the worksheet width stable when filtering reduces the item count.
        self.library_items.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.library_items.verticalScrollBar().valueChanged.connect(
            lambda _value: self._schedule_library_covers()
        )
        self.library_items.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library_items.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.library_items.setMouseTracking(True)
        self.library_viewport = self.library_items.viewport()
        self.library_viewport.setMouseTracking(True)
        self.library_viewport.installEventFilter(self)
        self.library_items.itemDoubleClicked.connect(self.play_library_track)
        self.library_items.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.library_items.customContextMenuRequested.connect(self.show_library_context_menu)
        self.favorite_results = self._make_result_list()
        self.favorite_results.setParent(page)
        self.favorite_results.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.favorite_results.hide()
        self.library_columns = LibraryColumnHeader(self.library_items)
        layout.addWidget(self.library_columns)
        layout.addWidget(self.library_items, 1)
        self.library_status = QLabel()
        self.library_status.setObjectName("mutedText")
        layout.addWidget(self.library_status)
        self.library_batch_bar = QWidget()
        batch_layout = QHBoxLayout(self.library_batch_bar)
        batch_layout.setContentsMargins(6, 3, 6, 3)
        self.library_selection_count = QLabel("已选 0 项")
        self.library_batch_actions = OutlinedPushButton("批量操作")
        self.library_batch_actions.clicked.connect(self._show_library_batch_menu)
        self.library_exit_multi_select = OutlinedPushButton("退出多选")
        self.library_exit_multi_select.clicked.connect(lambda: self._set_library_multi_select(False))
        batch_layout.addWidget(self.library_selection_count, 1)
        batch_layout.addWidget(self.library_batch_actions)
        batch_layout.addWidget(self.library_exit_multi_select)
        layout.addWidget(self.library_batch_bar)
        self.library_batch_bar.hide()
        self.library_items.itemSelectionChanged.connect(self._update_library_selection_count)

        self.library_excel_view = QWidget()
        self.library_excel_view.setObjectName("excelLibraryView")
        self.library_excel_layout = ExcelPageGrid(self.library_excel_view, self.library_items)
        title_cell = QLabel("曲库")
        title_cell.setObjectName("excelLibraryTitleCell")
        title_cell.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        title_cell.setFixedHeight(ExcelSheetStack.cell_height)
        self.library_excel_layout.addWidget(title_cell, 0, 0)
        for column in range(1, 12):
            blank_cell = QLabel()
            blank_cell.setObjectName("excelLibraryBlankCell")
            blank_cell.setFixedHeight(ExcelSheetStack.cell_height)
            self.library_excel_layout.addWidget(blank_cell, 0, column)
        for column in range(12):
            self.library_excel_layout.setColumnStretch(column, 1)
        self.library_excel_layout.setRowStretch(2, 1)
        page.addWidget(self.library_default_view)
        page.addWidget(self.library_excel_view)
        self._refresh_library_playlists()
        return page

    def _open_library_browse_mode(self, mode: int):
        self._set_library_browse_mode(_LibraryMode(mode))
        self._open_library_view()

    @property
    def library_by_artist(self) -> bool:
        return self._library_mode == _LibraryMode.ARTISTS

    @property
    def _viewing_favorites(self) -> bool:
        return self._library_mode == _LibraryMode.FAVORITES

    def _open_library_view(self):
        if (not self.library_by_artist and self.library_filter.text()
                and self._library_view_scope() in (None, _FavoritesScope(None))):
            self.library_filter.clear()
            self.refresh_library(contents_changed=False)
        self.page_stack.setCurrentWidget(self.library_tab)

    def _set_library_browse_mode(self, mode: _LibraryMode):
        if self._library_mode == mode:
            return
        self._set_library_multi_select(False)
        self._library_mode = mode
        self._update_library_listing()
        self.library_browse_modes.button(mode).setChecked(True)
        self.library_filter.setPlaceholderText({
            _LibraryMode.PLAYLISTS: "筛选当前歌单",
            _LibraryMode.ARTISTS: "筛选当前歌手的歌曲",
            _LibraryMode.FAVORITES: "筛选收藏",
        }[mode])
        self.library_filter.clear()
        self.artist_search_row.setVisible(self.library_by_artist)
        if self.library_by_artist:
            self._position_artist_search()
        create_label = "新建收藏夹" if self._viewing_favorites else "新建歌单"
        self.add_playlist_button.setText(create_label)
        self.add_playlist_button.setToolTip(create_label)
        self.add_playlist_button.setAccessibleName(create_label)
        self.add_playlist_button.setVisible(not self.library_by_artist)
        if self._playback_follows_library_view():
            self._playback_queue_tail = None
        if self.library_by_artist:
            self._refresh_library_artists()
        else:
            self._refresh_library_playlists()
        self.refresh_library(contents_changed=False)

    def _populate_library_sidebar(self, entries, selected):
        sidebar = self.library_playlist_list
        was_blocked = sidebar.blockSignals(True)
        sidebar.clear()
        selected_item = None
        for key, name in entries:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, key)
            flags = item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled
            if self.library_by_artist or key is None:
                flags &= ~Qt.ItemFlag.ItemIsDragEnabled
            item.setFlags(flags)
            sidebar.addItem(item)
            if key == selected:
                selected_item = item
        if selected_item is None and sidebar.count():
            selected_item = sidebar.item(0)
        if selected_item is not None:
            sidebar.setCurrentItem(selected_item)
        sidebar.blockSignals(was_blocked)
        self._update_library_playlist_rows()
        return selected_item.data(Qt.ItemDataRole.UserRole) if selected_item is not None else None

    def _refresh_library_playlists(self):
        if self._viewing_favorites:
            entries = [(None, "全部收藏"), *self.store.list_playlists(favorites=True)]
            selected = self.selected_favorite_folder_id
        else:
            entries = [(None, "全部歌曲"), *self.store.list_playlists()]
            selected = self.selected_library_playlist_id
        self._set_library_collection_id(self._populate_library_sidebar(entries, selected))

    def _save_library_sidebar_order(self):
        if self.library_by_artist:
            return
        sidebar = self.library_playlist_list
        ids = [sidebar.item(row).data(Qt.ItemDataRole.UserRole) for row in range(sidebar.count())]
        try:
            if ids and ids[0] is None and self.store.reorder_playlists(ids[1:], favorites=self._viewing_favorites):
                return
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not save the collection order")
        self._notify_library_change("未能保存排序，请重试。")
        QTimer.singleShot(0, self, self._refresh_library_playlists)

    def _refresh_library_artists(self):
        entries = [(artist, artist or "未知歌手") for artist in self.store.list_artists()]
        self._library_artist_entries = self._sort_library_entries(entries, lambda entry: entry[1])
        self._filter_library_artists()

    def _position_artist_search(self):
        height = self.library_browse_modes.button(_LibraryMode.ARTISTS).height()
        viewport = self.library_sidebar_viewport
        self.artist_search_row.setFixedHeight(height)
        self.artist_search_input.setGeometry(viewport.x(), 0, viewport.width(), height)

    def _on_artist_search_changed(self):
        if self.library_by_artist:
            self._filter_library_artists()
            self.refresh_library(contents_changed=False)

    def _filter_library_artists(self):
        query = self.artist_search_input.text().strip().casefold()
        entries = [(artist, name) for artist, name in self._library_artist_entries if query in name.casefold()]
        sidebar = self.library_playlist_list
        current = [sidebar.item(index).data(Qt.ItemDataRole.UserRole) for index in range(sidebar.count())]
        if current != [artist for artist, _name in entries]:
            selected = self._populate_library_sidebar(entries, self.selected_library_artist)
            if selected != self.selected_library_artist:
                self._set_library_multi_select(False)
                self.selected_library_artist = selected
                if self._playback_follows_library_view():
                    self._playback_queue_tail = None

    def _library_view_scope(self) -> int | str | _FavoritesScope | None:
        if self._viewing_favorites:
            return _FavoritesScope(self.selected_favorite_folder_id)
        return self.selected_library_artist if self.library_by_artist else self.selected_library_playlist_id

    def _set_library_collection_id(self, collection_id: int | None):
        if self._viewing_favorites:
            if collection_id == self.selected_favorite_folder_id:
                return
            self.selected_favorite_folder_id = collection_id
        else:
            if collection_id == self.selected_library_playlist_id:
                return
            self._set_library_multi_select(False)
            self.selected_library_playlist_id = collection_id
        if collection_id is None:
            self.library_filter.clear()
        if self._playback_follows_library_view():
            self._playback_queue_tail = None

    def _update_library_playlist_rows(self):
        listing = self.library_playlist_list
        height = ExcelSheetStack.cell_height if self.skin == "excel" else 32
        listing.setMaximumHeight(listing.count() * height)
        text_color = QColor(self._theme_colors()["foreground"])
        excel = self.skin == "excel"
        collection_icon = _make_control_icon(
            "artist" if self.library_by_artist else "playlist", text_color
        )
        all_songs_icon = _make_control_icon("bookmark" if self._viewing_favorites else "music_note", text_color)
        for index in range(listing.count()):
            item = listing.item(index)
            item.setSizeHint(QSize(0, height))
            icon = collection_icon if self.library_by_artist or index else all_songs_icon
            item.setIcon(QIcon() if excel else icon)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if excel else Qt.AlignmentFlag.AlignLeft
                                  | Qt.AlignmentFlag.AlignVCenter)
        # Recompute the scroll range after the sidebar has its final viewport height.
        QTimer.singleShot(0, listing, listing.doItemsLayout)

    def _on_library_playlist_selected(self):
        item = self.library_playlist_list.currentItem()
        if item is None:
            return
        selected = item.data(Qt.ItemDataRole.UserRole)
        scope = self._library_view_scope()
        if selected == (scope.folder_id if isinstance(scope, _FavoritesScope) else scope):
            return
        if self.library_by_artist:
            self._set_library_multi_select(False)
            self.selected_library_artist = selected
            if self._playback_follows_library_view():
                self._playback_queue_tail = None
        else:
            self._set_library_collection_id(selected)
        self.refresh_library(contents_changed=False)

    def show_library_playlist_context_menu(self, position):
        if self.library_by_artist:
            return
        item = self.library_playlist_list.itemAt(position)
        if item is None or item.data(Qt.ItemDataRole.UserRole) is None:
            return
        self.library_playlist_list.setCurrentItem(item)
        menu = QMenu(self)
        rename_action = menu.addAction("重命名")
        delete_action = menu.addAction("删除")
        chosen = self.library_playlist_list.exec_item_menu(menu, item, position)
        if chosen == rename_action:
            self._rename_library_playlist()
        elif chosen == delete_action:
            self._delete_library_playlist()

    def _create_library_playlist(self):
        favorites = self._viewing_favorites
        kind = "收藏夹" if favorites else "歌单"
        checkpoint_path = self.store.path.with_suffix(".import-progress.sqlite3")
        dialog = PlaylistCreateDialog(
            self, dict(self.bilibili_cookies), self._start_worker, checkpoint_path,
            playlists=self.store.list_playlists(favorites=favorites), favorites=favorites,
        )
        try:
            if not dialog.exec():
                return
            name = dialog.name_input.text().strip()
            completed_job_id = dialog.completed_job_id
            destination_selected = dialog.destination_selected
            destination_id = dialog.destination_playlist_id
            rename_imported_tracks = dialog.source.currentData() in ("text", "online")
            favorite_playlists = [] if destination_selected else dialog.favorite_playlists
            tracks = dialog.destination_tracks if destination_selected else ([] if favorite_playlists else dialog.tracks)
        finally:
            dialog.deleteLater()
        try:
            if destination_selected:
                if favorites:
                    self.store.add_favorites(tracks, destination_id)
                else:
                    self.store.add_tracks(tracks, playlist_id=destination_id, preserve_existing=True,
                                          rename_imported_tracks=rename_imported_tracks)
                playlist_id = destination_id
            elif favorite_playlists:
                playlist_ids = self.store.import_favorite_playlists(favorite_playlists, favorites=favorites)
                playlist_id = playlist_ids[0]
            elif tracks and not favorites:
                playlist_id = self.store.add_tracks(
                    tracks, new_playlist_name=name, rename_imported_tracks=rename_imported_tracks,
                )
            else:
                playlist_id = self.store.create_playlist(name, favorites=favorites, favorite_tracks=tracks)
        except sqlite3.IntegrityError:
            message = f"目标{kind}已不存在，请重新选择。" if destination_selected else f"已存在同名{kind}。"
            QMessageBox.warning(self, "导入失败" if destination_selected else "创建失败", message)
            return
        except sqlite3.Error as exc:
            logging.getLogger("echoplay.library").exception(
                "Could not create playlist %s", name
            )
            QMessageBox.warning(self, "创建失败", str(exc))
            return
        if completed_job_id is not None:
            try:
                finish_import_job(checkpoint_path, completed_job_id)
            except sqlite3.Error:
                logging.getLogger("echoplay.library").exception("Could not clear completed import progress")
        self._set_library_collection_id(playlist_id)
        self._refresh_library_playlists()
        self.refresh_library()
        self.page_stack.setCurrentWidget(self.library_tab)
        if favorite_playlists:
            self._notify_library_change(f"已导入 {len(favorite_playlists)} 个 B 站收藏夹。")
        elif tracks:
            self._notify_library_change(f"已导入 {len(tracks)} 首歌曲。")

    def _rename_library_playlist(self):
        favorites = self._viewing_favorites
        kind = "收藏夹" if favorites else "歌单"
        playlist_id = self.selected_favorite_folder_id if favorites else self.selected_library_playlist_id
        item = self.library_playlist_list.currentItem()
        if playlist_id is None or item is None:
            return
        name, accepted = QInputDialog.getText(
            self, f"重命名{kind}", f"{kind}名称：", text=item.text()
        )
        name = name.strip()
        if not accepted or not name or name == item.text():
            return
        try:
            self.store.rename_playlist(playlist_id, name, favorites=favorites)
        except sqlite3.IntegrityError:
            QMessageBox.warning(self, "重命名失败", f"已存在同名{kind}。")
            return
        except sqlite3.Error as exc:
            logging.getLogger("echoplay.library").exception(
                "Could not rename playlist %d", playlist_id
            )
            QMessageBox.warning(self, "重命名失败", str(exc))
            return
        self._refresh_library_playlists()
        self.library_title.setText(name)

    def _delete_library_playlist(self):
        favorites = self._viewing_favorites
        kind = "收藏夹" if favorites else "歌单"
        retained = "全部收藏" if favorites else "曲库"
        playlist_id = self.selected_favorite_folder_id if favorites else self.selected_library_playlist_id
        item = self.library_playlist_list.currentItem()
        if playlist_id is None or item is None:
            return
        answer = QMessageBox.question(
            self,
            f"删除{kind}",
            f"确定删除{kind}“{item.text()}”？其中的音频仍会保留在{retained}。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete_playlist(playlist_id, favorites=favorites)
        except sqlite3.Error as exc:
            logging.getLogger("echoplay.library").exception(
                "Could not delete playlist %d", playlist_id
            )
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self._set_library_collection_id(None)
        self._refresh_library_playlists()
        self.refresh_library()


    def _make_playback_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("playbackBar")
        bar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        self.playback_layout_stack = QStackedWidget()
        bar_layout.addWidget(self.playback_layout_stack)
        standard = QWidget()
        self.playback_layout_stack.addWidget(standard)
        main_row = QHBoxLayout(standard)
        self.playback_row = main_row
        main_row.setContentsMargins(14, 8, 14, 8)
        main_row.setSpacing(8)
        self.playback_info = QWidget()
        self.playback_info.setMinimumWidth(_PLAYBACK_INFO_MIN_WIDTH)
        track_info = QVBoxLayout(self.playback_info)
        track_info.setContentsMargins(0, 0, 0, 0)
        track_info.setSpacing(1)
        self.playback_title = MarqueeLabel("尚未播放")
        self.playback_title.setStyleSheet("font-weight: 600;")
        self.playback_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.playback_artist = QLabel("—")
        self.playback_artist.setTextFormat(Qt.TextFormat.PlainText)
        self.playback_artist.setObjectName("mutedText")
        self.playback_artist.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.playback_status = PlaybackStatusLabel()
        self.playback_status.setTextFormat(Qt.TextFormat.PlainText)
        self.playback_status.setObjectName("mutedText")
        self.playback_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._set_playback_status(_PlaybackStatus.READY)
        track_info.addWidget(self.playback_title)
        track_info.addWidget(self.playback_artist)
        track_info.addWidget(self.playback_status)
        self.play_pause_button = OutlinedPushButton()
        self.play_pause_action = "play"
        self.play_pause_button.setObjectName("playbackControlButton")
        self.play_pause_button.setProperty("primaryTransport", True)
        self.play_pause_button.setIconSize(QSize(22, 22))
        self.play_pause_button.setToolTip("继续")
        self.play_pause_button.setAccessibleName("继续")
        self.play_pause_button.setEnabled(False)
        self.play_pause_button.clicked.connect(self.toggle_play_pause)
        self.previous_button = OutlinedPushButton()
        self.previous_button.setObjectName("playbackControlButton")
        self.previous_button.setIconSize(QSize(22, 22))
        self.previous_button.setToolTip("上一首")
        self.previous_button.setAccessibleName("上一首")
        self.previous_button.setEnabled(False)
        self.previous_button.clicked.connect(self.play_previous)
        self.next_button = OutlinedPushButton()
        self.next_button.setObjectName("playbackControlButton")
        self.next_button.setIconSize(QSize(22, 22))
        self.next_button.setToolTip("下一首")
        self.next_button.setAccessibleName("下一首")
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.play_next)
        self.volume_button = OutlinedToolButton()
        self.volume_button.setObjectName("volumeButton")
        self.volume_button.setIconSize(QSize(22, 22))
        self.volume_button.setFixedSize(32, 32)
        self.volume_button.setToolTip("音量")
        self.volume_button.setAccessibleName("音量")
        self.volume_button.clicked.connect(self.toggle_mute)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("volumeSlider")
        self.volume_slider.setRange(0, 100)
        saved_volume = self.settings.value("audio/volume", 70, type=int)
        initial_volume = max(0, min(100, saved_volume))
        saved_nonzero_volume = self.settings.value(
            "audio/last_nonzero_volume", 70, type=int
        )
        self._last_nonzero_volume = (
            initial_volume
            if initial_volume
            else max(1, min(100, saved_nonzero_volume))
        )
        self.volume_slider.setValue(initial_volume)
        self.volume_slider.setFixedWidth(76)
        self.volume_slider.valueChanged.connect(self.set_volume)
        self.set_volume(self.volume_slider.value())
        self.playback_order = "列表循环"
        saved_loop = self.settings.value("playback/loop_order", "列表循环", type=str)
        self.loop_order = saved_loop if saved_loop in _LOOP_ICONS else "列表循环"
        self.repeat_button = OutlinedToolButton()
        self.shuffle_button = OutlinedToolButton()
        for button in (self.repeat_button, self.shuffle_button):
            button.setObjectName("playbackOrderButton")
            button.setCheckable(True)
        self.repeat_button.clicked.connect(self._toggle_loop_order)
        self.shuffle_button.clicked.connect(self._toggle_shuffle)
        self.shuffle_button.setToolTip("随机播放")
        self.shuffle_button.setAccessibleName("随机播放")
        self.playback_speed_button = OutlinedToolButton()
        self.playback_speed_button.setObjectName("playbackSpeedButton")
        self.playback_speed_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.playback_speed_button.clicked.connect(self._show_playback_rate_menu)
        self.playback_rate_menu = QMenu(self.playback_speed_button)
        self.playback_rate_menu.setObjectName("playbackRateMenu")
        self.playback_rate_actions = {}
        for rate in _PLAYBACK_RATES:
            action = self.playback_rate_menu.addAction(f"{rate:g}×")
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, speed=rate: self._set_playback_rate(speed))
            self.playback_rate_actions[rate] = action
        saved_rate = self.settings.value("playback/rate", 1.0, type=float)
        self._set_playback_rate(saved_rate if saved_rate in _PLAYBACK_RATES else 1.0)
        self.playback_queue_button = OutlinedToolButton()
        self.playback_queue_button.setObjectName("playbackQueueButton")
        self.playback_queue_button.setIconSize(QSize(22, 22))
        self.playback_queue_button.setToolTip("待播列表")
        self.playback_queue_button.setAccessibleName("待播列表")
        self.playback_queue_popup = PlaybackQueuePopup(self.playback_queue_button, self)
        self.playback_queue_button.clicked.connect(self._toggle_playback_queue)
        self.playback_queue_popup.tracks.itemDoubleClicked.connect(self._play_queued_track)
        saved_order = self.settings.value("playback/order", "列表循环", type=str)
        self._set_playback_order(
            saved_order if saved_order in _LOOP_ICONS or saved_order == "随机播放" else "列表循环"
        )
        self.playback_cover = QLabel("♪")
        self._playback_cover_key = None
        self.playback_cover.setObjectName("playbackCover")
        self.playback_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playback_cover.setFixedSize(44, 44)
        self.elapsed_label = QLabel("00:00")
        self.progress_slider = PlaybackProgressSlider()
        self.progress_slider.setObjectName("playbackProgressSlider")
        self.progress_slider.setRange(0, 0)
        self.progress_slider.sliderPressed.connect(self._begin_seek)
        self.progress_slider.sliderReleased.connect(self._finish_seek)
        self.duration_label = QLabel("00:00")
        for label in (self.elapsed_label, self.duration_label):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        excel = QWidget()
        self.playback_layout_stack.addWidget(excel)
        excel_layout = QVBoxLayout(excel)
        excel_layout.setContentsMargins(0, 0, 0, 0)
        excel_layout.setSpacing(0)
        self.excel_playback_divider = QFrame()
        self.excel_playback_divider.setObjectName("excelPlaybackDivider")
        self.excel_playback_divider.setFixedHeight(3)
        excel_layout.addWidget(self.excel_playback_divider)
        numbered_controls = QHBoxLayout()
        numbered_controls.setContentsMargins(0, 0, 0, 0)
        numbered_controls.setSpacing(0)
        self.excel_playback_row_header = ExcelSheetRowHeader()
        numbered_controls.addWidget(self.excel_playback_row_header)
        excel_layout.addLayout(numbered_controls)
        excel_row = QHBoxLayout()
        excel_row.setContentsMargins(0, 0, 0, 0)
        excel_row.setSpacing(0)
        self.excel_playback_info = ExcelPlaybackCell()
        self.excel_playback_info.setObjectName("excelPlaybackInfo")
        self.excel_playback_info.setLayout(QVBoxLayout())
        self.excel_playback_info.layout().setContentsMargins(5, 0, 5, 0)
        excel_row.addWidget(self.excel_playback_info)
        self.excel_transport = ExcelCellPanel((ExcelSheetStack.cell_height,) * 2)
        excel_row.addWidget(self.excel_transport, 1)
        excel_row.addStretch()
        numbered_controls.addLayout(excel_row, 1)
        self._set_playback_layout(False)
        return bar

    def _set_playback_layout(self, excel):
        for button in (self.previous_button, self.next_button, self.play_pause_button,
                       self.volume_button, self.repeat_button, self.shuffle_button, self.playback_speed_button,
                       self.playback_queue_button):
            if excel:
                button.setMinimumSize(0, 0)
                button.setMaximumSize(16777215, 16777215)
            else:
                size = 42 if button is self.play_pause_button else 32
                button.setFixedSize(size, size)
            button.setIconSize(QSize(18, 18) if excel else QSize(22, 22))
        self.volume_slider.setMinimumWidth(0)
        self.volume_slider.setMaximumWidth(16777215 if excel else 76)
        self.playback_queue_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if excel else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        if excel:
            self.excel_playback_info.setFixedWidth(self.sidebar.width())
            self.excel_playback_info.layout().addWidget(self.playback_info)
        else:
            self.excel_transport.set_cells({})
            self.playback_queue_button.setText("待播列表")
            self.playback_queue_button.setFixedSize(98, 32)
            for widget, stretch in (
                (self.playback_cover, 0), (self.playback_info, 1),
                (self.previous_button, 0), (self.play_pause_button, 0), (self.next_button, 0),
                (self.elapsed_label, 0), (self.progress_slider, 2), (self.duration_label, 0),
                (self.volume_button, 0), (self.volume_slider, 0),
                (self.repeat_button, 0), (self.shuffle_button, 0), (self.playback_speed_button, 0),
                (self.playback_queue_button, 0),
            ):
                self.playback_row.addWidget(widget, stretch)
        self.playback_layout_stack.setCurrentIndex(int(excel))
        self._reserve_playback_status_space()

    def _place_excel_playback_controls(self):
        transport = (
            (self.previous_button, 0, 1),
            (self.play_pause_button, 1, 1),
            (self.next_button, 2, 1),
            (self.volume_button, 3, 1),
            (self.volume_slider, 4, 2),
            (self.repeat_button, 6, 1),
            (self.shuffle_button, 7, 1),
            (self.playback_speed_button, 8, 1),
            (self.playback_queue_button, 9, 3),
        )
        cells = {widget: (1, column, 1, span) for widget, column, span in transport}
        cells.update({
            self.elapsed_label: (0, 0, 1, 1),
            self.progress_slider: (0, 1, 1, 10),
            self.duration_label: (0, 11, 1, 1),
        })
        self.excel_transport.set_cells(cells)
        for widget in cells:
            widget.show()

    def play_library_track(self, item: QListWidgetItem):
        track = item.data(Qt.ItemDataRole.UserRole)
        if item.listWidget() is self.favorite_results:
            part = self._favorite_resume_part(track, self.search_result_pages.get(id(item)))
            if part:
                self._play_result_track(part, item)
                return
        self._request_play_track(
            track, require_library=True, from_library_view=True, source_scope=self._library_view_scope(),
        )

    def _favorite_resume_part(self, track, pages):
        if track.is_local or track.is_standalone or track.page_count == 1:
            return None
        if self._playing_favorite and self._playing_favorite.playlist_id == track.playlist_id:
            self._save_favorite_position()
        progress = self._read_favorite_progress(track)
        if not progress:
            return None
        page, _ = progress
        if pages and not any(part.page_number == page for part in pages):
            page = track.page_number
        if page == track.page_number and (track.page_count or 0) <= 1 and len(pages or ()) <= 1:
            return None
        return replace(track, page_number=page, page_url=f"https://www.bilibili.com/video/{track.bvid}/?p={page}")

    def _request_play_track(
        self,
        track: Track | None,
        *,
        require_library: bool = False,
        record_history: bool = False,
        queue_tail: list[tuple[str, int, bool]] | None = None,
        from_library_view: bool = False,
        source_scope: int | str | _FavoritesScope | None = None,
        result_tracks: tuple[Track, ...] | None = None,
        favorite: Track | None = None,
    ):
        if not track:
            return
        already_loading = self.pending_play_id == track.playback_id
        follows_view = self._playback_follows_library_view()
        view_scope = source_scope if from_library_view else self._library_view_scope()
        if require_library and follows_view and isinstance(view_scope, _FavoritesScope):
            from_library_view = True
        scope = view_scope if from_library_view or follows_view else self._playback_library_scope
        favorites = isinstance(scope, _FavoritesScope)
        if (not (from_library_view or record_history or require_library)
                and self._playing_favorite and track.bvid == self._playing_favorite.bvid):
            favorite = self._playing_favorite
        if require_library and not already_loading:
            library_track = self.store.get_favorite(track) if favorites else self.store.get_track(track)
            if library_track is None:
                self._notify_library_change("该音频已取消收藏。" if favorites else "该分P已不在曲库中，无法播放。")
                return
            track = library_track
        if require_library and favorites and not track.is_local:
            favorite = track
        if already_loading:
            if self._playing_favorite != favorite:
                self._set_favorite_source(favorite, track)
            source_changed = self._update_playback_source(
                from_library_view, view_scope, from_search=record_history, result_tracks=result_tracks,
            )
            self._record_current_play_in_history = record_history
            if source_changed:
                self._load_playback_playlist()
            if source_changed or queue_tail is not None:
                self._set_playback_queue_tail(queue_tail)
                self._update_track_navigation()
            return
        logging.getLogger("echoplay.playback").info(
            "Requested playback for track=%s", track.bvid
        )
        cached_audio = None
        if self._next_audio_prefetch is not None:
            cached_audio = self._next_audio_prefetch.take(track)
            self._next_audio_prefetch.cancel()
            self._next_audio_prefetch = None
        self.stop_playback(update_status=False)
        self._set_favorite_source(favorite, track)
        self._update_playback_source(
            from_library_view, view_scope, from_search=record_history, result_tracks=result_tracks,
        )
        self.pending_play_id = track.playback_id
        self._load_playback_playlist()
        if require_library and not favorites:
            track = replace(track, title=self._library_track_title(track))
        self.current_track = track
        self._set_playback_queue_tail(queue_tail)
        if track.playlist_id in self._shuffle_remaining:
            self._shuffle_remaining.remove(track.playlist_id)
        self._record_current_play_in_history = record_history
        self._history_recorded_play_id = None
        self._update_track_navigation()
        self._set_playback_track_info(track)
        if track.is_local:
            self._play_local_track(track)
            return
        self._set_playback_status(_PlaybackStatus.RESOLVING)
        if cached_audio is not None:
            stream, data = cached_audio
            self._audio_resolved(track, stream, cached_data=data)
            return
        worker = Worker(resolve_audio_stream, track, dict(self.bilibili_cookies), self.stream_quality)
        worker.signals.succeeded.connect(
            lambda stream, item_track=track: self._audio_stream_ready.emit(item_track, stream)
        )
        worker.signals.failed.connect(
            lambda message, play_id=track.playback_id:
                self._audio_stream_failed.emit(play_id, message)
        )
        self._start_worker(worker)

    def _play_local_track(self, track: Track):
        source = QUrl(track.page_url)
        filename = source.toLocalFile()
        if not filename or not Path(filename).is_file():
            self._playback_failed(f"找不到本地音频文件：{filename or track.title}")
            return

        self.pending_play_id = None
        self.active_play_id = track.playback_id
        self._set_playback_status(_PlaybackStatus.DECODING)
        self._set_play_pause_action("pause")
        self._update_track_navigation()
        self._playback_start_timer.start()
        self.media_player.setSource(source)
        if self.active_play_id == track.playback_id:
            self.media_player.play()

    def _update_playback_source(
        self, from_library_view: bool, view_scope, *, from_search: bool, result_tracks: tuple[Track, ...] | None,
    ) -> bool:
        if not from_library_view and not from_search:
            return False
        library_scope = view_scope if from_library_view else None
        changed = (
            self._playback_uses_library_scope != from_library_view
            or self._playback_library_scope != library_scope
            or self._playback_result_tracks != result_tracks
        )
        self._playback_uses_library_scope = from_library_view
        self._playback_library_scope = library_scope
        self._playback_result_tracks = result_tracks
        self._pending_result_playback_item = None
        if changed:
            self._shuffle_remaining.clear()
            self._shuffle_playlist_ids.clear()
        return changed

    def _playback_follows_library_view(self) -> bool:
        return self._playback_result_tracks is None and not self._playback_uses_library_scope

    def _load_playback_playlist(self):
        if self._playback_result_tracks is not None:
            self.playlist = list(self._playback_result_tracks)
        elif self._playback_uses_library_scope:
            self.playlist = self._list_library_tracks(self._playback_library_scope)
        else:
            self.playlist = self._list_current_library_tracks(self.library_filter.text())

    def _start_worker(self, worker: Worker, *, independent_cover: bool = False):
        self._workers.add(worker)
        worker.signals.finished.connect(
            self._worker_finished, Qt.ConnectionType.QueuedConnection
        )
        pool = self.pool
        if worker.function is search_videos:
            pool = self.search_pool
        elif worker.function in (fetch_cover, self._fetch_library_cover, fetch_account_avatar):
            pool = self.cover_pool
            if worker.function is fetch_cover and not independent_cover:
                worker.result_epoch = self._result_epoch
        elif worker.function in (fetch_video_pages, fetch_creator_profile, fetch_video_chapters):
            pool = self.metadata_pool
        worker.task_pool = pool
        pool.start(worker, 1 if worker.function == self._fetch_library_cover else 0)

    def _worker_finished(self, worker: Worker):
        self._workers.discard(worker)
        job = getattr(worker, "prefetch_job", None)
        if job is not None and job is self._next_audio_prefetch:
            self._prepare_preloaded_audio(job)
        buffer = getattr(worker, "streaming_audio_buffer", None)
        if buffer is not None:
            buffer.producer_done = True
            self._try_dispose_audio_buffer(buffer)

    def _on_audio_stream_ready(self, track: Track, stream: AudioStream):
        logging.getLogger("echoplay.playback").info(
            "Audio resolution delivered to UI thread: track=%s", track.bvid
        )
        self._audio_resolved(track, stream)

    def _on_audio_stream_failed(self, bvid: str, message: str):
        if self.pending_play_id == bvid or self.active_play_id == bvid:
            self._playback_failed(message)

    def _audio_resolved(self, track: Track, stream: AudioStream, *, cached_data=None):
        logging.getLogger("echoplay.playback").info(
            "Audio resolution callback: track=%s pending=%s",
            track.playback_id, self.pending_play_id,
        )
        if self.pending_play_id != track.playback_id:
            logging.getLogger("echoplay.playback").info(
                "Ignoring stale audio resolution for track=%s", track.bvid
            )
            return
        if (
            self.current_track is not None
            and self.current_track.playback_id == track.playback_id
        ):
            track = replace(track, title=self.current_track.title)
        self.playback_title.setText(track.title)
        self._set_playback_status(_PlaybackStatus.LOADING)
        self.play_pause_button.setEnabled(False)
        preloaded = self._preloaded_audio
        if (cached_data is not None and preloaded is not None
                and preloaded[0] == track.playback_id
                and preloaded[2].mediaStatus() != QMediaPlayer.MediaStatus.InvalidMedia):
            _, buffer, player = preloaded
            self._preloaded_audio = None
            buffer.preloaded_player = player
        else:
            self._clear_preloaded_audio()
            buffer = (StreamingAudioDevice(self, initial_data=cached_data)
                      if cached_data is not None else RangeAudioDevice(stream, self))
        if not buffer.isOpen() and not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
            buffer.deleteLater()
            self._playback_failed("无法创建音频流缓冲区。")
            return
        self.audio_buffer = buffer
        self._load_playback_chapters(track, stream.cid)
        if cached_data is not None:
            buffer.finish()
            buffer.producer_done = True
            self._on_audio_device_ready(track, stream, buffer)
            self._schedule_next_audio_prefetch()
            return
        last_progress_time = 0.0

        def report_progress(received, total):
            nonlocal last_progress_time
            now = monotonic()
            if now - last_progress_time >= 0.2 or received == total:
                self._audio_download_progress.emit(track.playback_id, received, total)
                last_progress_time = now

        def download():
            received = buffer.download(
                lambda: self._audio_device_ready.emit(track, stream, buffer),
                report_progress,
            )
            self._audio_download_complete.emit(track.playback_id, received, buffer)
            return received

        logging.getLogger("echoplay.playback").info(
            "Streaming audio into a seekable memory buffer for track=%s quality=%s",
            track.bvid, stream.description,
        )
        worker = Worker(download)
        worker.streaming_audio_buffer = buffer
        worker.signals.failed.connect(
            lambda message, play_id=track.playback_id, item_buffer=buffer:
                self._audio_download_failed.emit(play_id, message, item_buffer)
        )
        self._start_worker(worker)

    def _on_audio_download_progress(self, bvid: str, received: int, total: int):
        if self.pending_play_id != bvid:
            return
        amount = f"{received / (1024 * 1024):.1f}"
        if total:
            amount += f"/{total / (1024 * 1024):.1f}"
        self._set_playback_status(_PlaybackStatus.LOADING, detail=f"已接收 {amount} MB")

    def _on_audio_device_ready(
        self, track: Track, stream: AudioStream, buffer: StreamingAudioDevice | RangeAudioDevice
    ):
        if self.pending_play_id != track.playback_id:
            return
        if self.audio_buffer is not buffer:
            return
        self.pending_play_id = None
        self.active_play_id = track.playback_id
        buffer.player_released = False
        source_hint = QUrl(f"memory://audio.{stream.format_hint}")
        preloaded_player = getattr(buffer, "preloaded_player", None)
        if preloaded_player is not None:
            previous_player = self.media_player
            self._connect_playback_signals(previous_player, False)
            previous_player.setAudioOutput(None)
            self.media_player = preloaded_player
            self.media_player.setAudioOutput(self.audio_output)
            self.media_player.setPlaybackRate(self.playback_rate)
            self._connect_playback_signals(self.media_player, True)
            previous_player.deleteLater()
            buffer.preloaded_player = None
            self.progress_slider.setEnabled(self.media_player.isSeekable())
            self._on_duration_changed(self.media_player.duration())
        else:
            self.media_player.setSourceDevice(buffer, source_hint)
        self._set_playback_status(_PlaybackStatus.DECODING)
        self._set_play_pause_action("pause")
        self._update_track_navigation()
        self._playback_start_timer.start()
        logging.getLogger("echoplay.playback").info(
            "Starting playback from streamed audio: track=%s buffered_bytes=%d",
            track.bvid, buffer.bytesAvailable(),
        )
        self.media_player.play()
        self._schedule_next_audio_prefetch()
        logging.getLogger("echoplay.playback").info(
            "Media source submitted: format=%s status=%s state=%s",
            stream.format_hint,
            self.media_player.mediaStatus().name,
            self.media_player.playbackState().name,
        )

    def _on_audio_outputs_changed(self):
        device = QMediaDevices.defaultAudioOutput()
        if self.audio_output.device() != device:
            self.audio_output.setDevice(device)

    def _on_audio_download_complete(
        self, bvid: str, received: int, buffer: StreamingAudioDevice | RangeAudioDevice
    ):
        if self.audio_buffer is not buffer:
            return
        buffer.producer_done = True
        self._schedule_next_audio_prefetch()
        logging.getLogger("echoplay.playback").info(
            "Audio stream received: track=%s bytes=%d", bvid, received
        )
        if (
            self.active_play_id == bvid
            and self._pending_seek_position is not None
        ):
            position = self._pending_seek_position
            resume_playback = self._resume_after_download
            self._pending_seek_position = None
            self._resume_after_download = False
            self.media_player.setPosition(position)
            if resume_playback:
                self.media_player.play()
                self._set_playback_status(_PlaybackStatus.PLAYING)
                self._set_play_pause_action("pause")
            else:
                self._set_playback_status(_PlaybackStatus.PAUSED)
                self._set_play_pause_action("play")
            logging.getLogger("echoplay.playback").info(
                "Applied deferred seek at %d ms after audio download: track=%s resume=%s",
                position,
                bvid,
                resume_playback,
            )
        else:
            self._pending_seek_position = None
            self._resume_after_download = False

    def _connect_playback_signals(self, player, connect):
        bindings = (
            (player.positionChanged, self._on_position_changed),
            (player.durationChanged, self._on_duration_changed),
            (player.playbackStateChanged, self._on_playback_state_changed),
            (player.mediaStatusChanged, self._on_media_status_changed),
            (player.bufferProgressChanged, self._on_media_buffer_progress),
            (player.errorOccurred, self._on_media_error),
            (player.seekableChanged, self._on_seekable_changed),
        )
        for signal, callback in bindings:
            if connect:
                signal.connect(callback)
            else:
                signal.disconnect(callback)

    def _clear_preloaded_audio(self):
        if self._preloaded_audio is None:
            return
        _, buffer, player = self._preloaded_audio
        self._preloaded_audio = None
        player.setSource(QUrl())
        player.deleteLater()
        buffer.close()
        buffer.deleteLater()

    def _prepare_preloaded_audio(self, job):
        cached = job.peek()
        if cached is None:
            return
        stream, data = cached
        self._clear_preloaded_audio()
        buffer = StreamingAudioDevice(self, initial_data=data)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        buffer.finish()
        buffer.producer_done = True
        player = QMediaPlayer(self)
        player.setSourceDevice(buffer, QUrl(f"memory://audio.{stream.format_hint}"))
        self._preloaded_audio = (job.track.playback_id, buffer, player)

    def _schedule_next_audio_prefetch(self):
        if (self._effective_playback_order() != "列表循环" or len(self.playlist) < 2
                or self._current_playlist_index() < 0):
            return
        upcoming = self._upcoming_tracks()
        if not upcoming:
            return
        target = upcoming[0]
        if target.is_local or (self.current_track is not None and self.current_track.is_local):
            return
        if (self._next_audio_prefetch is not None
                and self._next_audio_prefetch.track.playback_id == target.playback_id):
            return
        if self._next_audio_prefetch is not None:
            self._next_audio_prefetch.cancel()
        self._clear_preloaded_audio()
        self._next_audio_prefetch = AudioPrefetch(target, self.bilibili_cookies, self.stream_quality)
        worker = Worker(self._next_audio_prefetch.run)
        worker.prefetch_job = self._next_audio_prefetch
        self._start_worker(worker)

    def _on_audio_download_failed(
        self, bvid: str, message: str, buffer: StreamingAudioDevice | RangeAudioDevice
    ):
        if self.audio_buffer is buffer and (
            self.pending_play_id == bvid or self.active_play_id == bvid
        ):
            self._playback_failed(message)

    def _on_playback_start_timeout(self):
        if self.active_play_id is not None and self.media_player.playbackState() != \
                QMediaPlayer.PlaybackState.PlayingState:
            media_status = self.media_player.mediaStatus().name
            error = self.media_player.errorString()
            logging.getLogger("echoplay.playback").error(
                "Playback start timed out: track=%s status=%s error=%s",
                self.active_play_id, media_status, error,
            )
            details = f"（媒体状态：{media_status}）"
            if error:
                details += f"\n{error}"
            message = "无法开始播放本地音频" if self.current_track.is_local else "音频已接收，但无法开始播放"
            self._playback_failed(f"{message}{details}")

    def _set_playback_track_info(self, track: Track):
        self.playback_title.setText(track.title)
        artist = track.display_artist or "未知歌手"
        self.playback_artist.setText(artist)
        self.playback_artist.setToolTip(artist)

    def _longest_playback_status_width(self) -> int:
        self.playback_status.ensurePolished()
        metrics = self.playback_status.fontMetrics()
        captions = (f"{source} · {status.value}"
                    for source in (*STREAM_QUALITIES, "本地音频") for status in _PlaybackStatus)
        return max(metrics.horizontalAdvance(caption) for caption in captions)

    def _size_initial_window_for_playback_status(self):
        width = self.minimumWidth()
        if self.skin == "default":
            row = self.playback_row
            previous_geometry = row.geometry()
            row_minimum = row.minimumSize()
            required_width = self._longest_playback_status_width()
            stretch = row.stretch(row.indexOf(self.playback_info)) + row.stretch(row.indexOf(self.progress_slider))
            upper = max(width, row_minimum.width()) + required_width * stretch
            # Ask the actual layout how much room the label gets after spacing and rounding.
            while width < upper:
                candidate = (width + upper) // 2
                row.setGeometry(QRect(0, 0, candidate, row_minimum.height()))
                if self.playback_info.width() >= required_width:
                    upper = candidate
                else:
                    width = candidate + 1
            row.setGeometry(previous_geometry)
            self._playback_status_startup_width = width
        self.resize(width, 700)
        self._reserve_playback_status_space()

    def _reserve_playback_status_space(self):
        width = 0 if self.skin == "excel" else _PLAYBACK_INFO_MIN_WIDTH
        startup_width = getattr(self, "_playback_status_startup_width", None)
        if self.skin == "default" and startup_width is not None and self.width() >= startup_width:
            width = max(width, self._longest_playback_status_width())
        self.playback_info.setMinimumWidth(width)

    def _set_playback_status(self, status: _PlaybackStatus, *, detail: str = ""):
        self._current_playback_status = status
        self._playback_status_detail = detail
        is_local = status != _PlaybackStatus.STOPPED and getattr(self.current_track, "is_local", False)
        source = "本地音频" if is_local else self.stream_quality
        caption = f"{source} · {status.value}"
        self.playback_status.setText(caption)
        self.playback_status.setToolTip(f"{caption}\n{detail}" if detail else caption)

    def _notify_library_change(self, message: str):
        self.library_notification.setText(message)
        self.library_notification.adjustSize()
        self._position_library_notification()
        self.library_notification.raise_()
        self.library_notification.show()
        self.library_notification_timer.start()

    def _position_library_notification(self):
        if not hasattr(self, "library_notification"):
            return
        x = (self.width() - self.library_notification.width()) // 2
        top = self.window_title_bar.height() + 8 if self.window_title_bar is not None else 18
        self.library_notification.move(max(12, x), top)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_playback_status_startup_width"):
            self._reserve_playback_status_space()
        self._position_library_notification()
        self._queue_excel_grid_sync()
        if self.skin == "excel":
            self._update_excel_ribbon_display_size()
        elif hasattr(self, "sidebar"):
            self._apply_default_sidebar_width()

    def _update_excel_ribbon_display_size(self):
        margins = self.root_layout.contentsMargins()
        # Window state and client geometry can disagree during restoration.
        # Always use the screen reference so resize events cannot shrink the image.
        width = self.screen().availableGeometry().width()
        self.excel_ribbon.set_display_width(width - margins.left() - margins.right(), self.devicePixelRatioF())
        self._position_excel_caption()

    def _configure_excel_caption(self, excel):
        title_bar = self.window_title_bar
        if title_bar is None:
            return
        embedded = title_bar.parentWidget() is self.excel_ribbon
        if excel == embedded:
            return
        if excel:
            self.excel_ribbon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            title_bar.setParent(self.excel_ribbon)
            self._position_excel_caption()
        else:
            title_bar.set_ribbon_controls()
            self._window_layout.insertWidget(0, title_bar)
            self.excel_ribbon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_bar.show()

    def _position_excel_caption(self):
        title_bar = self.window_title_bar
        if title_bar is not None and title_bar.parentWidget() is self.excel_ribbon:
            title_bar.set_ribbon_controls(self.excel_ribbon)

    def _retire_audio_buffer(self):
        buffer = self.audio_buffer
        self.audio_buffer = None
        if buffer is not None:
            buffer.cancel()
            self._retired_audio_buffers.append(buffer)
            self._try_dispose_audio_buffer(buffer)

    def _dispose_audio_buffer(self, buffer: StreamingAudioDevice | RangeAudioDevice):
        if buffer not in self._retired_audio_buffers:
            return
        self._retired_audio_buffers.remove(buffer)
        buffer.clear_cached_data()
        buffer.close()
        buffer.deleteLater()

    def _try_dispose_audio_buffer(self, buffer: StreamingAudioDevice | RangeAudioDevice):
        if buffer.producer_done and buffer.player_released:
            self._dispose_audio_buffer(buffer)

    def _load_playback_chapters(self, track: Track, cid: int | None):
        if cid is None:
            return
        key = (track.bvid, cid)
        self._chapter_source = key
        if key in self._chapter_cache:
            self._chapter_cache.move_to_end(key)
            self.progress_slider.set_chapters(self._chapter_cache[key])
            return
        if key in self._chapter_requests:
            return
        self._chapter_requests.add(key)
        worker = Worker(fetch_video_chapters, track, cid, dict(self.bilibili_cookies))
        worker.signals.succeeded.connect(
            lambda chapters: self._playback_chapters_loaded(key, chapters),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.signals.finished.connect(
            lambda _: self._chapter_requests.discard(key),
            Qt.ConnectionType.QueuedConnection,
        )
        self._start_worker(worker)

    def _playback_chapters_loaded(self, key, chapters):
        self._chapter_cache[key] = chapters
        self._chapter_cache.move_to_end(key)
        if len(self._chapter_cache) > 64:
            self._chapter_cache.popitem(last=False)
        if key == self._chapter_source:
            self.progress_slider.set_chapters(chapters)

    def _read_favorite_progress(self, favorite):
        try:
            return self.store.favorite_progress(favorite)
        except sqlite3.Error:
            logging.getLogger("echoplay.playback").exception("Could not read favorite progress")
            return None

    def _set_favorite_source(self, favorite, track):
        self._playing_favorite = favorite
        self._favorite_completed = False
        progress = self._read_favorite_progress(favorite) if favorite else None
        self._favorite_resume_ms = progress[1] if progress and progress[0] == track.page_number else 0
        self._favorite_save_at = monotonic() + 15

    def _save_favorite_position(self, *, finished=False):
        favorite = self._playing_favorite
        track = self.current_track
        if (not favorite or not track or self.active_play_id != track.playback_id
                or track.bvid != favorite.bvid or self._favorite_resume_ms or self._favorite_completed):
            return
        self._favorite_save_at = monotonic() + 15
        count = max(favorite.page_count or 0, track.page_count or 0, len(self._playback_result_tracks or ()))
        duration = self.media_player.duration()
        if count <= 1 and duration < _LONG_VIDEO_MS:
            return
        page = track.page_number
        position = self.media_player.position()
        if finished:
            self._favorite_completed = True
            page = page + 1 if not favorite.is_standalone and page < count else favorite.page_number
            position = 0
        elif position <= 0 or (duration and position >= duration):
            return
        try:
            self.store.save_favorite_progress(favorite, page, position)
        except sqlite3.Error:
            logging.getLogger("echoplay.playback").exception("Could not save favorite progress")

    def _on_seekable_changed(self, seekable):
        self.progress_slider.setEnabled(seekable)
        if seekable:
            self._restore_favorite_position()

    def _restore_favorite_position(self):
        position = self._favorite_resume_ms
        # Qt can report seekable before its backend accepts a seek.
        if (not position or not self.current_track or self.active_play_id != self.current_track.playback_id
                or self.media_player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia
                or not self.media_player.isSeekable()
                or self.media_player.duration() <= 0):
            return
        self._favorite_resume_ms = 0
        if 0 < position < self.media_player.duration():
            self.media_player.setPosition(position)

    def stop_playback(self, update_status: bool = True):
        self._save_favorite_position()
        self._playing_favorite = None
        self._favorite_resume_ms = 0
        if self._next_audio_prefetch is not None:
            self._next_audio_prefetch.cancel()
            self._next_audio_prefetch = None
        self._playback_start_timer.stop()
        self._pending_seek_position = None
        self._resume_after_download = False
        self.pending_play_id = None
        self.active_play_id = None
        self.media_player.stop()
        self.media_player.setSource(QUrl())
        self._retire_audio_buffer()
        self._set_play_pause_action("play")
        self.play_pause_button.setEnabled(False)
        self._chapter_source = None
        self.progress_slider.set_chapters(())
        self.progress_slider.set_duration(0)
        self.progress_slider.setValue(0)
        self.progress_slider.setEnabled(False)
        self.elapsed_label.setText("00:00")
        self.duration_label.setText("00:00")
        self._update_track_navigation()
        self._update_library_playing_indicator()
        if update_status:
            self._pending_result_playback_item = None
            self.playback_title.setText("尚未播放")
            self.playback_artist.setText("—")
            self.playback_artist.setToolTip("")
            self._set_playback_status(_PlaybackStatus.STOPPED)

    def toggle_play_pause(self):
        if self._pending_seek_position is not None:
            self._resume_after_download = not self._resume_after_download
            self._set_play_pause_action(
                "pause" if self._resume_after_download else "play"
            )
            self._set_playback_status(
                _PlaybackStatus.SEEKING
                if self._resume_after_download
                else _PlaybackStatus.SEEK_PAUSED
            )
            return
        state = self.media_player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.media_player.pause()
        elif self.active_play_id is not None:
            self.media_player.play()

    @staticmethod
    def _format_time(milliseconds) -> str:
        seconds = max(0, int(milliseconds or 0) // 1000)
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"

    def _on_position_changed(self, position: int):
        if self._playing_favorite and monotonic() >= self._favorite_save_at:
            self._save_favorite_position()
        if not self._seeking and self._pending_seek_position is None:
            playing = self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            self.progress_slider.set_position(position, smooth=playing)
        displayed_position = (
            self._pending_seek_position
            if self._pending_seek_position is not None
            else position
        )
        elapsed = self._format_time(displayed_position)
        if self.elapsed_label.text() != elapsed:
            self.elapsed_label.setText(elapsed)

    def _on_duration_changed(self, duration: int):
        self.progress_slider.set_duration(duration)
        self.duration_label.setText(self._format_time(duration))
        self.progress_slider.setEnabled(self.media_player.isSeekable())
        self._restore_favorite_position()

    def _begin_seek(self):
        self._seeking = True

    def _finish_seek(self):
        self._seeking = False
        if not self.media_player.isSeekable():
            return
        position = self.progress_slider.value()
        self._favorite_resume_ms = 0
        resume_playback = (
            self._resume_after_download
            if self._pending_seek_position is not None
            else self.media_player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState
        )
        # The stream device can seek before the download completes. Its reader
        # waits only for the requested bytes, so cached positions resume at once.
        self._pending_seek_position = None
        self._resume_after_download = False
        self.media_player.setPosition(position)
        self.elapsed_label.setText(self._format_time(position))
        if resume_playback:
            self.media_player.play()

    def set_volume(self, volume: int):
        volume = max(0, min(100, volume))
        if volume > 0:
            self._last_nonzero_volume = volume
            self.settings.setValue("audio/last_nonzero_volume", volume)
        self.audio_output.setVolume(volume / 100.0)
        self.settings.setValue("audio/volume", volume)
        self._refresh_volume_icon()

    def _on_playback_state_changed(self, state):
        logging.getLogger("echoplay.playback").info(
            "Playback state changed: track=%s state=%s media_status=%s",
            self.active_play_id, state.name, self.media_player.mediaStatus().name,
        )
        if (state != QMediaPlayer.PlaybackState.PlayingState
                and not self._seeking and self._pending_seek_position is None):
            self.progress_slider.set_position(self.media_player.position())
        if state == QMediaPlayer.PlaybackState.PlayingState:
            if (self.current_track is not None
                    and self.active_play_id == self.current_track.playback_id
                    and self._history_recorded_play_id != self.active_play_id):
                try:
                    if self._record_current_play_in_history:
                        self.store.record_playback(self.current_track)
                    if self._playing_favorite:
                        self.store.record_favorite_playback(self._playing_favorite)
                    elif self._playback_uses_library_scope and isinstance(self._playback_library_scope, _FavoritesScope):
                        self.store.record_favorite_playback(self.current_track)
                    elif self._playback_uses_library_scope and not isinstance(self._playback_library_scope, str):
                        self.store.record_playlist_playback(self._playback_library_scope, self.current_track)
                    if self.discovery_row.isVisible():
                        self._refresh_recommendations()
                    self._history_recorded_play_id = self.active_play_id
                except sqlite3.Error:
                    logging.getLogger("echoplay.playback").exception("Could not save playback history")
            self._playback_start_timer.stop()
            self._set_play_pause_action("pause")
            self._set_playback_status(_PlaybackStatus.PLAYING)
            self.play_pause_button.setEnabled(True)
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self._save_favorite_position()
            self._set_play_pause_action("play")
            self._set_playback_status(_PlaybackStatus.PAUSED)
            self.play_pause_button.setEnabled(True)
        else:
            self._set_play_pause_action("play")
            self.play_pause_button.setEnabled(self.active_play_id is not None)
        self._update_library_playing_indicator()

    def _update_library_playing_indicator(self):
        playback_state = self.media_player.playbackState()
        is_active = (
            self.active_play_id is not None
            and self.current_track is not None
            and playback_state in (
                QMediaPlayer.PlaybackState.PlayingState,
                QMediaPlayer.PlaybackState.PausedState,
            )
        )
        active = self.current_track if is_active else None
        active_id = active.playlist_id if active else None
        collection_bvid = active.bvid if active and not active.is_standalone else None
        active_page = active.track_id if collection_bvid is not None else None
        transparent = "background-color: transparent;"
        accent = self.palette().color(QPalette.ColorRole.Highlight).name()
        highlighted = f"background-color: {accent};"

        self.library_items.set_active_track(active_id)
        self._update_playback_cover()
        self._schedule_library_covers()

        active_bvid = active.bvid if active else None
        affected = {self._highlighted_result_bvid, active_bvid} - {None}
        self._highlighted_result_bvid = active_bvid
        item_ids = set().union(*(self._result_rows_by_video.get(bvid, ()) for bvid in affected))
        for item_id in item_ids:
            indicator = self.search_result_play_indicators[item_id]
            item = self.search_result_row_items[item_id]
            track = item.data(Qt.ItemDataRole.UserRole)
            if item.listWidget() is self.history_results:
                is_current = active is not None and track.track_id == active.track_id
            elif track.is_standalone:
                is_current = active_id == track.playlist_id
            else:
                is_current = collection_bvid == track.bvid
            style = highlighted if is_current else transparent
            if indicator.styleSheet() != style:
                indicator.setStyleSheet(style)

            page_list = self.search_result_page_lists.get(item_id)
            if page_list is None:
                continue
            for index in range(page_list.count()):
                page_item = page_list.item(index)
                page = page_item.data(Qt.ItemDataRole.UserRole)
                playing = is_current and page and page.track_id == active_page
                icon = self.playing_page_icon if playing else self.empty_page_icon
                if page_item.icon().cacheKey() != icon.cacheKey():
                    page_item.setIcon(icon)

    def _on_media_status_changed(self, status):
        logging.getLogger("echoplay.playback").info(
            "Media status changed: track=%s status=%s state=%s error=%s",
            self.active_play_id, status.name,
            self.media_player.playbackState().name, self.media_player.errorString(),
        )
        if status == QMediaPlayer.MediaStatus.LoadingMedia:
            self._set_playback_status(_PlaybackStatus.DECODING)
        if status == QMediaPlayer.MediaStatus.LoadedMedia:
            self._restore_favorite_position()
            if self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._set_playback_status(_PlaybackStatus.PLAYING)
            else:
                self._set_playback_status(_PlaybackStatus.AUDIO_READY)
        elif status == QMediaPlayer.MediaStatus.BufferingMedia:
            self._set_playback_status(_PlaybackStatus.BUFFERING)
        elif status == QMediaPlayer.MediaStatus.BufferedMedia:
            self._restore_favorite_position()
            if self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._set_playback_status(_PlaybackStatus.PLAYING)
            elif self.media_player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
                self._set_playback_status(_PlaybackStatus.PAUSED)
            else:
                self._set_playback_status(_PlaybackStatus.AUDIO_READY)
        elif status == QMediaPlayer.MediaStatus.StalledMedia:
            if not self._seeking and self._pending_seek_position is None:
                self.progress_slider.set_position(self.media_player.position())
            self._set_playback_status(_PlaybackStatus.WAITING_FOR_DATA)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._playback_failed(
                self.media_player.errorString() or "Qt Multimedia 无法识别该音频格式。"
            )
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            buffer = self.audio_buffer
            if (
                self.active_play_id is not None
                and buffer is not None
                and not buffer.producer_done
            ):
                if not self._resume_after_download:
                    if self._pending_seek_position is None:
                        self._pending_seek_position = self.media_player.position()
                        self._resume_after_download = True
                    logging.getLogger("echoplay.playback").warning(
                        "Ignoring premature end-of-media while audio is still downloading: "
                        "track=%s position=%d received_bytes=%d",
                        self.active_play_id,
                        self._pending_seek_position,
                        buffer.total_received,
                    )
                self._set_playback_status(
                    _PlaybackStatus.SEEKING
                    if self._resume_after_download
                    else _PlaybackStatus.SEEK_PAUSED
                )
                return
            if self.audio_buffer is not None:
                self.audio_buffer.player_released = True
                self._try_dispose_audio_buffer(self.audio_buffer)
            self._save_favorite_position(finished=True)
            self._next_playlist_track(1, automatic=True)
        elif (
            status == QMediaPlayer.MediaStatus.NoMedia
            and self.media_player.mediaStatus() == QMediaPlayer.MediaStatus.NoMedia
            and self._retired_audio_buffers
        ):
            for buffer in tuple(self._retired_audio_buffers):
                buffer.player_released = True
                self._try_dispose_audio_buffer(buffer)

    def _on_media_buffer_progress(self, progress: float):
        if self.active_play_id is not None and \
                self.media_player.mediaStatus() == QMediaPlayer.MediaStatus.BufferingMedia:
            self._set_playback_status(_PlaybackStatus.BUFFERING, detail=f"缓冲进度 {progress:.0%}")

    def _on_media_error(self, _error, error_string: str):
        if self.active_play_id is not None or self.pending_play_id is not None:
            self._playback_failed(error_string or "Qt Multimedia 无法解码该音轨。")

    def _update_track_navigation(self):
        has_tracks = bool(self.playlist) and self.pending_play_id is None
        self.previous_button.setEnabled(has_tracks)
        self.next_button.setEnabled(has_tracks)
        self._refresh_playback_queue_popup()

    def _current_playlist_index(self) -> int:
        current_id = getattr(self.current_track, "playlist_id", None)
        return next((index for index, track in enumerate(self.playlist)
                     if track.playlist_id == current_id), -1)

    def _upcoming_tracks(self) -> list[Track]:
        if self._playback_queue_tail is not None:
            tracks_by_id = {track.playlist_id: track for track in self.playlist}
            return [tracks_by_id[track_id] for track_id in self._playback_queue_tail
                    if track_id in tracks_by_id]
        mode = self._effective_playback_order()
        if mode == "单曲循环":
            return [self.current_track] if self.current_track is not None else []
        if mode == "随机播放":
            return self._shuffled_upcoming_tracks()
        next_index = self._current_playlist_index() + 1
        return self.playlist[next_index:] + self.playlist[:next_index]

    def _shuffled_upcoming_tracks(self) -> list[Track]:
        tracks_by_id = {track.playlist_id: track for track in self.playlist}
        first_round = tracks_by_id.keys() != self._shuffle_playlist_ids
        if first_round:
            self._shuffle_playlist_ids = set(tracks_by_id)
            self._shuffle_remaining.clear()
        current_id = getattr(self.current_track, "playlist_id", None)
        from_results = self._playback_result_tracks is not None
        if not from_results and current_id in self._shuffle_remaining:
            self._shuffle_remaining.remove(current_id)
        if not self._shuffle_remaining:
            candidates = list(tracks_by_id)
            if (first_round or not from_results) and current_id in tracks_by_id:
                candidates.remove(current_id)
            shuffle(candidates)
            if len(candidates) > 1 and candidates[0] == current_id:
                candidates[0], candidates[1] = candidates[1], candidates[0]
            self._shuffle_remaining = candidates
        return [tracks_by_id[track_id] for track_id in self._shuffle_remaining]

    def _set_playback_queue_contents(self):
        tracks = self._upcoming_tracks()
        titles = None
        if self._playback_result_tracks is not None:
            if len(self._playback_result_tracks) > 1:
                titles = [track.part_title or f"P{track.page_number}" for track in tracks]
            else:
                titles = [track.title for track in tracks]
        self.playback_queue_popup.set_queue(self._effective_playback_order(), tracks, titles=titles)

    def _refresh_playback_queue_popup(self):
        if self.playback_queue_popup.isVisible():
            self._set_playback_queue_contents()

    def _toggle_playback_queue(self):
        popup = self.playback_queue_popup
        if popup.isVisible():
            popup.hide()
            return
        self._set_playback_queue_contents()
        popup.tracks.setCurrentRow(-1)
        popup.show()
        popup.raise_()
        popup.tracks.scrollToTop()

    def _play_queued_track(self, item: QListWidgetItem):
        listing = self.playback_queue_popup.tracks
        following_ids = [listing.item(index).data(Qt.ItemDataRole.UserRole).playlist_id
                         for index in range(listing.row(item) + 1, listing.count())]
        single_loop = self._effective_playback_order() == "单曲循环"
        from_results = self._playback_result_tracks is not None
        self._request_play_track(
            item.data(Qt.ItemDataRole.UserRole),
            require_library=not (from_results or single_loop),
            queue_tail=None if from_results and single_loop else following_ids,
        )
        listing.scrollToTop()

    def _set_playback_queue_tail(self, queue_tail: list[tuple[str, int, bool]] | None):
        self._playback_queue_tail = queue_tail
        if queue_tail is not None:
            self._shuffle_remaining.clear()

    def _next_playlist_track(self, direction: int = 1, *, automatic: bool = False):
        if (automatic and self._pending_result_playback_item is not None
                and self._selected_playback_order() != "单曲循环"):
            self._set_playback_status(_PlaybackStatus.LOADING_PARTS)
            return
        playback_order = self._effective_playback_order()
        if automatic and playback_order == "单曲循环":
            self._request_play_track(self.current_track, queue_tail=self._playback_queue_tail)
            return
        if not self.playlist:
            return
        if playback_order == "随机播放" or (playback_order == "列表循环" and direction == 1):
            upcoming = self._upcoming_tracks()
            if not upcoming and self._playback_queue_tail is not None:
                self._playback_queue_tail = None
                upcoming = self._upcoming_tracks()
            if upcoming:
                tail = ([track.playlist_id for track in upcoming[1:]]
                        if self._playback_queue_tail is not None else None)
                self._play_track(upcoming[0], queue_tail=tail)
                return
            if automatic:
                self._set_playback_status(_PlaybackStatus.ENDED)
                self.play_pause_button.setEnabled(False)
                return
        index = self._current_playlist_index() + direction
        self._play_track(self.playlist[-1 if index < 0 else index % len(self.playlist)])

    def _play_track(self, track: Track | None, *, queue_tail: list[tuple[str, int, bool]] | None = None):
        self._request_play_track(
            track, require_library=self._playback_result_tracks is None, queue_tail=queue_tail,
        )

    def play_previous(self):
        self._next_playlist_track(-1)

    def play_next(self):
        self._next_playlist_track(1)

    def _playback_failed(self, message: str):
        self._save_favorite_position()
        self._playing_favorite = None
        self._favorite_resume_ms = 0
        self._playback_start_timer.stop()
        self._pending_seek_position = None
        self._resume_after_download = False
        self.pending_play_id = None
        self.active_play_id = None
        self._chapter_source = None
        self.progress_slider.set_chapters(())
        self.media_player.stop()
        self.media_player.setSource(QUrl())
        self._retire_audio_buffer()
        self.play_pause_button.setEnabled(False)
        self.progress_slider.setEnabled(False)
        self._update_track_navigation()
        self._update_library_playing_indicator()
        logging.getLogger("echoplay.playback").error(
            "Playback failed for track=%s: %s",
            getattr(self.current_track, "bvid", None), message,
        )
        self._set_playback_status(_PlaybackStatus.FAILED, detail=message)
        QMessageBox.warning(self, "播放失败", message)
    def _update_account_status(self):
        self._sync_stream_quality_access()
        logged_in = bool(self.bilibili_cookies.get("SESSDATA"))
        account_text = (
            self.account_nickname or "正在获取 B 站账号昵称…"
            if logged_in
            else "访客模式 · 搜索无需登录"
        )
        self.settings_account_label.setText(account_text)
        self.account_avatar.setVisible(logged_in)
        if logged_in and not self._account_avatar_ready:
            self.account_avatar.clear()
            self.account_avatar.setText(
                (self.account_nickname or "…")[:1].upper()
            )
        elif not logged_in:
            self._account_avatar_ready = False
            self.account_avatar.clear()
        self.login_button.setText("更换账号" if logged_in else "登录 B 站")
        self.logout_button.setVisible(logged_in)

    def _fetch_account_profile(self):
        cookies = dict(self.bilibili_cookies)
        worker = Worker(fetch_account_profile, cookies)
        worker.signals.succeeded.connect(
            lambda profile, expected_cookies=cookies: self._account_profile_loaded(
                profile, expected_cookies
            )
        )
        worker.signals.failed.connect(
            lambda message, expected_cookies=cookies: self._account_profile_failed(
                message, expected_cookies
            )
        )
        self._start_worker(worker)

    def _account_profile_loaded(
        self, profile: tuple[str, str, bool], expected_cookies: dict[str, str]
    ):
        if self.bilibili_cookies != expected_cookies:
            return
        nickname, avatar_url, self.account_is_vip = profile
        self.account_nickname = nickname
        self._update_account_status()
        if not avatar_url:
            logging.getLogger("echoplay.auth").warning(
                "Bilibili profile did not include an avatar URL"
            )
            return
        worker = Worker(fetch_account_avatar, avatar_url)
        worker.signals.succeeded.connect(
            lambda image_data, expected_cookies=expected_cookies:
                self._account_avatar_loaded(image_data, expected_cookies)
        )
        worker.signals.failed.connect(
            lambda message, expected_cookies=expected_cookies:
                self._account_avatar_failed(message, expected_cookies)
        )
        self._start_worker(worker)

    def _account_avatar_loaded(
        self, image_data: bytes, expected_cookies: dict[str, str]
    ):
        if self.bilibili_cookies != expected_cookies:
            return
        avatar = self._avatar_pixmap(image_data, self.account_avatar.size())
        if avatar.isNull():
            logging.getLogger("echoplay.auth").warning("Could not decode Bilibili account avatar")
            return
        self.account_avatar.setPixmap(avatar)
        self._account_avatar_ready = True

    @staticmethod
    def _avatar_pixmap(image_data: bytes, size: QSize) -> QPixmap:
        pixmap = QPixmap()
        if not pixmap.loadFromData(image_data):
            return pixmap
        scaled = pixmap.scaled(
            size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        cropped = scaled.copy(
            (scaled.width() - size.width()) // 2,
            (scaled.height() - size.height()) // 2,
            size.width(),
            size.height(),
        )
        rounded = QPixmap(size)
        rounded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(0, 0, size.width(), size.height())
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, cropped)
        painter.end()
        return rounded

    def _account_avatar_failed(
        self, message: str, expected_cookies: dict[str, str]
    ):
        if self.bilibili_cookies != expected_cookies:
            return
        logging.getLogger("echoplay.auth").warning(
            "Could not load Bilibili account avatar: %s", message
        )

    def _account_profile_failed(self, message: str, expected_cookies: dict[str, str]):
        if self.bilibili_cookies != expected_cookies:
            return
        clear_session()
        self.bilibili_cookies = {}
        self.account_nickname = None
        self.account_is_vip = False
        self._account_avatar_ready = False
        self._update_account_status()
        logging.getLogger("echoplay.auth").warning(
            "Could not fetch Bilibili account profile; treating session as logged out: %s",
            message,
        )

    def open_login_dialog(self):
        from echoplay.ui.login_dialog import BilibiliLoginDialog, prepare_webengine_runtime

        runtime_error = prepare_webengine_runtime()
        if runtime_error:
            logging.getLogger("echoplay.auth").error(
                "Qt WebEngine runtime unavailable: %s", runtime_error
            )
            QMessageBox.critical(self, "无法打开登录页面", runtime_error)
            return

        dialog = BilibiliLoginDialog(self)
        self.login_dialog = dialog
        dialog.login_succeeded.connect(self._save_bilibili_login)
        dialog.exec()
        self.login_dialog = None

    def _save_bilibili_login(self, cookies: dict[str, str]):
        try:
            save_session(cookies)
        except Exception as exc:
            QMessageBox.warning(self, "登录状态保存失败", str(exc))
            if self.login_dialog:
                self.login_dialog.status.setText(f"登录成功，但保存失败：{exc}")
            return
        self.bilibili_cookies = cookies
        self.account_nickname = None
        self.account_is_vip = False
        self._account_avatar_ready = False
        self._update_account_status()
        self._fetch_account_profile()
        if self.login_dialog:
            self.login_dialog.accept()

    def logout_bilibili(self):
        clear_session()
        self.bilibili_cookies = {}
        self.account_nickname = None
        self.account_is_vip = False
        self._account_avatar_ready = False
        self._pending_result_playback_item = None
        self.stop_playback(update_status=False)
        self._update_account_status()

    def _toggle_window_minimized(self):
        if self.isMinimized():
            activate_window(self)
        else:
            self.showMinimized()

    def closeEvent(self, event):
        self._release_global_shortcuts()
        QGuiApplication.instance().removeEventFilter(self.control_appearance)
        if self._native_text_cursor is not None:
            QGuiApplication.instance().removeNativeEventFilter(self._native_text_cursor)
        if self.isVisible():
            self.settings.setValue("window/geometry", self.saveGeometry())
            self.settings.sync()
        self._library_add_request = None
        self._pending_result_playback_item = None
        self.search_generation += 1
        self._creator_generation += 1
        self._creator_retry_timer.stop()
        self._subscription_check_timer.stop()
        if self._subscription_check_cancelled is not None:
            self._subscription_check_cancelled.set()
        self._taskbar_icon_refresh_timer.stop()
        self._cache_monitor.stop()
        self._library_filter_timer.stop()
        self._search_page_prefetch_timer.stop()
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        self.playback_queue_popup.hide()
        self._clear_preloaded_audio()
        self.stop_playback(update_status=False)
        self._library_cover_timer.stop()
        self.excel_grid_timer.stop()
        if self._taskbar_icon_handle:
            _set_taskbar_large_icon(int(self.winId()), 0)
            self._destroy_windows_icon(self._taskbar_icon_handle)
            self._taskbar_icon_handle = None
        super().closeEvent(event)

    def _show_recent_searches(self):
        if not self.search_input.hasFocus() or not self.search_input.isVisible():
            return
        if self.search_history_popup.isVisible():
            return
        self._dismiss_search_suggestions()
        keywords = self.store.list_search_history()
        if self.search_history_model.stringList() != keywords:
            self.search_history_model.setStringList(keywords)
        self.search_history_popup.show_below_input()

    def _dismiss_search_suggestions(self):
        self._suggestion_generation += 1
        self._suggestion_waiting = False
        self._suggestion_timer.stop()
        self._suggestion_popup.hide()

    def _schedule_search_suggestions(self):
        self._dismiss_search_suggestions()
        keyword = self.search_input.text().strip()
        if (self.search_input.hasFocus() and not self._suggestion_composing
                and 0 < len(keyword) <= 100 and not is_video_link(keyword)
                and normalize_video_id(keyword) is None):
            self._suggestion_timer.start()

    def _search_composition_changed(self, composing: bool):
        self._suggestion_composing = composing
        self._schedule_search_suggestions()

    def _request_search_suggestions(self):
        if not self.search_input.hasFocus() or not self.search_input.isVisible() or self.search_loading:
            return
        keyword = self.search_input.text().strip()
        cached = self._suggestion_cache.get(keyword)
        if cached is not None and cached[0] > monotonic():
            self._suggestion_cache.move_to_end(keyword)
            self._show_search_suggestions(cached[1])
            return
        if self._suggestion_running:
            self._suggestion_waiting = True
            return
        self._suggestion_running = True
        worker = Worker(fetch_search_suggestions, keyword)
        worker.signals.succeeded.connect(
            lambda words, generation=self._suggestion_generation: self._search_suggestions_loaded(
                keyword, generation, words
            )
        )
        worker.signals.finished.connect(self._search_suggestions_finished)
        self._start_worker(worker)

    def _search_suggestions_finished(self, _worker):
        self._suggestion_running = False
        if self._suggestion_waiting:
            self._suggestion_waiting = False
            self._request_search_suggestions()

    def _search_suggestions_loaded(self, keyword, generation, words):
        if (generation != self._suggestion_generation or not self.search_input.hasFocus()
                or not self.search_input.isVisible() or self.search_loading):
            return
        if words:
            self._suggestion_cache[keyword] = (monotonic() + 60, words)
            self._suggestion_cache.move_to_end(keyword)
            if len(self._suggestion_cache) > 32:
                self._suggestion_cache.popitem(last=False)
        self._show_search_suggestions(words)

    def _show_search_suggestions(self, words):
        if not words:
            return
        self.search_history_popup.hide()
        self._suggestion_model.setStringList(words)
        self._suggestion_popup.show_below_input()

    def _delete_recent_keyword(self, keyword: str):
        self.store.remove_search_keyword(keyword)
        self.search_history_model.setStringList(self.store.list_search_history())
        self.search_history_popup.refresh_after_deletion()
        self.search_input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _clear_recent_searches(self):
        self.store.clear_search_history()
        self.search_history_model.setStringList([])
        self.search_history_popup.refresh_after_deletion()
        self.search_input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _search_recent_keyword(self, keyword: str):
        if self.search_loading:
            return
        self.search_input.setText(keyword)
        self.search_input.setFocus(Qt.FocusReason.OtherFocusReason)
        self.search()

    def show_playback_history(self):
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        self.page_stack.setCurrentWidget(self.history_tab)
        tracks = tuple(self.store.list_playback_history())
        if tracks != self._displayed_history:
            self._clear_result_rows(self.history_results)
            self._append_search_results(tracks, 0, history=True)
            self._displayed_history = tracks
        self._filter_playback_history()

    def _filter_playback_history(self):
        query = self.history_search_input.text().strip().casefold()
        listing = self.history_results
        count = 0
        for index in range(listing.count()):
            item = listing.item(index)
            track = item.data(Qt.ItemDataRole.UserRole)
            matches = not query or self._track_matches_query(track, query)
            item.setHidden(not matches)
            count += matches
        if query:
            status = f"找到 {count} 条浏览记录" if count else "没有匹配的浏览记录。"
        elif count:
            status = f"最近播放的 {count} 条记录（最多 {PLAYBACK_HISTORY_LIMIT} 条）"
        else:
            status = "暂无浏览记录。播放发现中的结果后会自动记录。"
        self.history_status.setText(status)
        if self.page_stack.currentWidget() is self.history_tab:
            self._search_page_prefetch_timer.start()

    @property
    def search_loading(self) -> bool:
        return self._search_request_generation is not None

    def _start_search_request(self, worker: Worker, generation: int):
        self._search_request_generation = generation
        self.search_button.setEnabled(False)
        self._start_worker(worker)

    def _finish_search_request(self, generation: int):
        if self._search_request_generation == generation:
            self._search_request_generation = None
            self.search_button.setEnabled(True)

    def _on_search_text_changed(self, text):
        if not text.strip():
            self._show_discovery_home()
            return
        self._sync_discovery_controls()
        self._schedule_search_suggestions()

    def _show_discovery_home(self):
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        if self._active_chart == "music" or self._can_return_to_chart:
            self.music_charts.reset()
        self._can_return_to_chart = False
        self._reset_search()
        self._refresh_recommendations()
        self.search_status.setText(self._initial_search_hint)

    def _search_from_chart(self, keyword):
        self._can_return_to_chart = True
        self.chart_back.setToolTip(f"返回{self.music_charts.title.text()}")
        self._search_recent_keyword(keyword)

    def _return_to_chart(self):
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        self._can_return_to_chart = False
        with QSignalBlocker(self.search_input):
            self.search_input.clear()
        self._reset_search(chart="music")
        self.music_charts.table.setFocus()

    def _sync_discovery_controls(self):
        visible = self._active_chart is None
        self.chart_back.setVisible(visible and self._can_return_to_chart)
        self.search_controls.setVisible(visible)
        self.search_input.setVisible(visible)
        self.search_button.setVisible(visible)
        if self.skin == "excel":
            for cell in self.excel_chart_back_tail:
                cell.setVisible(visible and self._can_return_to_chart)
            for cell in self.excel_search_input_tail:
                cell.setVisible(visible)
        self.discovery_row.setVisible(visible and not self.search_input.text().strip())

    def _reset_search(self, *, chart=None):
        self._finish_search_request(self.search_generation)
        self._active_chart = chart
        self._sync_discovery_controls()
        self.search_generation += 1
        self._search_manual_retry_page = None
        self.search_keyword = None
        self._search_request_keyword = None
        self._search_result_keyword = None
        self._remaining_search_keywords.clear()
        self._search_attempt_error = None
        self.search_has_more = False
        self.next_search_page = 1
        self._clear_search_results()
        self.music_charts.setVisible(chart == "music")
        self.results.setVisible(chart != "music")
        self.search_status.setVisible(chart != "music")
        return self.search_generation

    def _open_platform_charts(self, platform):
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        self._reset_search(chart="music")
        self.music_charts.load(platform)

    def _open_music_chart(self):
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        generation = self._reset_search(chart="bilibili")
        self._set_chart_status("正在加载 Bilibili 全站音乐榜…")
        worker = Worker(fetch_music_chart)
        worker.signals.succeeded.connect(lambda result: self._show_music_chart(generation, result))
        worker.signals.failed.connect(lambda _: self._show_music_chart(generation, None))
        self._start_worker(worker)

    def _set_chart_status(self, text):
        self.search_status.setText(text)
        self.search_status.show()

    def _show_music_chart(self, generation, result):
        if generation != self.search_generation:
            return
        if result is None:
            self._set_chart_status('音乐榜加载失败，<a href="retry-chart">重新加载</a>')
            return
        period, entries = result
        self._append_search_results([entry.track for entry in entries], 0, chart=entries)
        self._set_chart_status(f"<b>Bilibili 全站音乐榜</b> · 第 {period} 期 · {len(entries)} 首")
        self.results.scrollToTop()

    def search(self):
        if self.search_loading:
            return
        self.search_history_popup.hide()
        self._dismiss_search_suggestions()
        keyword = self.search_input.text().strip()
        if not keyword:
            self.search_status.setText("请先输入关键词或 B 站视频链接。")
            return
        if self._search_manual_retry_page is not None and keyword == self.search_keyword:
            self._retry_search_page()
            return
        generation = self._reset_search()
        if is_video_link(keyword):
            self.search_status.setText("正在读取视频信息…")
            worker = Worker(fetch_video_from_url, keyword)
            worker.signals.succeeded.connect(lambda track: self._video_url_loaded(track, generation))
            worker.signals.failed.connect(lambda message: self._video_url_failed(message, generation))
            self._start_search_request(worker, generation)
            return
        self.store.record_search(keyword)
        self.search_history_model.setStringList(self.store.list_search_history())
        self.search_keyword = keyword
        self.search_has_more = True
        self._remaining_search_keywords = list(search_keyword_candidates(keyword)[1:])
        self.search_status.setText("正在搜索 B 站公开视频…")
        self._start_keyword_search(keyword, page=1)

    def _start_keyword_search(self, keyword: str, page: int):
        generation = self.search_generation
        self._search_request_keyword = keyword
        worker = Worker(search_videos, keyword, page=page)
        worker.signals.succeeded.connect(
            lambda tracks: self._search_page_succeeded(tracks, page, generation, keyword)
        )
        worker.signals.failed.connect(
            lambda message: self._search_page_failed(message, page, generation)
        )
        self._start_search_request(worker, generation)

    def _retry_search_page(self):
        page = self._search_manual_retry_page
        if page is None or self.search_loading:
            return
        keyword = self._search_request_keyword if page == 1 else self._search_result_keyword
        if keyword is not None:
            self.search_status.setText(f"正在重试第 {page} 页搜索…")
            self._start_keyword_search(keyword, page=page)

    def _try_next_search_keyword(self) -> bool:
        if not self._remaining_search_keywords:
            return False
        self.search_status.setText("正在尝试其他关键词写法…")
        self._start_keyword_search(self._remaining_search_keywords.pop(0), page=1)
        return True

    def _clear_search_results(self):
        self._result_epoch += 1
        # Drop queued covers and metadata for rows that are no longer shown.
        for worker in list(self._workers):
            if hasattr(worker, "result_epoch"):
                if (self._pending_result_playback_item is not None
                        and getattr(worker, "result_item", None) is self._pending_result_playback_item):
                    continue
                pool = getattr(worker, "task_pool", None)
                if pool is not None and pool.tryTake(worker):
                    self._workers.discard(worker)
                    if worker.function is fetch_video_pages:
                        self._video_page_requests.pop(worker.args[0].bvid, None)
        self._clear_result_rows(self.results)
        self.search_status.show()
        self.search_result_bvids.clear()

    def _clear_result_rows(self, listing):
        listing.cover_epoch += 1
        listing.cover_labels.clear()
        listing.cover_requests.clear()
        ids = set()
        for index in range(listing.count()):
            item = listing.item(index)
            item_id = id(item)
            ids.add(item_id)
            if item_id in self.search_result_row_items:
                bvid = item.data(Qt.ItemDataRole.UserRole).bvid
                rows = self._result_rows_by_video[bvid]
                rows.discard(item_id)
                if not rows:
                    del self._result_rows_by_video[bvid]
        if self.pending_search_result_click is not None and id(self.pending_search_result_click) in ids:
            self.search_result_click_timer.stop()
            self.pending_search_result_click = None
        for rows in (
            self.search_result_row_items, self.search_result_play_indicators,
            self.search_result_collection_badges, self.search_result_containers,
            self.search_result_page_panels, self.search_result_page_lists, self.search_result_pages,
        ):
            for item_id in ids:
                rows.pop(item_id, None)
        self.search_result_pages_pending.difference_update(ids)
        self.search_result_pages_active.difference_update(ids)
        self._expand_after_prefetch.difference_update(ids)
        self._search_page_prefetch_failures.difference_update(ids)
        listing.clear()

    def _video_url_loaded(self, track: Track, generation: int):
        self._finish_search_request(generation)
        if generation != self.search_generation:
            return
        self.add_to_library(track, from_url=True)

    def _video_url_failed(self, message: str, generation: int):
        self._finish_search_request(generation)
        if generation != self.search_generation:
            return
        logging.getLogger("echoplay.search").warning(
            "Could not validate or add video URL: %s", message
        )
        self.search_status.setText("网址错误请检查")
        QMessageBox.warning(self, "网址错误", "网址错误请检查")

    def _search_page_succeeded(
        self, tracks: list[Track], page: int, generation: int, keyword: str
    ):
        if generation != self.search_generation:
            self._finish_search_request(generation)
            return
        self._search_manual_retry_page = None
        has_more = getattr(tracks, "has_more", None)
        if page == 1:
            if not tracks and not has_more and self._try_next_search_keyword():
                return
            self._remaining_search_keywords.clear()
            self._search_result_keyword = keyword if tracks or has_more else None
        new_tracks = {}
        for track in tracks:
            if track.bvid not in self.search_result_bvids:
                new_tracks.setdefault(track.bvid, track)
        added_tracks = list(new_tracks.values())
        try:
            self._append_search_results(added_tracks, page)
            self.search_result_bvids.update(new_tracks)
            self.next_search_page = page + 1
            self.search_has_more = bool(added_tracks) if has_more is None else has_more
        finally:
            self._finish_search_request(generation)
        logging.getLogger("echoplay.search").info(
            "Search page %d returned %d result(s), added %d",
            page, len(tracks), len(added_tracks),
        )
        count = len(self.search_result_bvids)
        if self.search_has_more:
            total = getattr(tracks, "total", None)
            estimate = f"（B 站约 {total} 条）" if total is not None and total >= count else ""
            self.search_status.setText(
                f'已加载 {count} 条结果{estimate}。'
            )
            if not added_tracks:
                self.search_status.show()
        elif page == 1:
            self.search_status.setText(f"找到 {count} 条结果。")
            if not tracks:
                if self._search_attempt_error is None:
                    self.search_status.setText("找到 0 条结果。可尝试歌曲名、歌手名或 BV 号。")
                else:
                    message = f"部分搜索请求失败：{self._search_attempt_error}"
                    self._show_search_failure(message, page)
        else:
            self.search_status.setText(
                f"已加载全部结果，共 {count} 条。"
            )

    def _search_page_failed(self, message: str, page: int, generation: int):
        if generation != self.search_generation:
            self._finish_search_request(generation)
            return
        pause_search = message in SEARCH_PAUSE_MESSAGES
        logging.getLogger("echoplay.search").error(
            "Search page %d failed: %s", page, message
        )
        if page == 1 and not pause_search:
            self._search_attempt_error = message
            if self._try_next_search_keyword():
                return
        self._finish_search_request(generation)
        if page == 1:
            self.search_has_more = False
        self._show_search_failure(message, page, pause_search=pause_search)

    def _show_search_failure(self, message: str, page: int, *, pause_search: bool = False):
        self._search_manual_retry_page = page
        text = escape(message) if page == 1 else f"第 {page} 页 · {escape(message)}"
        retry = "重新尝试" if page == 1 else "重试本页"
        text += f' <a href="retry-search-page">{retry}</a>'
        if pause_search:
            text += ' · <a href="bilibili-search">前往 B 站搜索</a>'
        self.search_status.setText(text)
        self.search_status.show()

    def _activate_search_status_link(self, link: str):
        if link == "retry-chart":
            self._open_music_chart()
        elif link == "bilibili-search":
            self._open_bilibili_search()
        elif link == "retry-search-page":
            self._retry_search_page()
        elif link == "load-search-page":
            self._load_next_search_page()

    def _open_bilibili_search(self):
        page = self._search_manual_retry_page
        if page is None:
            return
        keyword = self.search_keyword if page == 1 else self._search_result_keyword
        if keyword is None:
            return
        query = urlencode({"keyword": keyword})
        if not QDesktopServices.openUrl(QUrl(f"{SEARCH_PAGE_URL}?{query}")):
            self._show_search_failure("未能打开浏览器。", page, pause_search=True)

    def _maybe_load_next_search_page(self, value: int):
        if self._near_result_list_end(self.results, value):
            self._load_next_search_page()

    @staticmethod
    def _near_result_list_end(listing, value: int, lookahead: int = 0) -> bool:
        maximum = listing.verticalScrollBar().maximum()
        return maximum > 0 and maximum - value <= lookahead

    def _load_next_search_page(self):
        keyword = self._search_result_keyword
        if (
            keyword is None
            or not self.search_has_more
            or self.search_loading
            or self._search_manual_retry_page is not None
        ):
            return
        page = self.next_search_page
        self.search_status.setText(f"正在加载第 {page} 页搜索结果…")
        self._start_keyword_search(keyword, page)

    def _append_search_marker(self, text: str):
        marker = QListWidgetItem(text)
        marker.setFlags(Qt.ItemFlag.NoItemFlags)
        marker.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        marker.setSizeHint(QSize(0, ExcelSheetStack.cell_height))
        self.results.addItem(marker)

    def _append_search_results(self, tracks, page: int, *, history: bool = False,
                               creator: bool = False, favorites: bool = False, chart=None):
        excel = self.skin == "excel"
        border = self._theme_colors()["border"]
        if favorites:
            listing, excel_view = self.favorite_results, self.library_excel_view
        elif creator:
            listing, excel_view = self.creator_results, self.creator_tab
        elif history:
            listing, excel_view = self.history_results, self.excel_history_view
        else:
            listing, excel_view = self.results, self.excel_search_view
        if tracks and page and listing is self.results:
            self.discovery_row.hide()
            self._append_search_marker(f"— 第 {page} 页 —")
        saved_ids = self.store.saved_playlist_ids(track.bvid for track in tracks)
        add_options = {"from_history": True} if history else {}
        known_collections = {
            track.bvid for track in tracks
            if not track.is_standalone and (track.page_number > 1 or (track.page_count or 0) > 1)
        } if history or favorites else set()
        row_size = QSize(0, 2 * ExcelSheetStack.cell_height if excel else 80)
        for index, track in enumerate(tracks):
            item = QListWidgetItem()
            item.setSizeHint(row_size)
            item.setData(Qt.ItemDataRole.UserRole, track)
            listing.addItem(item)

            container = SearchResultContainer(row_divider=favorites)
            container.setObjectName("searchResultContainer")
            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            container_layout.setSpacing(0 if excel else 6)
            row = SearchResultRow(container, show_add_button=not favorites)
            row.setObjectName("searchResultRow")
            row_layout = QHBoxLayout(row)
            indicator = QFrame()
            indicator.setFixedSize(3, 42)
            indicator.setStyleSheet("background-color: transparent;")
            self.search_result_play_indicators[id(item)] = indicator
            cover = QLabel("加载封面")
            cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cover.setObjectName("coverPlaceholder")
            labels = listing.cover_labels.setdefault(track.bvid, [])
            labels.append(cover)
            info_layout = QVBoxLayout()
            title_row = QHBoxLayout()
            title = QLabel(track.title)
            if chart:
                entry = chart[index]
                title.setTextFormat(Qt.TextFormat.PlainText)
                title.setText(f"{entry.rank:02d}   {entry.song}  ·  {track.artist or track.author}")
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            collection_badge = self._make_collection_badge(row)
            pages = self._cached_video_pages(track.bvid)
            if pages is not None and not track.is_standalone:
                self.search_result_pages[id(item)] = pages
            has_collection = not track.is_standalone and (
                len(pages) > 1 if pages is not None else track.bvid in known_collections
                or track.bvid in self.library_collection_bvids
                or (track.page_count or 0) > 1
            )
            collection_badge.setProperty("hasPages", has_collection)
            self.search_result_collection_badges[id(item)] = collection_badge
            title_row.addWidget(title, 1)
            title_row.addWidget(
                collection_badge, 0, Qt.AlignmentFlag.AlignVCenter
            )
            info_layout.addLayout(title_row)
            metadata_layout = QHBoxLayout()
            metadata_layout.setSpacing(6)
            if track.is_local:
                artist = QLabel(track.display_artist)
                artist.setObjectName("mutedText")
                metadata_layout.addWidget(artist)
            else:
                uploader = QPushButton(track.author or "UP")
                uploader.setObjectName("videoUploaderLink")
                uploader.setMaximumWidth(180)
                uploader.setCursor(Qt.CursorShape.PointingHandCursor)
                uploader.setToolTip(f"打开 {track.author} 的 B 站主页" if track.author else "打开上传者的 B 站主页")
                uploader.setAccessibleName(uploader.toolTip())
                uploader.clicked.connect(lambda _checked=False, track=track: self._open_video_uploader(track))
                uploader.installEventFilter(self.button_pointer_state)
                metadata_layout.addWidget(uploader, 0, Qt.AlignmentFlag.AlignVCenter)
            separator = "·  " if not track.is_local or track.display_artist else ""
            metadata = QLabel(f"{separator}{track.duration}" if track.duration else "")
            metadata.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            metadata.setObjectName("mutedText")
            metadata_layout.addWidget(metadata)
            if chart:
                heat = QLabel(f"·  热度 {entry.heat:,}")
                heat.setObjectName("mutedText")
                heat.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                metadata_layout.addWidget(heat)
            if creator and track.published_at is not None:
                date = datetime.fromtimestamp(track.published_at, _BILIBILI_TIMEZONE).date().isoformat()
                publication = QLabel(f"·  {date}")
                publication.setObjectName("videoPublishedDate")
                publication.setToolTip(f"发布于 {date}")
                publication.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                metadata_layout.addWidget(publication)
            metadata_layout.addStretch()
            info_layout.addLayout(metadata_layout)
            add_button = AddToLibraryButton("+")
            add_button.installEventFilter(self.button_pointer_state)
            add_button.set_in_library(self._result_is_saved(track, saved_ids, has_collection, pages))
            add_button.clicked.connect(
                lambda _checked=False, item=track: self.add_to_library(item, **add_options)
            )
            row_layout.addWidget(indicator)
            row_layout.addWidget(cover)
            row_layout.addLayout(info_layout, 1)
            row_layout.addWidget(add_button)
            row.setProperty("searchResultItem", id(item))
            self.search_result_row_items[id(item)] = item
            self._result_rows_by_video[track.bvid].add(id(item))
            page_panel = SearchResultDetails(container)
            page_panel.hide()
            container_layout.addWidget(row)
            container_layout.addWidget(page_panel)
            row.bind_controls(excel_view, cover, title, metadata,
                              collection_badge, indicator, add_button, page_panel, metadata_layout)
            container.set_excel(excel, border)
            self.search_result_containers[id(item)] = container
            self.search_result_page_panels[id(item)] = page_panel
            row.installEventFilter(self)
            row.installEventFilter(self.result_row_pointer_state)
            row.setMouseTracking(True)
            for child in row.findChildren(QWidget):
                child.installEventFilter(self)
                child.setMouseTracking(True)
            listing.setItemWidget(item, container)
            self._update_search_result_item_size(item)

            if not track.cover_url:
                cover.setText("\u6682\u65e0\u5c01\u9762")
            elif len(labels) > 1 and track.bvid in listing.cover_requests:
                source = labels[0]
                if hasattr(source, "source_pixmap"):
                    cover.source_pixmap = source.source_pixmap
                    cover.setPixmap(source.pixmap())
                else:
                    cover.setText(source.text())
        self._load_visible_covers(listing)
        if listing is self.results:
            self.search_status.setVisible(not excel or not listing.count())
        listing.viewport().update()
        self._update_library_playing_indicator()
        self._search_page_prefetch_timer.start()

    @staticmethod
    def _make_collection_badge(parent: QWidget) -> QLabel:
        badge = QLabel("合集", parent)
        badge.hide()
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setObjectName("collectionBadge")
        return badge

    def _load_visible_covers(self, listing):
        # Start one worker batch before first layout. Scroll and resize load the rest.
        viewport = listing.viewport()
        visible = listing.isVisible() and not self.isMinimized()
        first = max(0, listing.indexAt(QPoint(1, 0)).row()) if visible else 0
        stop = listing.count() if visible else min(listing.count(), self.cover_pool.maxThreadCount())
        epoch = listing.cover_epoch
        for row in range(first, stop):
            item = listing.item(row)
            if visible and listing.visualItemRect(item).top() >= viewport.height() + 160:
                break
            track = item.data(Qt.ItemDataRole.UserRole)
            if not track or not track.cover_url or track.bvid in listing.cover_requests:
                continue
            listing.cover_requests.add(track.bvid)
            data = cached_cover(track.cover_url)
            if data is not None:
                self._cover_loaded((track.bvid, data), epoch, listing)
            else:
                worker = Worker(fetch_cover, track)
                worker.signals.succeeded.connect(lambda result: self._cover_loaded(result, epoch, listing))
                self._start_worker(worker, independent_cover=listing is not self.results)

    def _cover_loaded(self, result: tuple[str, bytes], epoch, listing):
        if epoch != listing.cover_epoch:
            return
        bvid, image_data = result
        covers = listing.cover_labels.get(bvid, [])
        if not covers:
            return
        image = QImage()
        if image_data:
            source = QBuffer()
            source.setData(image_data)
            source.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(source)
            maximum = SearchResultRow.cover_sizes[0]
            size = reader.size()
            if size.width() > maximum.width() or size.height() > maximum.height():
                reader.setScaledSize(size.scaled(maximum, Qt.AspectRatioMode.KeepAspectRatio).expandedTo(QSize(1, 1)))
            image = reader.read()
            if image.width() > maximum.width() or image.height() > maximum.height():
                image = image.scaled(maximum, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
        if image.isNull():
            for cover in covers:
                cover.setText("\u5c01\u9762\u52a0\u8f7d\u5931\u8d25")
            return
        pixmap = QPixmap.fromImage(image)
        scaled_covers = {}
        for cover in covers:
            size = (cover.width(), cover.height())
            if size not in scaled_covers:
                scaled_covers[size] = pixmap.scaled(
                    cover.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
            cover.setText("")
            cover.source_pixmap = pixmap
            cover.setPixmap(scaled_covers[size])

    def _schedule_library_covers(self, delay_ms: int = 60):
        timer = self._library_cover_timer
        if not timer.isActive() or timer.remainingTime() > delay_ms:
            timer.start(delay_ms)

    def _load_visible_library_covers(self):
        if self.skin == "excel" or not self.isVisible():
            return
        listing = self.library_items
        active = self.current_track if self.active_play_id or self.pending_play_id else None
        active_scope = (self._library_view_scope() if self._playback_follows_library_view()
                        else self._playback_library_scope)
        tracks = [(active, isinstance(active_scope, _FavoritesScope))] if active is not None else []
        if listing.isVisible():
            viewport = listing.viewport()
            first = listing.indexAt(QPoint(1, 0)).row()
            for index in range(max(0, first), listing.count()):
                item = listing.item(index)
                rect = listing.visualItemRect(item)
                if rect.top() >= viewport.height():
                    break
                if rect.bottom() >= 0:
                    tracks.append((item.data(Qt.ItemDataRole.UserRole), self._viewing_favorites))
        now = monotonic()
        next_retry = None
        for track, favorites in tracks:
            if len(self._library_cover_pending) >= 4:
                break
            bvid = track.bvid
            if (not track.cover_url and not _BVID_PATTERN.fullmatch(bvid)):
                continue
            if bvid in self._library_cover_pending or listing.cover_pixmap(bvid):
                continue
            retry_after = self._library_cover_retry_after.get(bvid, 0)
            if retry_after > now:
                next_retry = retry_after if next_retry is None else min(next_retry, retry_after)
                continue
            self._library_cover_pending.add(bvid)
            worker = Worker(self._fetch_library_cover, track, favorites=True) if favorites else Worker(
                self._fetch_library_cover, track,
            )
            worker.signals.succeeded.connect(
                lambda image, bvid=bvid: self._finish_library_cover(bvid, image),
                Qt.ConnectionType.QueuedConnection,
            )
            worker.signals.failed.connect(
                lambda _message, bvid=bvid: self._finish_library_cover(bvid, QImage()),
                Qt.ConnectionType.QueuedConnection,
            )
            self._start_worker(worker)
        if next_retry is not None:
            self._schedule_library_covers(max(1, ceil((next_retry - now) * 1000)))
        self._update_playback_cover()

    def _fetch_library_cover(self, track: Track, *, favorites: bool = False) -> QImage:
        image = self._read_library_cover(track, favorites=favorites)
        if image.isNull():
            return image
        size = ExcelLibraryListWidget.cover_size
        thumbnail = image.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                 Qt.TransformationMode.SmoothTransformation)
        return thumbnail.copy((thumbnail.width() - size) // 2, (thumbnail.height() - size) // 2, size, size)

    def _read_library_cover(self, track: Track, *, favorites: bool = False) -> QImage:
        url = track.cover_url
        if url:
            image = QImage.fromData(fetch_cover(track)[1])
            if not image.isNull():
                return image

        stored_track = self.store.get_favorite(track) if favorites else self.store.get_track(track)
        if stored_track is not None and stored_track.cover_url and stored_track.cover_url != url:
            track = stored_track
            url = track.cover_url
            image = QImage.fromData(fetch_cover(track)[1])
            if not image.isNull():
                return image

        if _BVID_PATTERN.fullmatch(track.bvid):
            try:
                video = fetch_video_from_url(f"https://www.bilibili.com/video/{track.bvid}")
                if video.bvid == track.bvid and video.cover_url:
                    url = video.cover_url
            except (BilibiliError, ValueError):
                pass
        if not url:
            return QImage()

        _, data = fetch_cover(replace(track, cover_url=url), refresh=True)
        image = QImage.fromData(data)
        if not favorites and not image.isNull() and url != track.cover_url:
            try:
                self.store.update_cover_url(track.bvid, track.cover_url, url)
            except sqlite3.Error:
                logging.getLogger("echoplay.library").exception(
                    "Could not save the updated cover URL for %s", track.bvid
                )
        return image

    def _finish_library_cover(self, bvid: str, image: QImage):
        self._library_cover_pending.discard(bvid)
        if image.isNull():
            self._library_cover_retry_after[bvid] = monotonic() + _LIBRARY_COVER_RETRY_SECONDS
        else:
            self._library_cover_retry_after.pop(bvid, None)
            self.library_items.cache_cover(bvid, QPixmap.fromImage(image))
            if self.library_items.isVisible():
                self.library_items.viewport().update()
            if self.current_track is not None and self.current_track.bvid == bvid:
                self._update_playback_cover()
        self._schedule_library_covers()

    def _update_playback_cover(self):
        active = self.current_track if self.active_play_id or self.pending_play_id else None
        image = self.library_items.cover_pixmap(active.bvid) if active else None
        if image:
            ratio = self.playback_cover.devicePixelRatioF()
            width = round(self.playback_cover.width() * ratio)
            key = (image.cacheKey(), width, ratio)
            if key == self._playback_cover_key:
                return
            icon = image.scaled(width, width, Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            icon.setDevicePixelRatio(ratio)
            self.playback_cover.setPixmap(icon)
            self._playback_cover_key = key
        elif self._playback_cover_key is not None:
            self.playback_cover.setText("♪")
            self._playback_cover_key = None

    def play_search_result(self, item: QListWidgetItem):
        if item.listWidget() is self.favorite_results:
            self.play_library_track(item)
        else:
            self._play_search_page(item, item)

    def _play_result_track(self, track: Track, item: QListWidgetItem | None, *, favorite=None):
        pages = self.search_result_pages.get(id(item)) if item is not None else self._cached_video_pages(track.bvid)
        tracks = self._result_playlist(track, pages or [])
        track = next((part for part in tracks if part.page_number == track.page_number), tracks[0])
        if item is not None and item.listWidget() is self.favorite_results:
            favorite = item.data(Qt.ItemDataRole.UserRole)
        self._request_play_track(track, record_history=True, result_tracks=tracks, favorite=favorite)
        if pages is not None or track.is_standalone:
            return
        if item is None:
            self._pending_result_playback_item = track
            self._request_video_pages(track, lambda parts: self._complete_result_playback_pages(track, parts),
                                      lambda _: self._complete_result_playback_pages(track, []))
            return
        self._pending_result_playback_item = item
        if id(item) not in self.search_result_pages_pending:
            self._start_search_page_prefetch(item)

    @staticmethod
    def _result_playlist(track: Track, pages: list[Track]) -> tuple[Track, ...]:
        if (len(pages) <= 1 or track.is_standalone
                or not any(part.page_number == track.page_number for part in pages)):
            return (track,)
        return tuple(sorted(pages, key=lambda part: part.page_number))

    def _complete_result_playback_pages(self, item: QListWidgetItem | Track, pages: list[Track]):
        if self._pending_result_playback_item is not item:
            return
        self._pending_result_playback_item = None
        if self.current_track is None:
            return
        tracks = self._result_playlist(self.current_track, pages)
        if len(tracks) > 1:
            self._playback_result_tracks = tracks
            self._playback_queue_tail = None
            self._load_playback_playlist()
            current_index = self._current_playlist_index()
            if current_index >= 0:
                self.current_track = self.playlist[current_index]
                self._set_playback_track_info(self.current_track)
            self._update_track_navigation()
        if self.active_play_id is not None:
            if self.media_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                self._next_playlist_track(automatic=True)
            else:
                self._schedule_next_audio_prefetch()

    def _prefetch_search_result_pages(self):
        slots = self.metadata_pool.maxThreadCount() - len(self.search_result_pages_active)
        if self.isMinimized():
            return
        page = self.page_stack.currentWidget()
        if page is self.search_tab:
            listing = self.results
        elif page is self.history_tab:
            listing = self.history_results
        elif page is self.creator_tab:
            listing = self.creator_results
        elif page is self.library_tab and self._viewing_favorites:
            listing = self.favorite_results
        else:
            return
        if not listing.isVisible():
            return
        self._load_visible_covers(listing)
        if self.search_loading or slots <= 0 or (listing is self.results and self._search_manual_retry_page is not None):
            return
        viewport = listing.viewport().rect()
        first = max(0, listing.indexAt(QPoint(viewport.center().x(), viewport.top())).row())
        active_videos = {
            self.search_result_row_items[item_id].data(Qt.ItemDataRole.UserRole).bvid
            for item_id in self.search_result_pages_active if item_id in self.search_result_row_items
        }
        for index in range(first, listing.count()):
            item = listing.item(index)
            bounds = listing.visualItemRect(item)
            if bounds.top() > viewport.bottom():
                return
            item_id = id(item)
            if (not viewport.intersects(bounds) or item_id not in self.search_result_page_panels
                    or item_id in self.search_result_pages_pending or item_id in self.search_result_pages
                    or item_id in self._search_page_prefetch_failures):
                continue
            track = item.data(Qt.ItemDataRole.UserRole)
            if track.is_standalone or track.bvid in active_videos:
                continue
            if listing is self.favorite_results and track.page_count is not None:
                continue
            self._start_search_page_prefetch(item)
            active_videos.add(track.bvid)
            slots -= 1
            if slots == 0:
                return

    def _cached_video_pages(self, bvid):
        pages = self._video_pages_cache.get(bvid)
        if pages is not None:
            self._video_pages_cache.move_to_end(bvid)
        return pages

    def _open_video_uploader(self, track: Track):
        if track.is_local:
            return
        pages = self._cached_video_pages(track.bvid)
        uploader_id = track.uploader_id or (pages[0].uploader_id if pages else None)
        if uploader_id:
            self._uploader_open_request = None
            published_at = track.published_at or (pages[0].published_at if pages else None)
            self._show_uploader_homepage(replace(track, uploader_id=uploader_id, published_at=published_at))
            return
        if track.bvid in self._pending_uploader_profiles:
            return
        self._pending_uploader_profiles.add(track.bvid)
        request = self._uploader_open_request = object()

        def resolved(pages):
            self._pending_uploader_profiles.discard(track.bvid)
            if not self.isVisible():
                return
            self._remember_video_pages(pages)
            if request is not self._uploader_open_request:
                return
            if pages and pages[0].uploader_id:
                self._show_uploader_homepage(replace(
                    track, author=pages[0].author or track.author, uploader_id=pages[0].uploader_id,
                    published_at=track.published_at or pages[0].published_at,
                ))
            else:
                self._notify_library_change("B 站未返回上传者信息。")

        def failed(_message):
            self._pending_uploader_profiles.discard(track.bvid)
            if self.isVisible() and request is self._uploader_open_request:
                self._notify_library_change("无法读取上传者信息，请稍后重试。")

        self._request_video_pages(track, resolved, failed)

    def _show_uploader_homepage(self, track: Track):
        if track.uploader_id is not None:
            self._open_creator_profile(CreatorSubscription(track.uploader_id, track.author), track)

    def _open_creator_profile(self, creator: CreatorSubscription, source: Track | None = None):
        if self.page_stack.currentWidget() is self.creator_tab and self._creator_id == creator.uploader_id:
            return
        self._creator_id = creator.uploader_id
        self._creator_opened_at = int(time())
        self._creator_avatar_url = creator.avatar_url
        self._creator_followers_count = creator.followers
        self._creator_source = source
        self._creator_keyword = ""
        self.creator_search_input.clear()
        self._creator_author = creator.name
        self._creator_public = not self.bilibili_cookies and bool(creator.name)
        self.creator_name.setText(creator.name or f"UP {creator.uploader_id}")
        self.creator_avatar.setText((creator.name or "UP")[:1])
        self.creator_followers.setVisible(creator.followers is not None)
        if creator.followers is not None:
            self.creator_followers.setText(f"{creator.followers:,} 粉丝")
        self.creator_subscribe_button.setChecked(self.store.is_creator_subscribed(creator.uploader_id))
        self._refresh_subscription_button()
        self._creator_order = "pubdate"
        self.creator_order.setText("最新发布 ▾")
        self.page_stack.setCurrentWidget(self.creator_tab)
        self._refresh_creator_videos()
        worker = Worker(fetch_creator_profile, creator.uploader_id)
        worker.signals.succeeded.connect(
            lambda profile: self._creator_profile_loaded(creator.uploader_id, profile)
        )
        self._start_worker(worker)

    def _creator_profile_loaded(self, uploader_id, profile):
        if not self.isVisible() or self._creator_id != uploader_id:
            return
        name, avatar, followers = profile
        if name:
            author_changed = self._creator_author != name
            self._creator_author = name
            self.creator_name.setText(name)
            self.creator_avatar.setText(name[:1])
            if author_changed and self._creator_public and self.page_stack.currentWidget() is self.creator_tab:
                self._refresh_creator_videos()
        if followers is not None:
            self._creator_followers_count = followers
            self.creator_followers.setText(f"{followers:,} 粉丝")
            self.creator_followers.show()
        if avatar:
            self._creator_avatar_url = avatar
        if self.creator_subscribe_button.isChecked():
            self.store.update_creator_subscription(self._current_creator_subscription())
            if self.page_stack.currentWidget() is self.subscriptions_tab:
                self._refresh_subscriptions()
        if avatar:
            worker = Worker(fetch_account_avatar, avatar)
            worker.signals.succeeded.connect(lambda data: self._creator_avatar_loaded(uploader_id, data, avatar))
            self._start_worker(worker)

    def _creator_avatar_loaded(self, uploader_id, data, url):
        self._subscription_avatar_loaded(url, data)
        if self.isVisible() and self._creator_id == uploader_id and self._creator_avatar_url == url:
            avatar = self._avatar_pixmap(data, self.creator_avatar.size())
            if not avatar.isNull():
                self.creator_avatar.setPixmap(avatar)

    def _refresh_subscription_button(self):
        checked = self.creator_subscribe_button.isChecked()
        self.creator_subscribe_button.setText("已订阅" if checked else "订阅")
        color = self._theme_colors()["accent" if checked else "foreground"]
        self.creator_subscribe_button.setIcon(_make_control_icon("check" if checked else "bookmark", QColor(color)))
        self.creator_subscribe_button.setAccessibleName("取消订阅该 UP" if checked else "订阅该 UP")

    def _toggle_creator_subscription(self, checked: bool):
        if not self._set_creator_subscription(self._current_creator_subscription(), checked):
            self.creator_subscribe_button.setChecked(not checked)
            self._refresh_subscription_button()

    def _set_creator_subscription(self, creator: CreatorSubscription, checked: bool) -> bool:
        try:
            self.store.set_creator_subscription(creator, checked)
        except sqlite3.Error:
            self._notify_library_change("未能更新订阅，请重试。")
            return False
        if self._creator_id == creator.uploader_id:
            self.creator_subscribe_button.setChecked(checked)
            self._refresh_subscription_button()
        self._refresh_subscriptions()
        if checked:
            self._schedule_subscription_check()
        return True

    def _current_creator_subscription(self) -> CreatorSubscription:
        return CreatorSubscription(
            self._creator_id, self.creator_name.text(), self._creator_avatar_url,
            self._creator_followers_count,
        )

    def _show_creator_sort_menu(self):
        menu = QMenu(self.creator_order)
        for order, text in (("pubdate", "最新发布"), ("click", "最多播放")):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(self._creator_order == order)
            action.triggered.connect(lambda _checked=False, value=order: self._set_creator_order(value))
        menu.exec(self.creator_order.mapToGlobal(self.creator_order.rect().bottomLeft()))

    def _set_creator_order(self, order: str):
        if self._creator_order == order:
            return
        self._creator_order = order
        self.creator_order.setText("最多播放 ▾" if order == "click" else "最新发布 ▾")
        self._refresh_creator_videos()

    def _open_creator_public_search(self):
        self._creator_public = not self._creator_public
        self._refresh_creator_videos()

    def _submit_creator_search(self):
        keyword = self.creator_search_input.text().strip()
        if keyword != self._creator_keyword:
            self._creator_keyword = keyword
            self._refresh_creator_videos()

    def _restore_creator_videos_if_search_cleared(self, text: str):
        if self._creator_keyword and not text.strip():
            self._submit_creator_search()

    def _refresh_creator_videos(self):
        self._creator_generation += 1
        self._creator_retry_timer.stop()
        self._creator_page = 1
        self._creator_loading = False
        self._creator_has_more = False
        self._creator_scroll_value = 0
        self._creator_total = None
        self._creator_seen.clear()
        self._clear_result_rows(self.creator_results)
        self.creator_order.setVisible(not self._creator_public)
        self.creator_public_search.setText("查看全部投稿" if self._creator_public else "搜索该 UP 的公开视频")
        self.creator_public_search.setVisible(self._creator_public)
        self._load_creator_videos()

    def _maybe_load_next_creator_page(self, value: int):
        moving_down = value > self._creator_scroll_value
        self._creator_scroll_value = value
        lookahead = self.creator_results.viewport().height() // 3
        if moving_down and self._near_result_list_end(self.creator_results, value, lookahead):
            self._load_next_creator_page()

    def _load_next_creator_page(self):
        if self.page_stack.currentWidget() is self.creator_tab and self._creator_has_more:
            self._load_creator_videos()

    def _retry_creator_page(self, link: str):
        if link == "retry":
            self._load_creator_videos()

    def _auto_retry_creator_page(self):
        if self.page_stack.currentWidget() is self.creator_tab:
            self._load_creator_videos(allow_auto_retry=False)

    def _load_creator_videos(self, *, allow_auto_retry: bool = True):
        if self._creator_loading or self._creator_retry_timer.isActive():
            return
        page = self._creator_page
        generation = self._creator_generation
        self._creator_loading = True
        request_options = {"keyword": self._creator_keyword} if self._creator_keyword else {}
        self.creator_status.setText(
            "正在搜索视频…" if self._creator_keyword
            else "正在加载公开视频…" if self._creator_public else "正在加载投稿…"
        )
        if self._creator_public:
            worker = Worker(search_creator_public_videos, self._creator_id, self._creator_author, page,
                            **request_options)
        else:
            worker = Worker(fetch_creator_videos, self._creator_id, page, self._creator_order,
                            self._creator_author, dict(self.bilibili_cookies), **request_options)
        worker.signals.succeeded.connect(lambda result: self._creator_videos_loaded(generation, page, result))
        worker.signals.failed.connect(
            lambda message: self._creator_videos_failed(generation, message, allow_auto_retry)
        )
        self._start_worker(worker)

    def _creator_videos_loaded(self, generation, page, results):
        if generation != self._creator_generation:
            return
        if (page == 1 and not self._creator_keyword and (results or not self._creator_public)
                and self.page_stack.currentWidget() is self.creator_tab
                and self.store.mark_subscription_updates_seen(self._creator_id, self._creator_opened_at)):
            self._subscription_counts = self.store.subscription_update_counts()
            self._render_subscription_badges()
        added = {}
        for track in results:
            if track.bvid not in self._creator_seen:
                added.setdefault(track.bvid, track)
        self._creator_seen.update(added)
        if added:
            self._append_search_results(added.values(), 0, creator=True)
        self._creator_page = page + 1
        if results.total is not None:
            self._creator_total = results.total
        self._creator_has_more = bool(results.has_more)
        self._creator_loading = False
        if self._creator_keyword:
            if not self._creator_seen:
                status = ("本页没有匹配的视频。可继续向下滚动查找。"
                          if self._creator_has_more else "没有找到匹配的视频。")
            elif self._creator_total is not None:
                status = f"搜索结果 · {self._creator_total:,} 个视频"
            else:
                status = f"搜索结果 · 已显示 {len(self._creator_seen)} 条"
        elif self._creator_public:
            status = f"公开视频搜索 · 已显示 {len(self._creator_seen)} 条"
        elif self._creator_total is not None:
            status = f"全部投稿 · {self._creator_total:,} 个视频"
        else:
            status = f"全部投稿 · 已显示 {len(self._creator_seen)} 条"
        self.creator_status.setText(status)
        self.creator_public_search.setVisible(self._creator_public)

    def _creator_videos_failed(self, generation, message, allow_auto_retry):
        if generation != self._creator_generation:
            return
        self._creator_has_more = False
        self._creator_loading = False
        if (allow_auto_retry and self.page_stack.currentWidget() is self.creator_tab
                and "未登录" not in message):
            if message in SEARCH_PAUSE_MESSAGES:
                delay = _CREATOR_RESTRICTION_RETRY_MS
                self.creator_status.setText(f"{escape(message)} {delay / 1000:g} 秒后自动重试…")
            else:
                delay = _CREATOR_RETRY_MS
                self.creator_status.setText("加载失败，正在自动重试…")
            self._creator_retry_timer.start(delay)
            return
        if self._creator_source and not self._creator_seen and not self._creator_public and not self._creator_keyword:
            self._creator_seen.add(self._creator_source.bvid)
            self._append_search_results([self._creator_source], 0, creator=True)
        self.creator_status.setText(
            f"未能加载{'公开视频' if self._creator_public else '全部投稿'}。{escape(message)} "
            '<a href="retry">重试</a>'
        )
        self.creator_public_search.setVisible(self._creator_public or bool(self._creator_author))

    def _remember_video_pages(self, pages):
        if not pages:
            return
        bvid = pages[0].bvid
        if self._playing_favorite and self._playing_favorite.bvid == bvid and not self._playing_favorite.is_standalone:
            self._playing_favorite = replace(self._playing_favorite, page_count=len(pages))
        if self._cached_video_pages(bvid) is pages:
            return
        self._video_pages_cache[bvid] = pages
        self._video_pages_cache.move_to_end(bvid)
        if len(self._video_pages_cache) > 128:
            self._video_pages_cache.popitem(last=False)
        saved_ids = None
        has_collection = len(pages) > 1
        favorite_count_changed = False
        for item_id in self._result_rows_by_video.get(bvid, ()):
            candidate = self.search_result_row_items[item_id]
            track = candidate.data(Qt.ItemDataRole.UserRole)
            if track.is_standalone:
                continue
            if candidate.listWidget() is self.favorite_results and track.page_count != len(pages):
                candidate.setData(Qt.ItemDataRole.UserRole, replace(track, page_count=len(pages)))
                favorite_count_changed = True
            if saved_ids is None:
                saved_ids = self.store.saved_playlist_ids(bvid)
            self.search_result_pages[item_id] = pages
            badge = self.search_result_collection_badges[item_id]
            badge.setProperty("hasPages", has_collection)
            badge.setVisible(has_collection)
            self._update_result_saved_button(item_id, track, saved_ids)
            self._complete_result_playback_pages(candidate, pages)
        if favorite_count_changed:
            try:
                self.store.update_favorite_page_count(bvid, len(pages))
            except sqlite3.Error:
                logging.getLogger("echoplay.library").exception("Could not save page count for favorite %s", bvid)
            else:
                self._invalidate_favorite_scopes()
                self._displayed_favorites = [
                    replace(track, page_count=len(pages)) if track.bvid == bvid and not track.is_standalone else track
                    for track in self._displayed_favorites or ()
                ]

    def _start_search_page_prefetch(self, item: QListWidgetItem):
        item_id = id(item)
        self.search_result_pages_pending.add(item_id)
        self.search_result_pages_active.add(item_id)
        self._request_video_pages(
            item.data(Qt.ItemDataRole.UserRole),
            lambda pages: self._search_result_pages_prefetched(item, pages),
            lambda message: self._search_result_pages_prefetch_failed(item, message),
            prefetch_item=item,
        )

    def _request_video_pages(self, track, loaded, failed, *, prefetch_item=None):
        bvid = track.bvid
        search_prefetch = prefetch_item is not None and prefetch_item.listWidget() is self.results
        pending = self._video_page_requests.get(bvid)
        if pending is not None:
            worker, listeners = pending
            listeners.append((loaded, failed))
            if not search_prefetch and hasattr(worker, "result_epoch"):
                del worker.result_epoch
            return

        worker = Worker(fetch_video_pages, track)
        listeners = [(loaded, failed)]
        self._video_page_requests[bvid] = worker, listeners
        if search_prefetch:
            worker.result_epoch = self._result_epoch
            worker.result_item = prefetch_item

        def deliver(value, failed_request=False):
            self._video_page_requests.pop(bvid, None)
            for on_loaded, on_failed in listeners:
                (on_failed if failed_request else on_loaded)(value)

        worker.signals.succeeded.connect(deliver)
        worker.signals.failed.connect(lambda message: deliver(message, failed_request=True))
        self._start_worker(worker)

    def _search_result_pages_prefetched(
        self, item: QListWidgetItem, pages: list[Track]
    ):
        item_id = id(item)
        self.search_result_pages_active.discard(item_id)
        self.search_result_pages_pending.discard(item_id)
        if item_id in self._expand_after_prefetch:
            self._expand_after_prefetch.discard(item_id)
            self._search_result_pages_loaded(item, pages)
        else:
            self._remember_video_pages(pages)
            self._complete_result_playback_pages(item, pages)
        self._search_page_prefetch_timer.start()
        self._update_library_playing_indicator()

    def _search_result_pages_prefetch_failed(
        self, item: QListWidgetItem, message: str
    ):
        item_id = id(item)
        self.search_result_pages_active.discard(item_id)
        self.search_result_pages_pending.discard(item_id)
        if item_id in self._expand_after_prefetch:
            self._expand_after_prefetch.discard(item_id)
            self._search_result_pages_failed(item, message)
            return
        self._complete_result_playback_pages(item, [])
        if item_id not in self.search_result_page_panels:
            return
        self._search_page_prefetch_failures.add(item_id)
        self._search_page_prefetch_timer.start()
        track = item.data(Qt.ItemDataRole.UserRole)
        logging.getLogger("echoplay.search").warning(
            "Could not prefetch pages for search result %s: %s",
            track.bvid,
            message,
        )

    def toggle_search_result_pages(self, item: QListWidgetItem):
        track = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track, Track) or track.is_standalone:
            return
        item_id = id(item)
        page_panel = self.search_result_page_panels.get(item_id)
        if page_panel is None:
            return
        pages = self.search_result_pages.get(item_id)
        if pages is not None:
            if len(pages) <= 1:
                return
            if not page_panel.isHidden():
                page_panel.hide()
                self._update_search_result_item_size(item)
                return
            page_panel.show()
            self._populate_search_result_pages(item, pages)
            return
        if item_id in self.search_result_pages_active:
            self._expand_after_prefetch.add(item_id)
            return
        if item_id in self.search_result_pages_pending or (
            item.listWidget() is self.favorite_results and track.page_count == 1
            and not self.search_result_collection_badges[item_id].property("hasPages")
        ):
            return
        self.search_result_pages_pending.add(item_id)
        self._request_video_pages(
            track,
            lambda pages, result_item=item: self._search_result_pages_loaded(
                result_item, pages
            ),
            lambda message, result_item=item: self._search_result_pages_failed(
                result_item, message
            ),
        )

    @staticmethod
    def _expanded_collection_height(container):
        """Measure visible details without relying on a hidden panel's cached hint."""
        layout = container.layout()
        if layout is None or layout.count() < 2:
            return 0
        row = layout.itemAt(0).widget()
        panel = layout.itemAt(1).widget()
        details = panel.findChild(QListWidget) if panel is not None else None
        if row is None or panel is None or panel.isHidden() or details is None:
            return 0
        margins = layout.contentsMargins()
        row_width = max(1, container.width() - margins.left() - margins.right())
        # A wrapped title's unconstrained hint can be far taller than the row
        # at its actual width. Counting it leaves empty space around details.
        row_height = (row.heightForWidth(row_width) if row.hasHeightForWidth()
                      else row.sizeHint().height())
        row_height = max(row.minimumSizeHint().height(), row_height)
        panel_margins = panel.layout().contentsMargins()
        return (row_height + details.height()
                + panel_margins.top() + panel_margins.bottom()
                + layout.spacing() + margins.top() + margins.bottom())

    def _update_search_result_item_size(self, item: QListWidgetItem):
        container = self.search_result_containers.get(id(item))
        if container is None:
            return
        layout = container.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        minimum_height = (
            2 * ExcelSheetStack.cell_height if self.skin == "excel" else 80
        )
        # QListWidget owns the row width. adjustSize() would shrink it to the
        # content's preferred width, even when the height hint stays unchanged.
        content_height = (
            layout.totalHeightForWidth(container.width())
            if layout is not None and layout.hasHeightForWidth()
            else container.sizeHint().height()
        )
        height = max(minimum_height, content_height)
        if self.skin != "excel":
            height = max(height, self._expanded_collection_height(container))
        if self.skin == "excel":
            height = 2 * ExcelSheetStack.cell_height
            panel = self.search_result_page_panels.get(id(item))
            details = self.search_result_page_lists.get(id(item))
            if panel is not None and not panel.isHidden() and details is not None:
                height += details.height()
        size = QSize(0, height)
        if item.sizeHint() != size:
            item.setSizeHint(size)

    def _search_result_pages_loaded(self, item: QListWidgetItem, pages: list[Track]):
        item_id = id(item)
        self.search_result_pages_pending.discard(item_id)
        self._remember_video_pages(pages)
        self._complete_result_playback_pages(item, pages)
        if item_id not in self.search_result_page_panels:
            return
        if len(pages) > 1:
            self.search_result_page_panels[item_id].show()
            self._populate_search_result_pages(item, pages)

    def _ensure_result_page_list(self, item: QListWidgetItem) -> ExcelDetailListWidget:
        item_id = id(item)
        page_list = self.search_result_page_lists.get(item_id)
        if page_list is not None:
            return page_list
        panel = self.search_result_page_panels[item_id]
        layout = QVBoxLayout(panel)
        page_list = ExcelDetailListWidget()
        page_list.setObjectName("searchResultPages")
        page_list.setProperty("resultItemId", item_id)
        page_list.verticalScrollBar().valueChanged.connect(lambda _: panel.update())
        page_list.setUniformItemSizes(True)
        page_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        page_list.setIconSize(QSize(16, 16))
        page_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        page_list.customContextMenuRequested.connect(
            lambda position: self.show_search_page_context_menu(page_list, position)
        )
        page_list.itemDoubleClicked.connect(lambda page_item: self._play_search_page(page_item, item))
        layout.addWidget(page_list)
        self.search_result_page_lists[item_id] = page_list
        excel = self.skin == "excel"
        page_list.set_grid_color(self._theme_colors()["border"])
        page_list.set_worksheet_scroll(excel)
        self.search_result_containers[item_id].layout().itemAt(0).widget()._sync_columns()
        return page_list

    def _populate_search_result_pages(self, item: QListWidgetItem, pages: list[Track]):
        item_id = id(item)
        panel = self.search_result_page_panels.get(item_id)
        if panel is None:
            return
        page_list = self._ensure_result_page_list(item)
        if page_list.rendered_pages is not pages:
            page_list.clear()
            for page in pages:
                page_item = QListWidgetItem(self.empty_page_icon, page.part_title or f"P{page.page_number}")
                page_item.setData(Qt.ItemDataRole.UserRole, page)
                page_list.addItem(page_item)
            page_list.rendered_pages = pages
            self._size_collection_page_list(page_list)
        else:
            page_list.setCurrentRow(-1)
            page_list.scrollToTop()
        self._update_library_playing_indicator()
        if not panel.isHidden():
            self._update_search_result_item_size(item)

    def _size_collection_page_list(self, page_list):
        page_list.ensurePolished()
        page_list.viewport().ensurePolished()
        page_list.doItemsLayout()
        excel = self.skin == "excel"
        row_height = 28 if excel else 32
        for index in range(page_list.count()):
            page_list.item(index).setSizeHint(QSize(0, row_height))
        count = page_list.count()
        page_list.setFixedHeight(
            min(224, max(28, 28 * count)) if excel
            else min(240, max(48, (row_height + 1) * count + 4))
        )
        page_list.set_worksheet_scroll(excel)

    def _play_search_page(self, item: QListWidgetItem, result_item: QListWidgetItem | None = None):
        track = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track, Track):
            return
        if result_item is not None and id(result_item) in self.search_result_page_panels:
            self._play_result_track(track, result_item)
        else:
            self._request_play_track(track, record_history=True)

    def show_search_page_context_menu(self, page_list: ExcelDetailListWidget, position):
        page_item = page_list.itemAt(position)
        if page_item is None:
            return
        page = page_item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(page, Track):
            return
        parent_item = self.search_result_row_items.get(page_list.property("resultItemId"))
        if parent_item is None:
            return
        parent_track = parent_item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        add_action = menu.addAction("单独添加该分P到曲库")
        favorite_actions = {} if parent_item.listWidget() is self.favorite_results else self._add_favorite_menu(menu)
        chosen = page_list.exec_item_menu(menu, page_item, position)
        if chosen == add_action or chosen in favorite_actions:
            library_track = replace(
                page,
                title=page.part_title or f"P{page.page_number}",
                video_title=page.video_title or parent_track.title,
                is_standalone=True,
            )
            if chosen == add_action:
                self.add_to_library(library_track)
            else:
                self._add_favorite(library_track, favorite_actions[chosen])

    def _search_result_pages_failed(self, item: QListWidgetItem, message: str):
        item_id = id(item)
        self.search_result_pages_pending.discard(item_id)
        self._complete_result_playback_pages(item, [])
        panel = self.search_result_page_panels.get(item_id)
        if panel is None:
            return
        logging.getLogger("echoplay.search").error(
            "Could not load video pages for %s: %s",
            item.data(Qt.ItemDataRole.UserRole).bvid,
            message,
        )
        page_list = self._ensure_result_page_list(item)
        page_list.rendered_pages = None
        page_list.clear()
        error_item = QListWidgetItem(f"加载分 P 失败：{message}")
        error_item.setFlags(Qt.ItemFlag.NoItemFlags)
        page_list.addItem(error_item)
        page_list.setFixedHeight(48)
        panel.show()
        self._update_search_result_item_size(item)

    def add_to_library(self, track: Track, *, from_url: bool = False, from_history: bool = False):
        generation = self.search_generation

        def report(message: str):
            self._notify_library_change(message)
            if from_url and generation == self.search_generation:
                self.search_status.setText(message)

        if self._library_add_request is not None:
            report("请先完成当前添加操作。")
            return
        cached_pages = self._cached_video_pages(track.bvid)
        allow_collection = from_history and not track.is_standalone and (
            len(cached_pages) > 1 if cached_pages is not None else track.page_count != 1
        )
        try:
            playlists = self.store.list_playlists()
            saved_ids = self.store.saved_playlist_ids(track.bvid)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not look up track %s", track.bvid)
            report(f"添加失败：{track.title}")
            return
        has_collection = not track.is_standalone and (
            len(cached_pages) > 1 if cached_pages is not None else
            (track.page_count or 0) > 1 or track.bvid in self.library_collection_bvids
        )
        existing_ids = {key for key in saved_ids if not key[2]} if has_collection else saved_ids
        already_saved = self._result_is_saved(track, existing_ids, has_collection, cached_pages)
        if already_saved and not allow_collection:
            if playlists:
                selected_playlist_id, accepted = choose_playlist_destination(self, playlists)
                if not accepted:
                    report("已取消添加。")
                    return
            else:
                selected_playlist_id = None
            if selected_playlist_id is not None:
                if track.is_standalone and track.playlist_id not in saved_ids:
                    track = replace(track, is_standalone=False)
                    self._add_library_track_to_playlist(selected_playlist_id, track)
                else:
                    self._add_library_track_to_playlist(selected_playlist_id, track, whole_video=True)
            else:
                report("曲库中已存在。")
            return

        request = object()
        self._library_add_request = request
        selection = None
        reference = track

        def release():
            if self._library_add_request is request:
                self._library_add_request = None

        def loaded(pages: list[Track]):
            if self._library_add_request is not request:
                return
            try:
                playlist_id = selection.playlist_id if selection is not None else None
                if selection is None:
                    tracks, playlist_id = self._prompt_library_names(pages, playlists=playlists)
                elif selection.join_collection:
                    if len(pages) <= 1:
                        report("该视频没有多个分 P。")
                        return
                    tracks = self._name_selected_collection(pages, selection, reference=reference)
                else:
                    known_pages = self._cached_video_pages(track.bvid)
                    if known_pages is not None:
                        is_part = len(known_pages) > 1
                    else:
                        is_part = track.page_number > 1 or (track.page_count or 0) > 1 or (
                            allow_collection and reference.part_title not in (
                                track.title, self._aggregate_video_title(track),
                            )
                        )
                    single = replace(reference, is_standalone=True) if is_part else track
                    tracks = [self._name_single_library_track(single, selection)]
                if self._library_add_request is request:
                    if tracks:
                        report(self._save_library_tracks(tracks, playlist_id))
                    else:
                        report("已取消添加。")
            finally:
                release()

        def failed(message: str):
            if self._library_add_request is request:
                self._library_add_request = None
                report(f"读取分 P 失败：{message}")

        if track.is_local:
            loaded([track])
            return
        if from_history:
            video_title = self._aggregate_video_title(track)
            part_title = track.part_title or track.title.partition(f" - P{track.page_number} ")[2] or track.title
            reference = replace(track, part_title=part_title)
            try:
                selection = self._select_library_names(
                    video_title, part_title, allow_collection=allow_collection, playlists=playlists,
                )
            except Exception:
                release()
                raise
            if self._library_add_request is not request:
                return
            if selection is None:
                release()
                report("已取消添加。")
                return
            if not selection.join_collection:
                loaded([track])
                return
        elif track.is_standalone or track.page_number != 1:
            loaded([track])
            return
        cached_pages = self._cached_video_pages(track.bvid)
        if cached_pages is not None:
            loaded(cached_pages)
            return
        for item_id, pages in self.search_result_pages.items():
            item = self.search_result_row_items.get(item_id)
            if item is not None and item.data(Qt.ItemDataRole.UserRole).bvid == track.bvid:
                loaded(pages)
                return

        report("正在读取分 P 信息…")

        def pages_loaded(pages):
            if self._library_add_request is request:
                self._remember_video_pages(pages)
                loaded(pages)

        self._request_video_pages(track, pages_loaded, failed)

    def _prompt_library_names(self, fetched_pages: list[Track], *, playlists=None) -> tuple[list[Track], int | None]:
        pages = sorted(fetched_pages, key=lambda page: page.page_number)
        first = pages[0]
        is_collection = len(pages) > 1
        video_title = first.video_title or first.title
        if is_collection:
            primary_title = first.part_title or f"P{first.page_number}"
        else:
            primary_title = first.title if first.is_standalone else video_title
        selection = self._select_library_names(
            video_title, primary_title, is_collection=is_collection,
            playlists=playlists,
        )
        if selection is None:
            return [], None
        if is_collection:
            return self._name_selected_collection(pages, selection), selection.playlist_id
        return [self._name_single_library_track(first, selection)], selection.playlist_id

    def _select_library_names(
        self, video_title, primary_title, *, is_collection=False, allow_collection=False, current_track=None,
        playlists=None,
    ):
        video = suggest_library_title(video_title)
        primary = suggest_library_title(primary_title) if primary_title != video_title else video
        title = primary.title or video.title
        artist = primary.artist or video.artist
        phrases = primary.phrases + video.phrases
        if current_track is not None:
            title, artist = current_track.title, current_track.display_artist
            phrases.extend((title, artist))
        suggestions = TitleSuggestions(
            title, artist, library_add_phrases(phrases),
        )
        dialog = LibraryAddDialog(
            suggestions, is_collection, self, allow_collection=allow_collection, renaming=current_track is not None,
            playlists=playlists,
        )
        try:
            return dialog.selection()
        finally:
            dialog.deleteLater()

    @staticmethod
    def _name_single_library_track(track, selection):
        if track.is_standalone:
            return replace(track, title=selection.title, artist=selection.artist)
        return replace(track, title=selection.title, artist=selection.artist,
                       video_title=selection.title, is_video_title_renamed=True)

    @staticmethod
    def _name_selected_collection(pages, selection, *, reference=None):
        pages = sorted(pages, key=lambda page: page.page_number)
        video_title = pages[0].video_title or pages[0].title
        return name_collection_tracks(
            pages, suggest_library_title(video_title).title or video_title,
            selection.title, selection.artist, selection.title_from_suggestion,
            selection.artist_overridden, reference=reference,
        )

    def _save_library_tracks(self, tracks: list[Track], selected_playlist_id: int | None) -> str:
        first = tracks[0]
        title = first.video_title if len(tracks) > 1 else first.title
        restore_pages = not first.is_standalone and first.page_number == 1
        try:
            collection_page = self.store.get_track(replace(first, is_standalone=False)) if first.is_standalone else None
            if collection_page is not None:
                if selected_playlist_id is None:
                    return "曲库中已存在。"
                self.store.add_track_to_playlist(selected_playlist_id, collection_page)
            else:
                self.store.add_tracks(tracks, restore_pages=restore_pages, playlist_id=selected_playlist_id)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception(
                "Could not add track %s to the library", first.bvid
            )
            return f"添加失败：{title}"
        self.refresh_library()
        return f"已添加到曲库：{title}" if selected_playlist_id is None else f"已加入所选歌单：{title}"

    def _sync_search_library_buttons(self):
        if not self.search_result_row_items:
            return
        saved_ids = self.store.saved_playlist_ids(self._result_rows_by_video)
        for item_id, item in self.search_result_row_items.items():
            self._update_result_saved_button(item_id, item.data(Qt.ItemDataRole.UserRole), saved_ids)

    def _update_result_saved_button(self, item_id, track, saved_ids):
        container = self.search_result_containers[item_id]
        button = container.findChild(AddToLibraryButton)
        badge = self.search_result_collection_badges[item_id]
        button.set_in_library(self._result_is_saved(
            track, saved_ids, badge.property("hasPages"), self.search_result_pages.get(item_id),
        ))

    @staticmethod
    def _result_is_saved(track, saved_ids, has_collection, pages):
        if track.is_standalone:
            return track.playlist_id in saved_ids or (*track.track_id, False) in saved_ids
        if not has_collection:
            return track.playlist_id in saved_ids
        if pages:
            page_numbers = [page.page_number for page in pages]
        elif track.page_count:
            page_numbers = range(1, track.page_count + 1)
        else:
            return False
        return all((track.bvid, page, False) in saved_ids or (track.bvid, page, True) in saved_ids
                   for page in page_numbers)

    def refresh_library(self, *, contents_changed: bool = True):
        self._library_filter_timer.stop()
        if contents_changed:
            self._library_scope_cache.clear()
            self.library_collection_bvids = self.store.list_collection_bvids()
            self._sync_search_library_buttons()
            if self.library_by_artist:
                self._refresh_library_artists()

        query = self.library_filter.text().strip()
        scope = self._library_view_scope()
        visible_tracks = self._list_current_library_tracks(query)
        no_artist = self.library_by_artist and scope is None
        all_scope_tracks = [] if no_artist else self._library_scope_cache[scope][0]
        if self._playback_follows_library_view():
            self.playlist = visible_tracks
        elif self._playback_uses_library_scope and contents_changed:
            if self._playback_library_scope == scope and not query and not no_artist:
                self.playlist = visible_tracks
            else:
                self._load_playback_playlist()

        if isinstance(scope, _FavoritesScope):
            if visible_tracks != self._displayed_favorites:
                self._clear_result_rows(self.favorite_results)
                self._append_search_results(visible_tracks, 0, favorites=True)
                self._displayed_favorites = visible_tracks
        elif visible_tracks != self._displayed_library_tracks:
            listing = self.library_items
            updates_enabled = listing.updatesEnabled()
            listing.setUpdatesEnabled(False)
            try:
                listing.clear()
                self.library_row_items.clear()
                for track in visible_tracks:
                    item = QListWidgetItem(track.title)
                    item.setData(Qt.ItemDataRole.UserRole, track)
                    listing.addItem(item)
                    self.library_row_items[track.playlist_id] = item
            finally:
                listing.setUpdatesEnabled(updates_enabled)
            self._displayed_library_tracks = visible_tracks
        self._update_library_count(scope, len(all_scope_tracks))
        self._schedule_library_covers()
        if contents_changed or self._playback_follows_library_view():
            self._update_track_navigation()

    def _update_library_count(self, scope: int | str | _FavoritesScope | None, count: int):
        selected = self.library_playlist_list.currentItem()
        default_title = "歌手" if self.library_by_artist else "曲库"
        self.library_title.setText(selected.text() if selected is not None else default_title)
        if isinstance(scope, _FavoritesScope):
            label = "收藏音频总数" if scope.folder_id is None else "当前收藏夹音频数"
        elif self.library_by_artist:
            label = "当前歌手音频数"
        else:
            label = "曲库音频总数" if scope is None else "当前歌单音频数"
        self.library_status.setText(f"{label}：{count}")

    def _list_current_library_tracks(self, query: str = "") -> list[Track]:
        if self.library_by_artist and self.selected_library_artist is None:
            return []
        return self._list_library_tracks(self._library_view_scope(), query)

    def _list_library_tracks(self, scope: int | str | _FavoritesScope | None, query: str = "") -> list[Track]:
        cached = self._library_scope_cache.get(scope)
        if cached is None:
            cached = self._load_library_scope(scope)
            self._library_scope_cache[scope] = cached
            if len(self._library_scope_cache) > 4:
                # Keep the full library ready when switching among smaller views.
                oldest_scope = next(key for key in self._library_scope_cache if key is not None)
                del self._library_scope_cache[oldest_scope]
        else:
            self._library_scope_cache.move_to_end(scope)
        tracks, original_titles = cached
        query = query.strip().casefold()
        if not query:
            return tracks
        return [track for track in tracks if self._track_matches_query(
            track, query, original_titles.get(track.playlist_id, ""),
        )]

    @staticmethod
    def _track_matches_query(track: Track, query: str, original_title: str = "") -> bool:
        return any(query in value.casefold() for value in (
            track.title, original_title, track.author,
            track.display_artist, track.video_title, track.part_title,
        ))

    def _load_library_scope(self, scope: int | str | _FavoritesScope | None) -> tuple[list[Track], dict]:
        if isinstance(scope, _FavoritesScope):
            return self._sort_library_entries(self.store.list_favorites(scope.folder_id), lambda track: track.title), {}
        if isinstance(scope, str):
            tracks = self.store.list_artist_tracks(scope)
        elif scope is None:
            tracks = self.store.list_tracks()
        else:
            tracks = self.store.list_playlist_tracks(scope)
        titles = {}
        display_tracks = []
        for track in tracks:
            title = self._library_track_title(track)
            if title != track.title:
                titles[track.playlist_id] = track.title
                track = replace(track, title=title)
            display_tracks.append(track)
        return self._sort_library_entries(display_tracks, lambda track: track.title), titles

    def _is_library_collection_part(self, track: Track) -> bool:
        return not track.is_standalone and track.bvid in self.library_collection_bvids

    def _library_track_title(self, track: Track) -> str:
        if track.is_standalone:
            return track.title
        if self._is_library_collection_part(track):
            return track.part_title or f"P{track.page_number}"
        if track.part_title:
            return self._single_page_title(track)
        return track.video_title or track.title

    @staticmethod
    def _library_title_sort_group(title: str) -> int:
        initial = next(
            (character for character in title if character.isalnum()), ""
        )
        if initial.isascii() and initial.isalpha():
            return 0
        if initial and not initial.isascii() and initial.isalpha():
            return 1
        return 2

    @classmethod
    def _sort_library_entries(cls, entries, title_of):
        collator = QCollator(QLocale("zh_CN"))
        collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

        def key(entry):
            title = title_of(entry)
            return cls._library_title_sort_group(title), collator.sortKey(title)

        return sorted(entries, key=key)

    @staticmethod
    def _aggregate_video_title(track: Track) -> str:
        if track.video_title:
            return track.video_title
        marker = f" - P{track.page_number}"
        return track.title.split(marker, 1)[0] if marker in track.title else track.title

    @classmethod
    def _single_page_title(cls, track: Track) -> str:
        if track.is_video_title_renamed:
            return track.video_title or track.title
        part_title = track.part_title or f"P{track.page_number}"
        return f"{cls._aggregate_video_title(track)}-{part_title}"

    def event(self, event):
        result = super().event(event)
        if (event.type() in (QEvent.Type.ScreenChangeInternal, QEvent.Type.DevicePixelRatioChange)
                and getattr(self, "skin", None) == "excel" and hasattr(self, "excel_ribbon")):
            self._update_excel_ribbon_display_size()
        if event.type() in (QEvent.Type.Show, QEvent.Type.WindowStateChange):
            timer = getattr(self, "_search_page_prefetch_timer", None)
            if timer is not None and self.isVisible() and not self.isMinimized():
                timer.start()
            if hasattr(self, "excel_grid_timer"):
                self._queue_excel_grid_sync()
            if self.isVisible() and not self.isMinimized() and hasattr(self, "_subscription_check_timer"):
                self._schedule_subscription_check()
        if event.type() == QEvent.Type.WindowStateChange:
            title_bar = getattr(self, "window_title_bar", None)
            if title_bar is not None:
                title_bar.sync_window_state()
                self._position_excel_caption()
        if (event.type() in (QEvent.Type.Show, QEvent.Type.WinIdChange,
                             QEvent.Type.WindowActivate, QEvent.Type.WindowStateChange)
                and getattr(self, "_taskbar_icon_handle", None)
                and hasattr(self, "_taskbar_icon_refresh_timer")):
            self._taskbar_icon_refresh_timer.start()
        return result

    def nativeEvent(self, event_type, message):
        frame = getattr(self, "_windows_frame", None)
        if frame is not None and event_type == b"windows_generic_MSG":
            result = frame.handle_message(message)
            if result is not None:
                return True, result
        return super().nativeEvent(event_type, message)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is getattr(self, "discovery_title", None) and self.skin != "excel":
            self.chart_back.setFixedWidth(event.size().width())
        if event.type() == QEvent.Type.Resize and watched is getattr(self, "creator_order", None):
            self.creator_subscribe_button.setFixedSize(event.size())
        if (watched is getattr(self, "library_sidebar_viewport", None)
                and event.type() in (QEvent.Type.Resize, QEvent.Type.Move)):
            self._position_artist_search()
        if watched is getattr(self, "excel_ribbon", None) and event.type() == QEvent.Type.Resize:
            self._position_excel_caption()
        if (event.type() == QEvent.Type.Resize and watched is getattr(self, "excel_sheet_content", None)
                and self.skin == "excel" and hasattr(self, "excel_control_borders")):
            self._sync_excel_column_geometry()
        if (watched is getattr(self, "sidebar_logo", None)
                and event.type() == QEvent.Type.DevicePixelRatioChange):
            self._refresh_sidebar_logo()
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show) and watched in (
                getattr(self, "taskbar_icon_container", None), getattr(self, "settings_excel_cells", None)):
            self._position_taskbar_icon_tiles()
        if event.type() == QEvent.Type.Resize and watched in (
            getattr(self, "page_stack", None),
            getattr(self, "excel_content_viewport", None),
            getattr(self, "excel_search_view", None),
            getattr(self, "excel_history_view", None),
            getattr(self, "library_excel_view", None),
            getattr(self, "settings_excel_cells", None),
        ):
            self._queue_excel_grid_sync()
        if watched is self.search_input:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self._dismiss_search_suggestions()
            if (event.type() == QEvent.Type.MouseButtonPress
                  and event.button() == Qt.MouseButton.LeftButton):
                QTimer.singleShot(0, self._show_recent_searches)
            return super().eventFilter(watched, event)
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Show):
            search_item_id = watched.property("searchResultItem")
            item = self.search_result_row_items.get(search_item_id)
            if item is not None:
                self._update_search_result_item_size(item)
        if watched is getattr(self, "library_viewport", None):
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self.library_columns.update()
                self._schedule_library_covers()
            elif event.type() == QEvent.Type.MouseMove:
                if self.library_items.uploader_at(event.position().toPoint()) is not None:
                    watched.setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    watched.unsetCursor()
            elif event.type() == QEvent.Type.Leave:
                watched.unsetCursor()
            elif event.type() in (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
            ) and event.button() == Qt.MouseButton.LeftButton and not self.library_items.multi_select:
                point = event.position().toPoint()
                track = self.library_items.uploader_at(point)
                if track is not None:
                    if event.type() == QEvent.Type.MouseButtonPress:
                        self._open_video_uploader(track)
                    return True
                if (self.skin == "default" and event.type() == QEvent.Type.MouseButtonPress
                        and point.x() >= watched.width() - self.library_items.menu_width
                        and self.library_items.itemAt(point) is not None):
                    self.show_library_context_menu(point)
                    return True
        if event.type() == QEvent.Type.MouseButtonDblClick:
            item = item_for_widget(watched, "searchResultItem", self.search_result_row_items)
            if (
                item is not None
                and not isinstance(watched, QPushButton)
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self.search_result_click_timer.stop()
                self.pending_search_result_click = None
                self.play_search_result(item)
                return True
        if event.type() == QEvent.Type.MouseButtonPress and (
            event.button() == Qt.MouseButton.LeftButton
            and not isinstance(watched, QPushButton)
        ):
            item = item_for_widget(watched, "searchResultItem", self.search_result_row_items)
            if item is not None:
                if item.listWidget() is self.favorite_results:
                    if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                        return super().eventFilter(watched, event)
                    self.favorite_results.setCurrentItem(item, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                if self.search_result_click_timer.isActive():
                    previous_item = self.pending_search_result_click
                    if previous_item is not None and previous_item is not item:
                        self.search_result_click_timer.stop()
                        self.pending_search_result_click = None
                        self.toggle_search_result_pages(previous_item)
                self.pending_search_result_click = item
                self.search_result_click_timer.start()
                return True
        return super().eventFilter(watched, event)

    def _process_pending_search_result_click(self):
        item = self.pending_search_result_click
        self.pending_search_result_click = None
        if item is not None and id(item) in self.search_result_row_items:
            self.toggle_search_result_pages(item)

    def remove_selected(self):
        selected_items = self.library_items.selectedItems()
        if not selected_items:
            return
        removed_count = 0
        failed_count = 0
        removed_current = False
        for item in selected_items:
            track = item.data(Qt.ItemDataRole.UserRole)
            try:
                if self._is_library_collection_part(track):
                    self.store.remove_library_page(track.bvid, track.page_number)
                else:
                    self.store.remove(track.bvid, track.page_number, track.is_standalone)
            except sqlite3.Error:
                failed_count += 1
                logging.getLogger("echoplay.library").exception(
                    "Could not remove track %s from the library", track.bvid
                )
                continue
            removed_count += 1
            removed_current |= track.playlist_id == getattr(self.current_track, "playlist_id", None)
        if removed_count:
            self._refresh_after_library_deletion(removed_current)
            message = f"已从曲库删除 {removed_count} 项"
            self._notify_library_change(
                message if not failed_count else f"{message}，{failed_count} 项删除失败"
            )
        elif failed_count:
            self._notify_library_change(
                f"删除失败：{failed_count} 项未能从曲库移除"
            )

    def _remove_library_collection(self, track: Track):
        try:
            removed_count = self.store.remove_library_collection(track.bvid)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception(
                "Could not remove collection %s from the library", track.bvid
            )
            self._notify_library_change("删除失败：未能从曲库删除该合集")
            return
        current = self.current_track
        self._refresh_after_library_deletion(
            current is not None and not current.is_standalone and current.bvid == track.bvid
        )
        self._notify_library_change(f"已从曲库删除合集中的 {removed_count} 个分 P")

    def _refresh_after_library_deletion(self, removed_current: bool):
        if (removed_current and self._playback_result_tracks is None
                and not isinstance(self._playback_library_scope, _FavoritesScope)):
            self.current_track = None
            self.stop_playback()
        self.refresh_library()

    def show_library_context_menu(self, position):
        if self.library_items.multi_select:
            return
        item = self.library_items.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.library_items.clearSelection()
            item.setSelected(True)
        track = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        play_action = menu.addAction("播放")
        rename_action = menu.addAction("重命名")
        multi_select_action = menu.addAction("多选")
        menu.addSeparator()
        playlist_actions = self._add_library_playlist_menu(menu)
        favorite_actions = self._add_favorite_menu(menu)
        remove_from_playlist_action = None
        if not self.library_by_artist and self.selected_library_playlist_id is not None:
            remove_from_playlist_action = menu.addAction("从当前歌单移除")
        menu.addSeparator()
        remove_action = menu.addAction("从曲库删除")
        remove_collection_action = None
        if self._is_library_collection_part(track):
            remove_collection_action = menu.addAction("删除所在合集视频")
        menu.addSeparator()
        copy_action = menu.addAction("复制文件路径" if track.is_local else "复制视频链接")
        open_action = None if track.is_local else menu.addAction("在浏览器中打开视频")
        chosen = self.library_items.exec_item_menu(menu, item, position)
        if chosen is None:
            return
        if chosen == play_action:
            self.play_library_track(item)
        elif chosen == rename_action:
            self.rename_track(track)
        elif chosen == multi_select_action:
            self._set_library_multi_select(True)
        elif chosen in playlist_actions:
            self._add_library_track_to_playlist(
                playlist_actions[chosen], track
            )
        elif chosen in favorite_actions:
            self._add_favorite(track, favorite_actions[chosen])
        elif chosen == remove_from_playlist_action:
            self._remove_selected_from_library_playlist()
        elif chosen == remove_action:
            self.remove_selected()
        elif chosen == remove_collection_action:
            self._remove_library_collection(track)
        elif chosen == open_action:
            QDesktopServices.openUrl(QUrl(track.page_url))
        elif chosen == copy_action:
            QGuiApplication.clipboard().setText(QUrl(track.page_url).toLocalFile() if track.is_local else track.page_url)

    def _set_library_multi_select(self, enabled):
        if self.library_items.multi_select == enabled:
            return
        self.library_items.set_multi_select(enabled)
        self.library_columns.update()
        self.library_viewport.unsetCursor()
        self.library_batch_bar.setVisible(enabled)
        self._update_library_selection_count()

    def _update_library_selection_count(self):
        if self.library_items.multi_select:
            count = len(self.library_items.selectedItems())
            self.library_selection_count.setText(f"已选 {count} 项")
            self.library_batch_actions.setEnabled(count > 0)

    def _show_library_batch_menu(self):
        tracks = [item.data(Qt.ItemDataRole.UserRole) for item in self.library_items.selectedItems()]
        if not self.library_items.multi_select or not tracks:
            return
        menu = QMenu(self)
        playlist_actions = self._add_library_playlist_menu(menu)
        favorite_actions = self._add_favorite_menu(menu)
        copy_action = menu.addAction("复制链接" if any(track.is_local for track in tracks) else "复制视频链接")
        menu.addSeparator()
        remove_from_playlist = None
        if not self.library_by_artist and self.selected_library_playlist_id is not None:
            remove_from_playlist = menu.addAction("从当前歌单移除")
        remove_action = menu.addAction("从曲库删除")
        button = self.library_batch_actions
        chosen = None
        try:
            menu.ensurePolished()
            chosen = menu.exec(button.mapToGlobal(QPoint(0, -menu.sizeHint().height())))
            if chosen is None:
                return
            if chosen in playlist_actions:
                self._add_library_tracks_to_playlist(playlist_actions[chosen], tracks)
            elif chosen in favorite_actions:
                self._add_library_favorites(tracks, favorite_actions[chosen])
            elif chosen == copy_action:
                QGuiApplication.clipboard().setText("\n".join(dict.fromkeys(track.page_url for track in tracks)))
            elif chosen == remove_from_playlist:
                self._remove_selected_from_library_playlist()
            elif chosen == remove_action:
                self.remove_selected()
        finally:
            menu.deleteLater()
            if chosen is not None:
                self._set_library_multi_select(False)

    def _add_library_playlist_menu(self, menu: QMenu) -> dict:
        submenu = menu.addMenu("添加到歌单")
        actions = {submenu.addAction(name): playlist_id for playlist_id, name in self.store.list_playlists()}
        if not actions:
            submenu.addAction("暂无歌单").setEnabled(False)
        return actions

    def _add_favorite_menu(self, menu: QMenu) -> dict:
        submenu = menu.addMenu("收藏到")
        actions = {submenu.addAction("全部收藏"): None}
        actions.update({
            submenu.addAction(name): folder_id
            for folder_id, name in self.store.list_playlists(favorites=True)
        })
        return actions

    def _add_favorite(self, track: Track, folder_id: int | None):
        self._add_library_favorites([track], folder_id)

    def _add_library_favorites(self, tracks: list[Track], folder_id: int | None):
        favorites = []
        for track in tracks:
            pages = None if track.is_standalone else self._cached_video_pages(track.bvid)
            favorites.append(replace(track, page_count=len(pages)) if pages else track)
        try:
            added = self.store.add_favorites(favorites, folder_id)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not add favorites")
            self._notify_library_change("收藏失败，请重试。")
            return
        if added:
            self._refresh_favorites()
        if added and len(tracks) > 1:
            self._notify_library_change(f"已收藏 {added} 项。")
        else:
            self._notify_library_change("已收藏。" if added else "已在该收藏中。")

    def _invalidate_favorite_scopes(self):
        for scope in tuple(self._library_scope_cache):
            if isinstance(scope, _FavoritesScope):
                del self._library_scope_cache[scope]

    def _refresh_favorites(self):
        self._invalidate_favorite_scopes()
        if self._viewing_favorites:
            self.refresh_library(contents_changed=False)
        if isinstance(self._playback_library_scope, _FavoritesScope):
            self._load_playback_playlist()
            self._update_track_navigation()

    def _show_favorite_context_menu(self, position):
        listing = self.favorite_results
        item = listing.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            listing.setCurrentItem(item, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        track = item.data(Qt.ItemDataRole.UserRole)
        folder_id = self.selected_favorite_folder_id
        menu = QMenu(self)
        play_action = menu.addAction("播放")
        pages_action = None
        if not track.is_standalone and (
            track.page_count != 1 or self.search_result_collection_badges[id(item)].property("hasPages")
        ):
            pages_action = menu.addAction("展开 / 收起分 P")
        rename_action = menu.addAction("重命名")
        remove_from_folder = menu.addAction("从当前收藏夹移除") if folder_id is not None else None
        unfavorite = menu.addAction("取消收藏")
        menu.addSeparator()
        copy_action = menu.addAction("复制文件路径" if track.is_local else "复制视频链接")
        open_action = None if track.is_local else menu.addAction("在浏览器中打开视频")
        row = self.search_result_containers[id(item)].findChild(SearchResultRow)
        chosen = listing.exec_item_menu(menu, item, position, row_widget=row)
        if chosen is None:
            return
        if chosen == play_action:
            self.play_library_track(item)
        elif chosen == pages_action:
            self.toggle_search_result_pages(item)
        elif chosen == rename_action:
            pages = self.search_result_pages.get(id(item))
            self._rename_favorite(track, page_count=len(pages) if pages else None)
        elif chosen in (remove_from_folder, unfavorite):
            self._remove_favorites(folder_id if chosen == remove_from_folder else None)
        elif chosen == copy_action:
            QGuiApplication.clipboard().setText(QUrl(track.page_url).toLocalFile() if track.is_local else track.page_url)
        elif chosen == open_action:
            QDesktopServices.openUrl(QUrl(track.page_url))

    def _rename_favorite(self, track: Track, *, page_count: int | None = None):
        title, accepted = QInputDialog.getText(self, "重命名收藏", "收藏名称", text=track.title)
        title = title.strip()
        if not accepted or not title or title == track.title:
            return
        try:
            renamed = self.store.rename_favorite(track, title, page_count=page_count)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not rename favorite %s", track.bvid)
            self._notify_library_change("重命名失败，请重试。")
            return
        if not renamed:
            self._notify_library_change("这条音频已取消收藏。")
            return
        if (isinstance(self._playback_library_scope, _FavoritesScope) and self.current_track is not None
                and self.current_track.playlist_id == track.playlist_id):
            self.current_track = replace(self.current_track, title=title)
            self._set_playback_track_info(self.current_track)
        self._refresh_favorites()

    def _remove_favorites(self, folder_id: int | None):
        tracks = [item.data(Qt.ItemDataRole.UserRole) for item in self.favorite_results.selectedItems()]
        try:
            count = self.store.remove_favorites(tracks, folder_id)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not remove favorites")
            self._notify_library_change("移除收藏失败，请重试。")
            return
        if count:
            self._refresh_favorites()
            self._notify_library_change(f"已从收藏夹移除 {count} 项。" if folder_id is not None
                                        else f"已取消收藏 {count} 项。")

    def _add_library_track_to_playlist(
        self, playlist_id: int, track: Track, *, whole_video: bool = False
    ):
        self._add_library_tracks_to_playlist(playlist_id, [track], whole_video=whole_video)

    def _add_library_tracks_to_playlist(self, playlist_id: int, tracks: list[Track], *, whole_video=False):
        try:
            if whole_video and not tracks[0].is_standalone:
                tracks = self.store.list_collection_tracks(tracks[0].bvid) or tracks
            added_count = self.store.add_tracks_to_playlist(playlist_id, tracks)
        except sqlite3.Error as exc:
            logging.getLogger("echoplay.library").exception(
                "Could not add tracks to playlist %d",
                playlist_id,
            )
            QMessageBox.warning(self, "添加失败", str(exc))
            return
        if self._library_mode == _LibraryMode.PLAYLISTS and playlist_id == self.selected_library_playlist_id:
            self.refresh_library()
        else:
            self._library_scope_cache.pop(playlist_id, None)
            if self._playback_uses_library_scope and playlist_id == self._playback_library_scope:
                self._load_playback_playlist()
                self._update_track_navigation()
        if added_count:
            message = f"已添加 {added_count} 首歌曲到歌单。"
        else:
            message = "所选歌曲已在该歌单中。"
        self._notify_library_change(message)

    def _remove_selected_from_library_playlist(self):
        playlist_id = self.selected_library_playlist_id
        if playlist_id is None:
            return
        selected_items = self.library_items.selectedItems()
        removed_count = 0
        failed_count = 0
        for item in selected_items:
            track = item.data(Qt.ItemDataRole.UserRole)
            try:
                self.store.remove_track_from_playlist(playlist_id, track)
            except sqlite3.Error:
                failed_count += 1
                logging.getLogger("echoplay.library").exception(
                    "Could not remove track %s from playlist %d",
                    track.bvid,
                    playlist_id,
                )
                continue
            removed_count += 1
        if not removed_count and not failed_count:
            return
        self.refresh_library()
        message = f"已从歌单移除 {removed_count} 项"
        if failed_count:
            message += f"，{failed_count} 项移除失败"
        self._notify_library_change(message)

    def rename_track(self, track: Track):
        pages = self._cached_video_pages(track.bvid) or ()
        source = next((page for page in pages if page.page_number == track.page_number), track)
        selection = self._select_library_names(
            source.video_title or source.title, source.part_title or source.title, current_track=track,
        )
        if selection is None:
            return
        title = selection.title
        artist = selection.artist if selection.artist_overridden else None
        try:
            if track.is_standalone:
                self.store.rename(
                    track.bvid, title, track.page_number, is_standalone=True, artist=artist,
                )
            elif self._is_library_collection_part(track):
                self.store.rename_library_page(track.bvid, track.page_number, title, artist=artist)
            else:
                self.store.rename_video(track.bvid, title, artist=artist)
        except sqlite3.Error:
            logging.getLogger("echoplay.library").exception("Could not rename track %s", track.bvid)
            self._notify_library_change("保存失败：未能更新曲目名称和歌手")
            return
        if (self.current_track and not isinstance(self._playback_library_scope, _FavoritesScope)
                and self.current_track.playlist_id == track.playlist_id):
            current_artist = self.current_track.artist if artist is None else artist
            self.current_track = replace(self.current_track, title=title, artist=current_artist)
            self._set_playback_track_info(self.current_track)
        self.refresh_library()

