"""Settings page, quality preferences, shortcuts and taskbar customization."""

from bisect import bisect_right
from pathlib import Path
import ctypes
import hashlib
import logging
import subprocess
import sys

from PySide6.QtCore import QIODevice, QRect, QSaveFile, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon, QImageReader, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QFrame,
    QLayout,
    QMessageBox,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from echoplay.services.bilibili import clear_cover_cache, cover_cache_bytes
from echoplay.services.library_transfer import ARCHIVE_SUFFIX, export_library
from echoplay.services.stream_quality import STREAM_QUALITIES, DEFAULT_STREAM_QUALITY
from echoplay.ui.global_shortcuts import WindowsGlobalShortcuts
from echoplay.services.taskbar import set_taskbar_identity
from echoplay.ui.icons import (
    _create_windows_icon,
    _set_taskbar_large_icon,
    _asset_path,
    _make_skin_preview_icon,
    _make_excel_skin_preview_icon,
)
from echoplay.ui.widgets import (
    ExcelCellPanel, ExcelSheetStack, OutlinedPushButton, OutlinedToolButton, SettingsDetailLabel,
    SettingsOptionTile, ShortcutEditor, SmoothScrollArea,
)
from echoplay.version import VERSION
from echoplay.ui.workers import Worker


_SETTINGS_TILE_WIDTH = 112
_SETTINGS_TILE_HEIGHT = 104
_CACHE_MB = 1_000_000
_CACHE_LIMITS = (0, 8, 16, 32, 48)


class _CacheLimitControl(QWidget):
    def __init__(self):
        super().__init__()
        self.labels = tuple(f"{limit} MB" if limit else "关闭" for limit in _CACHE_LIMITS)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("自动清理缓存阈值")
        self.slider.setRange(0, len(self.labels) - 1)
        self.slider.setPageStep(1)
        self.slider.valueChanged.connect(self.update)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 0, 28, 26)
        layout.addWidget(self.slider)

    def paintEvent(self, event):
        super().paintEvent(event)
        slider = self.slider
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        control = QStyle.ComplexControl.CC_Slider
        groove = slider.style().subControlRect(control, option, QStyle.SubControl.SC_SliderGroove, slider)
        tick_top = slider.y() + groove.bottom() + 7
        text_top = tick_top + 6
        painter = QPainter(self)
        font = painter.font()
        palette = self.palette()
        for index, label in enumerate(self.labels):
            option.sliderPosition = index
            handle = slider.style().subControlRect(control, option, QStyle.SubControl.SC_SliderHandle, slider)
            x = slider.x() + handle.center().x()
            selected = index == slider.value()
            painter.setPen((palette.highlight() if selected else palette.placeholderText()).color())
            painter.drawLine(x, tick_top, x, tick_top + 3)
            font.setBold(selected)
            painter.setFont(font)
            painter.setPen((palette.windowText() if selected else palette.placeholderText()).color())
            width = painter.fontMetrics().horizontalAdvance(label) + 4
            painter.drawText(QRect(x - width // 2, text_top, width, painter.fontMetrics().height()),
                             Qt.AlignmentFlag.AlignCenter, label)
        painter.end()


class SettingsMixin:
    def _make_settings_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("settingsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)
        settings_content = QWidget()
        settings_content.setObjectName("settingsContent")
        settings_content.setAutoFillBackground(False)
        settings_content_layout = QVBoxLayout(settings_content)
        settings_content_layout.setContentsMargins(18, 8, 18, 8)
        settings_content_layout.setSpacing(0)

        title = QLabel("设置")
        title.setObjectName("settingsTitle")
        subtitle = QLabel("根据你的习惯调整 EchoPlay。")
        subtitle.setObjectName("settingsDescription")
        heading = QHBoxLayout()
        heading.addWidget(title, 0, Qt.AlignmentFlag.AlignBottom)
        heading.addStretch(1)
        heading.addWidget(
            subtitle, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom
        )
        layout.addLayout(heading)

        appearance_section = QWidget()
        appearance_section.setObjectName("settingsSection")
        appearance_section.setAutoFillBackground(False)
        appearance_layout = QVBoxLayout(appearance_section)
        appearance_layout.setContentsMargins(0, 12, 0, 12)
        appearance_layout.setSpacing(10)
        appearance_title = QLabel("外观")
        appearance_title.setObjectName("settingsSectionTitle")
        appearance_description = SettingsDetailLabel(
            "切换亮色或暗色模式，选择舒适的聆听环境。"
        )
        appearance_description.setObjectName("settingsDescription")
        appearance_row = QHBoxLayout()
        appearance_row.addWidget(appearance_description, 1)
        appearance_row.addWidget(self.theme_toggle)
        appearance_layout.addWidget(appearance_title)
        appearance_layout.addLayout(appearance_row)

        account_section = QWidget()
        account_section.setObjectName("settingsSection")
        account_section.setAutoFillBackground(False)
        account_layout = QVBoxLayout(account_section)
        account_layout.setContentsMargins(0, 12, 0, 12)
        account_layout.setSpacing(10)
        account_title = QLabel("账号管理")
        account_title.setObjectName("settingsSectionTitle")
        account_row = QHBoxLayout()
        self.settings_account_label.setObjectName("settingsAccount")
        account_row.addWidget(self.account_avatar)
        account_row.addWidget(self.settings_account_label, 1)
        account_row.addWidget(self.login_button)
        account_row.addWidget(self.logout_button)
        account_layout.addWidget(account_title)
        account_layout.addLayout(account_row)

        settings_content_layout.addWidget(account_section)
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_quality_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(appearance_section)
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_shortcuts_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_taskbar_icon_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_skin_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_export_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_cache_section())
        settings_content_layout.addWidget(self._make_settings_separator())
        settings_content_layout.addWidget(self._make_version_section())
        settings_content_layout.addStretch(1)

        scroll_area = SmoothScrollArea()
        scroll_area.setObjectName("settingsScrollArea")
        scroll_area.setAutoFillBackground(False)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.viewport().setAutoFillBackground(False)
        scroll_area.setWidget(settings_content)
        layout.addWidget(scroll_area, 1)
        self.settings_views = QStackedWidget()
        self.settings_views.addWidget(page)
        self._make_excel_settings_view(settings_content_layout, appearance_description)
        self.taskbar_icon_container.installEventFilter(self)
        return self.settings_views

    def _make_excel_settings_view(self, settings_content_layout, appearance_description):
        height = ExcelSheetStack.cell_height
        cells = {}
        headings = []

        def place(widget, row, column=0, rows=1, columns=12):
            cells[widget] = (row, column, rows, columns)

        def heading(text, row, columns=12):
            label = QLabel(text)
            label.setObjectName("excelSettingsHeading")
            label.setContentsMargins(4, 0, 4, 0)
            headings.append(label)
            place(label, row, columns=columns)

        heading("设置", 0)
        heading("账号管理", 1)
        place(self.account_avatar, 2, 0, 2, 2)
        place(self.settings_account_label, 2, 2, 2, 7)
        for button in (self.login_button, self.logout_button):
            place(button, 2, 9, 2, 3)
        heading("播放品质", 4)
        place(self.settings_quality_description, 5, rows=2)
        for index, button in enumerate(self.quality_buttons.values()):
            place(button, 7, index * 4, 1, 4)
        heading("外观", 8)
        place(appearance_description, 9, 0, 2, 8)
        place(self.theme_toggle, 9, 8, 2, 4)
        heading("快捷键", 11, 9)
        place(self.settings_shortcut_reset, 11, 9, 1, 3)
        place(self.settings_shortcut_description, 12)
        for index, (action, editor) in enumerate(self.shortcut_editors.items()):
            row, side = divmod(index, 2)
            place(self.settings_shortcut_labels[action], 13 + row, side * 6, 1, 2)
            place(editor, 13 + row, side * 6 + 2, 1, 4)
        row = 13 + (len(self.shortcut_editors) + 1) // 2
        heading("软件图标", row)
        place(self.settings_taskbar_description, row + 1)
        self.settings_taskbar_row = row + 2
        row += 6
        heading("皮肤", row)
        place(self.settings_skin_description, row + 1)
        for index, button in enumerate(self.skin_buttons.values()):
            place(button, row + 2, index * 3, 4, 3)
        row += 6
        heading("信息导出", row)
        place(self.settings_export_description, row + 1, 0, 1, 9)
        place(self.settings_export_button, row + 1, 9, 1, 3)
        heading("清除软件缓存", row + 2)
        place(self.settings_cache_size, row + 3, 0, 1, 9)
        place(self.settings_cache_clear, row + 3, 9, 1, 3)
        place(self.settings_cache_auto_label, row + 4, 0, 2, 4)
        place(self.settings_cache_limit_control, row + 4, 4, 2, 8)
        heading("版本说明", row + 6)
        place(self.settings_version_description, row + 7)

        self.settings_excel_row_count = row + 8
        self.settings_excel_cells = ExcelCellPanel((height,) * self.settings_excel_row_count)
        self.settings_excel_cells.setObjectName("excelSettingsCells")
        for label in headings:
            label.setParent(self.settings_excel_cells)
            label.show()
        self.settings_excel_controls = cells
        self.settings_default_slots = {}

        def record_slots(layout):
            for index in range(layout.count()):
                item = layout.itemAt(index)
                widget = item.widget()
                if widget in cells:
                    self.settings_default_slots[widget] = (layout, index, layout.stretch(index), item.alignment())
                elif widget is not None and widget.layout() is not None:
                    record_slots(widget.layout())
                elif item.layout() is not None:
                    record_slots(item.layout())

        record_slots(settings_content_layout)
        self.settings_excel_scroll = SmoothScrollArea()
        self.settings_excel_scroll.setObjectName("settingsScrollArea")
        self.settings_excel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_excel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_excel_scroll.setWidgetResizable(True)
        self.settings_excel_scroll.setWidget(self.settings_excel_cells)
        self.settings_views.addWidget(self.settings_excel_scroll)

    def _set_excel_settings(self, excel):
        if self.settings_views.currentIndex() == int(excel):
            return
        for button in self.quality_buttons.values():
            button.setMinimumHeight(0 if excel else 38)
        for button in self.skin_buttons.values():
            self._size_settings_tile(button, excel)
        if excel:
            self.settings_views.setCurrentIndex(1)
            self._position_taskbar_icon_tiles()
        else:
            self.settings_excel_cells.set_cells({})
            slots = sorted(self.settings_default_slots.items(), key=lambda item: item[1][1])
            for widget, (layout, index, stretch, alignment) in slots:
                visible = not widget.isHidden()
                layout.insertWidget(index, widget, stretch, alignment)
                widget.setVisible(visible)
            self.settings_views.setCurrentIndex(0)
            self._position_taskbar_icon_tiles()

    def _make_version_section(self) -> QWidget:
        section, layout = self._make_management_section("版本说明")
        description = SettingsDetailLabel(f"当前软件版本：{VERSION}")
        self.settings_version_description = description
        description.setObjectName("settingsDescription")
        layout.addWidget(description)
        return section

    @staticmethod
    def _make_management_section(text):
        section = QWidget()
        section.setObjectName("settingsSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(10)
        title = QLabel(text)
        title.setObjectName("settingsSectionTitle")
        layout.addWidget(title)
        return section, layout

    def _make_export_section(self):
        section, layout = self._make_management_section("信息导出")
        self.settings_export_description = SettingsDetailLabel("导出歌单、收藏、歌曲链接、自定义名称、订阅和历史记录。")
        self.settings_export_description.setObjectName("settingsDescription")
        self.settings_export_button = OutlinedPushButton("导出资料")
        self.settings_export_button.setObjectName("settingsManagementAction")
        self.settings_export_button.clicked.connect(self._export_library_data)
        row = QHBoxLayout()
        row.addWidget(self.settings_export_description, 1)
        row.addWidget(self.settings_export_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(row)
        return section

    def _export_library_data(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出 EchoPlay 资料", f"EchoPlay{ARCHIVE_SUFFIX}", f"EchoPlay 资料 (*{ARCHIVE_SUFFIX})",
        )
        if not filename:
            return
        path = Path(filename)
        if not path.name.lower().endswith(ARCHIVE_SUFFIX):
            path = path.with_name(f"{path.name}{ARCHIVE_SUFFIX}")
            if path.exists() and QMessageBox.question(
                self, "替换已有导出", f"是否替换「{path.name}」？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        self.settings_export_button.setEnabled(False)

        def finished(_worker):
            self.settings_export_button.setEnabled(True)

        worker = Worker(export_library, self.store, path)
        worker.signals.succeeded.connect(
            lambda _: self._notify_library_change("资料已导出。"), Qt.ConnectionType.QueuedConnection,
        )
        worker.signals.failed.connect(
            lambda message: QMessageBox.warning(self, "导出失败", message), Qt.ConnectionType.QueuedConnection,
        )
        worker.signals.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
        self._start_worker(worker)

    def _make_cache_section(self):
        section, layout = self._make_management_section("清除软件缓存")
        self.settings_cache_size = SettingsDetailLabel("可清理缓存  0.00 MB")
        self.settings_cache_size.setToolTip("清理封面、头像和待播预取，保留设置、收藏及断点续播。")
        self.settings_cache_size.setObjectName("settingsDescription")
        self.settings_cache_clear = OutlinedPushButton("清理")
        self.settings_cache_clear.setObjectName("settingsManagementAction")
        self.settings_cache_clear.clicked.connect(self._clear_reusable_caches)
        size_row = QHBoxLayout()
        size_row.addWidget(self.settings_cache_size, 1)
        size_row.addWidget(self.settings_cache_clear, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(size_row)

        self.settings_cache_auto_label = QLabel("达到设定大小时自动清理")
        self.settings_cache_limit_control = _CacheLimitControl()
        self.settings_cache_limit = self.settings_cache_limit_control.slider
        auto_row = QHBoxLayout()
        auto_row.addWidget(self.settings_cache_auto_label)
        auto_row.addWidget(self.settings_cache_limit_control, 1)
        layout.addLayout(auto_row)

        self._cache_monitor = QTimer(self)
        self._cache_monitor.setInterval(3000)
        self._cache_monitor.timeout.connect(self._update_cache_status)
        saved = self.settings.value("cache/auto_clear_mib", 0, type=int)
        self.settings_cache_limit.setValue(_CACHE_LIMITS.index(saved) if saved in _CACHE_LIMITS else 0)
        self._show_cache_limit(self.settings_cache_limit.value())
        self.settings_cache_limit.valueChanged.connect(self._set_cache_limit)
        return section

    def _show_cache_limit(self, index):
        text = self.settings_cache_limit_control.labels[index]
        self.settings_cache_limit.setToolTip(text)
        self.settings_cache_limit.setAccessibleDescription(text)

    def _set_cache_limit(self, index):
        self.settings.setValue("cache/auto_clear_mib", _CACHE_LIMITS[index])
        self._show_cache_limit(index)
        self._sync_cache_monitor()

    def _sync_cache_monitor(self, *_):
        if self.page_stack.currentWidget() is self.settings_tab or self.settings_cache_limit.value():
            self._update_cache_status()
            if not self._cache_monitor.isActive():
                self._cache_monitor.start()
        else:
            self._cache_monitor.stop()

    def _reusable_cache_bytes(self):
        next_audio = self._next_audio_prefetch.peek() if self._next_audio_prefetch is not None else None
        avatar_bytes = sum(image.width() * image.height() * image.depth() // 8
                           for image in self._subscription_avatars.values())
        return (cover_cache_bytes() + self.library_items.cover_cache_bytes() + avatar_bytes
                + (len(next_audio[1]) if next_audio is not None else 0))

    def _update_cache_status(self):
        size = self._reusable_cache_bytes()
        limit = _CACHE_LIMITS[self.settings_cache_limit.value()] * _CACHE_MB
        if limit and size >= limit:
            self._clear_reusable_caches()
        else:
            self._show_cache_size(size)

    def _show_cache_size(self, size):
        size_text = "<0.01 MB" if 0 < size < 10_000 else f"{size / _CACHE_MB:.2f} MB"
        self.settings_cache_size.setText(f"可清理缓存  {size_text}")

    def _clear_reusable_caches(self):
        clear_cover_cache()
        self.library_items.clear_cover_cache()
        self._subscription_avatars.clear()
        if self._next_audio_prefetch is not None:
            self._next_audio_prefetch.cancel()
        self._clear_preloaded_audio()
        self._show_cache_size(self._reusable_cache_bytes())

    def _make_quality_section(self) -> QWidget:
        section = QWidget()
        section.setObjectName("settingsSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(10)
        title = QLabel("播放品质")
        title.setObjectName("settingsSectionTitle")
        row = QHBoxLayout()
        description = SettingsDetailLabel(
            "360P 获取对应音视频流；1080P 获取最高可用非 HiRes 音轨；"
            "HiRes 优先获取无损音轨，需有效大会员；不可用时自动播放最高可用音质。更改后下次播放生效。"
        )
        self.settings_quality_description = description
        description.setObjectName("settingsDescription")
        self.quality_group = QButtonGroup(section)
        self.quality_group.setExclusive(True)
        self.quality_buttons = {}
        for quality in STREAM_QUALITIES:
            button = OutlinedPushButton(quality, section)
            button.setObjectName("streamQualityOption")
            button.setCheckable(True)
            if quality == "1080P":
                button.setToolTip("选择最高可用非 HiRes 音轨，包括接口提供的杜比音轨")
            button.setMinimumHeight(38)
            self.quality_group.addButton(button)
            self.quality_buttons[quality] = button
            row.addWidget(button, 1)
        layout.addWidget(title)
        layout.addWidget(description)
        layout.addLayout(row)
        self.quality_group.buttonClicked.connect(lambda button: self._set_stream_quality(button.text()))
        self._sync_stream_quality_access()
        return section

    def _sync_stream_quality_access(self):
        if not hasattr(self, "quality_buttons"):
            return
        allowed = bool(self.bilibili_cookies.get("SESSDATA")) and self.account_is_vip
        item = self.quality_buttons["HiRes"]
        item.setEnabled(allowed)
        item.setToolTip("优先选择 HiRes，不可用时自动播放最高可用音质" if allowed else "需登录并确认有效 B 站大会员")
        selected = self._preferred_stream_quality
        if selected == "HiRes" and not allowed:
            selected = DEFAULT_STREAM_QUALITY
        self.quality_buttons[selected].setChecked(True)
        self._apply_stream_quality(selected)

    def _set_stream_quality(self, quality: str):
        if quality not in STREAM_QUALITIES:
            return
        if quality == "HiRes" and not (self.account_is_vip and self.bilibili_cookies.get("SESSDATA")):
            self._sync_stream_quality_access()
            return
        self._preferred_stream_quality = quality
        self.settings.setValue("playback/stream_quality", quality)
        self.quality_buttons[quality].setChecked(True)
        self._apply_stream_quality(quality)

    def _apply_stream_quality(self, quality: str):
        if self.stream_quality == quality:
            return
        self.stream_quality = quality
        if hasattr(self, "playback_status"):
            self._set_playback_status(self._current_playback_status, detail=self._playback_status_detail)
        if self._next_audio_prefetch is not None:
            self._next_audio_prefetch.cancel()
            self._next_audio_prefetch = None
        self._clear_preloaded_audio()
        if self.active_play_id is not None:
            self._schedule_next_audio_prefetch()

    @staticmethod
    def _make_settings_separator() -> QFrame:
        separator = QFrame()
        separator.setObjectName("settingsSeparator")
        separator.setFixedHeight(1)
        return separator

    def _make_skin_section(self) -> QWidget:
        section = QWidget()
        section.setObjectName("settingsSection")
        section.setAutoFillBackground(False)
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(0, 12, 0, 12)
        section_layout.setSpacing(10)

        title = QLabel("皮肤")
        title.setObjectName("settingsSectionTitle")
        description = SettingsDetailLabel("选择默认样式或 Excel 工作簿样式。")
        self.settings_skin_description = description
        description.setObjectName("settingsDescription")
        section_layout.addWidget(title)
        section_layout.addWidget(description)

        self.skin_option_group = QButtonGroup(self)
        self.skin_option_group.setExclusive(True)
        self.skin_buttons: dict[str, QToolButton] = {}
        self.default_skin_button = self._make_skin_option(
            "default",
            "默认皮肤",
            _make_skin_preview_icon(),
        )
        self.excel_skin_button = self._make_skin_option(
            "excel",
            "Excel",
            _make_excel_skin_preview_icon(),
        )
        self.skin_buttons[self.skin].setChecked(True)

        options = QHBoxLayout()
        options.addWidget(self.default_skin_button, 0, Qt.AlignmentFlag.AlignLeft)
        options.addWidget(self.excel_skin_button, 0, Qt.AlignmentFlag.AlignLeft)
        options.addStretch(1)
        section_layout.addLayout(options)
        return section

    def _make_skin_option(self, skin: str, label: str, icon: QIcon) -> QToolButton:
        button = SettingsOptionTile()
        button.setObjectName("skinOptionTile")
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setIcon(icon)
        button.setIconSize(QSize(96, 52))
        button.setText(label)
        button.setAccessibleName(label)
        button.setCheckable(True)
        self._size_settings_tile(button, excel=False)
        button.clicked.connect(
            lambda checked=False, selected_skin=skin: self._set_skin(
                selected_skin
            )
        )
        self.skin_option_group.addButton(button)
        self.skin_buttons[skin] = button
        return button

    def _make_taskbar_icon_section(self) -> QWidget:
        section = QWidget()
        section.setObjectName("settingsSection")
        section.setAutoFillBackground(False)
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(0, 12, 0, 12)
        section_layout.setSpacing(10)

        title = QLabel("软件图标")
        title.setObjectName("settingsSectionTitle")
        description = SettingsDetailLabel("选择后若不生效请重启软件。")
        self.settings_taskbar_description = description
        description.setObjectName("settingsDescription")
        section_layout.addWidget(title)
        section_layout.addWidget(description)

        self.taskbar_icon_buttons: dict[str, QToolButton] = {}
        self.taskbar_icon_group = QButtonGroup(self)
        self.taskbar_icon_group.setExclusive(True)
        self._taskbar_icon_arrangement = None
        self.taskbar_icon_container = QWidget()
        self.taskbar_icon_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        grid_container = QVBoxLayout(self.taskbar_icon_container)
        grid_container.setContentsMargins(0, 0, 0, 0)
        grid_container.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.taskbar_icon_grid = QGridLayout()
        self.taskbar_icon_grid.setContentsMargins(0, 0, 0, 0)
        self.taskbar_icon_grid.setSpacing(10)
        grid_container.addLayout(self.taskbar_icon_grid)
        grid_container.setAlignment(self.taskbar_icon_grid, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.taskbar_icon_add_button = OutlinedToolButton()
        self.taskbar_icon_add_button.setObjectName("taskbarIconAdd")
        self.taskbar_icon_add_button.setText("+")
        self.taskbar_icon_add_button.setToolTip("上传本地图片作为任务栏图标")
        self._size_settings_tile(self.taskbar_icon_add_button, excel=False)
        self.taskbar_icon_add_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.taskbar_icon_add_button.clicked.connect(
            self._choose_custom_taskbar_icon
        )
        for source, label, filename in self.TASKBAR_ICON_PRESETS:
            icon = QIcon(str(_asset_path("assets", "taskbar_icons", filename)))
            self._add_taskbar_icon_tile(source, label, icon)

        if self._custom_taskbar_icon_path and Path(
            self._custom_taskbar_icon_path
        ).is_file():
            self._add_custom_taskbar_icon_tile(self._custom_taskbar_icon_path)

        selected_button = self.taskbar_icon_buttons.get(self._taskbar_icon_source)
        if selected_button is None:
            selected_button = self.taskbar_icon_buttons["current"]
        selected_button.setChecked(True)

        self._position_taskbar_icon_tiles()
        section_layout.addWidget(self.taskbar_icon_container)
        return section

    def _add_taskbar_icon_tile(
        self, source: str, label: str, icon: QIcon
    ) -> QToolButton:
        button = SettingsOptionTile()
        button.setObjectName("taskbarIconTile")
        if hasattr(self, "button_pointer_state"):
            button.installEventFilter(self.button_pointer_state)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setIcon(icon)
        button.setIconSize(QSize(48, 48))
        button.setText(label)
        button.setCheckable(True)
        self._size_settings_tile(button, excel=False)
        button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        button.clicked.connect(
            lambda checked=False, selected_source=source:
                self._select_taskbar_icon(selected_source)
        )
        self.taskbar_icon_group.addButton(button)
        self.taskbar_icon_buttons[source] = button
        self._position_taskbar_icon_tiles()
        return button

    def _add_custom_taskbar_icon_tile(self, image_path: str):
        icon = QIcon(image_path)
        button = self.taskbar_icon_buttons.get("custom")
        if button is None:
            button = self._add_taskbar_icon_tile("custom", "自定义", icon)
        else:
            button.setIcon(icon)
        button.setProperty("iconPath", image_path)
        self._position_taskbar_icon_tiles()

    def _position_taskbar_icon_tiles(self):
        buttons = (*self.taskbar_icon_buttons.values(), self.taskbar_icon_add_button)
        excel = hasattr(self, "settings_excel_cells") and self.settings_views.currentIndex() == 1
        if excel:
            placements = self._excel_taskbar_icon_placements(len(buttons))
        else:
            available = self.taskbar_icon_container.width()
            spacing = self.taskbar_icon_grid.horizontalSpacing()
            capacity = (available + spacing) // (_SETTINGS_TILE_WIDTH + spacing)
            columns = max(1, min(len(buttons), capacity))
            placements = tuple(divmod(index, columns) for index in range(len(buttons)))
        arrangement = (excel, placements)
        if arrangement == self._taskbar_icon_arrangement:
            return
        self._taskbar_icon_arrangement = arrangement
        for button in buttons:
            self._size_settings_tile(button, excel)
        while self.taskbar_icon_grid.count():
            self.taskbar_icon_grid.takeAt(0)
        if excel:
            extra_rows = placements[-1][0] - self.settings_taskbar_row
            end_of_icons = self.settings_taskbar_row + 4
            cells = {
                widget: (row + extra_rows if row >= end_of_icons else row, column, rows, columns)
                for widget, (row, column, rows, columns) in self.settings_excel_controls.items()
            }
            cells.update(zip(buttons, placements))
            row_heights = (ExcelSheetStack.cell_height,) * (self.settings_excel_row_count + extra_rows)
            self.settings_excel_cells.set_cells(cells, row_heights=row_heights)
        else:
            for button, (row, column) in zip(buttons, placements):
                self.taskbar_icon_grid.addWidget(button, row, column)
        for button in buttons:
            button.show()
        if not excel:
            self.taskbar_icon_container.setFixedHeight(self.taskbar_icon_grid.minimumSize().height())

    def _excel_taskbar_icon_placements(self, count):
        edges = self.settings_excel_cells.column_edges
        row = self.settings_taskbar_row
        span = (len(edges) - 1) // count
        columns = range(0, span * count, max(1, span))
        if span and all(edges[column + span] - edges[column] > _SETTINGS_TILE_WIDTH for column in columns):
            return tuple((row, column, 4, span) for column in columns)

        first_end = bisect_right(edges, _SETTINGS_TILE_WIDTH)
        if first_end == len(edges):
            # The settings panel can have a provisional width before it is shown.
            return tuple((row + 4 * line, 3 * col, 4, 3)
                         for line, col in (divmod(index, 4) for index in range(count)))

        column = 0
        placements = []
        for _ in range(count):
            end = bisect_right(edges, edges[column] + _SETTINGS_TILE_WIDTH)
            if end == len(edges):
                row += 4
                column, end = 0, first_end
            placements.append((row, column, 4, end - column))
            column = end
        return tuple(placements)

    @staticmethod
    def _size_settings_tile(button, excel):
        if excel:
            button.setMinimumSize(0, 0)
            button.setMaximumSize(16777215, 16777215)
        else:
            button.setFixedSize(_SETTINGS_TILE_WIDTH, _SETTINGS_TILE_HEIGHT)

    def _make_shortcuts_section(self) -> QWidget:
        section = QWidget()
        section.setObjectName("settingsSection")
        section.setAutoFillBackground(False)
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(0, 12, 0, 12)
        section_layout.setSpacing(10)

        heading = QHBoxLayout()
        title = QLabel("快捷键")
        title.setObjectName("settingsSectionTitle")
        reset_button = OutlinedPushButton("恢复默认")
        self.settings_shortcut_reset = reset_button
        reset_button.clicked.connect(self._reset_shortcuts)
        heading.addWidget(title)
        heading.addStretch(1)
        heading.addWidget(reset_button)
        section_layout.addLayout(heading)

        description = SettingsDetailLabel("支持全局快捷键。")
        self.settings_shortcut_description = description
        description.setObjectName("settingsDescription")
        section_layout.addWidget(description)

        self.shortcut_editors: dict[str, ShortcutEditor] = {}
        self.settings_shortcut_labels = {}
        self._shortcut_sequences: dict[str, QKeySequence] = {}
        self._shortcuts: dict[str, QShortcut] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for index, (action, label_text) in enumerate(self.SHORTCUT_LABELS.items()):
            field_layout = QVBoxLayout()
            field_layout.setSpacing(4)
            label = QLabel(label_text)
            self.settings_shortcut_labels[action] = label
            editor = ShortcutEditor()
            editor.setMaximumSequenceLength(1)
            editor.setMinimumWidth(140)
            saved = self.settings.value(
                f"shortcuts/{action}",
                self.SHORTCUT_DEFAULTS[action],
                type=str,
            )
            editor.setKeySequence(QKeySequence(saved))
            editor.keySequenceChanged.connect(
                lambda sequence, shortcut_action=action: self._on_shortcut_changed(
                    shortcut_action, sequence
                )
            )
            field_layout.addWidget(label)
            field_layout.addWidget(editor)
            grid.addLayout(field_layout, index // 2, index % 2)
            self.shortcut_editors[action] = editor
        section_layout.addLayout(grid)
        return section

    def apply_saved_taskbar_icon(self):
        if self._taskbar_icon_source == "custom":
            try:
                self._custom_taskbar_icon_path = self._cache_custom_taskbar_icon(
                    self._custom_taskbar_icon_path
                )
                self.settings.setValue("appearance/custom_taskbar_icon_path", self._custom_taskbar_icon_path)
                self.settings.sync()
                self._add_custom_taskbar_icon_tile(self._custom_taskbar_icon_path)
            except (OSError, ValueError, RuntimeError) as exc:
                logging.getLogger("echoplay.ui").warning("Could not cache saved taskbar icon: %s", exc)
        error = self._apply_taskbar_icon(
            self._taskbar_icon_source, self._custom_taskbar_icon_path
        )
        if error is None:
            logging.getLogger("echoplay.ui").info("Restored taskbar icon: source=%s", self._taskbar_icon_source)
            return

        logging.getLogger("echoplay.ui").error(
            "Could not apply saved taskbar icon: %s", error
        )
        QMessageBox.warning(self, "任务栏图标设置失败", error)
        # A transient startup failure must not erase the user's saved choice.

    def _choose_custom_taskbar_icon(self):
        initial_path = self._custom_taskbar_icon_path
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择任务栏图标图片",
            initial_path,
            "图标图片 (*.ico *.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not file_path:
            return
        self._select_taskbar_icon("custom", file_path)

    def _select_taskbar_icon(self, source: str, image_path: str = ""):
        try:
            if source == "custom":
                button = self.taskbar_icon_buttons.get("custom")
                image_path = image_path or (
                    button.property("iconPath") if button is not None else ""
                ) or self._custom_taskbar_icon_path
                image_path = self._cache_custom_taskbar_icon(image_path)
            error = self._apply_taskbar_icon(source, image_path)
        except (OSError, ValueError, RuntimeError) as exc:
            error = str(exc)
        if error is not None:
            logging.getLogger("echoplay.ui").warning(
                "Could not apply taskbar icon source %s: %s", source, error
            )
            QMessageBox.warning(self, "任务栏图标设置失败", error)
            current_button = self.taskbar_icon_buttons.get(
                self._taskbar_icon_source
            )
            if current_button is not None:
                current_button.setChecked(True)
            return

        self._taskbar_icon_source = source
        self._custom_taskbar_icon_path = image_path if source == "custom" else ""
        if source == "custom":
            self._add_custom_taskbar_icon_tile(image_path)
        self.taskbar_icon_buttons[source].setChecked(True)
        self.settings.setValue("appearance/taskbar_icon_source", source)
        if source == "custom":
            self.settings.setValue(
                "appearance/custom_taskbar_icon_path", image_path
            )
        else:
            self.settings.remove("appearance/custom_taskbar_icon_path")
        self.settings.sync()
        logging.getLogger("echoplay.ui").info("Saved taskbar icon: source=%s", source)

    def _taskbar_shell_metadata(self, image):
        icon = image.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        digest = hashlib.sha256(icon.constBits()).hexdigest()[:24]
        directory = self.store.path.parent / "icons"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"shell-{digest}.ico"
        if not path.exists():
            output = QSaveFile(str(path))
            if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(output.errorString())
            if not icon.save(output, "ICO"):
                output.cancelWriting()
                raise OSError("无法保存 Windows 任务栏图标。")
            if not output.commit():
                raise OSError(output.errorString())
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).resolve().parents[2] / "main.py"))
        return str(path), f"EchoPlay.Desktop.{digest}", subprocess.list2cmdline(command)

    def _cache_custom_taskbar_icon(self, image_path: str) -> str:
        image = QImageReader(image_path).read()
        if image.isNull():
            raise ValueError("无法读取自定义图标图片。")
        digest = hashlib.sha256()
        digest.update(f"{image.width()}:{image.height()}:{image.format()}".encode())
        digest.update(image.constBits())
        directory = self.store.path.parent / "icons"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"taskbar-{digest.hexdigest()[:24]}.png"
        output = QSaveFile(str(path))
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        if not image.save(output, "PNG"):
            output.cancelWriting()
            raise OSError("保存自定义图标失败。")
        if not output.commit():
            raise OSError(output.errorString())
        return str(path)

    def _apply_taskbar_icon(self, source: str, image_path: str = "") -> str | None:
        icon_handle = None
        try:
            if source == "custom":
                reader = QImageReader(image_path)
                image = reader.read()
                if image.isNull():
                    return f"无法读取所选图片：{reader.errorString()}"
            else:
                filename = next(
                    (
                        preset_filename
                        for preset_source, _, preset_filename
                        in self.TASKBAR_ICON_PRESETS
                        if preset_source == source
                    ),
                    None,
                )
                if filename is None:
                    return f"未知的任务栏图标选项：{source}"
                image = QImageReader(
                    str(_asset_path("assets", "taskbar_icons", filename))
                ).read()
                if image.isNull():
                    return f"无法读取预设图标：{filename}"
            icon_handle = _create_windows_icon(image)

            old_icon_handle = self._taskbar_icon_handle
            window_handle = int(self.winId())
            identity = self._taskbar_shell_metadata(image)
            set_taskbar_identity(window_handle, *identity)
            _set_taskbar_large_icon(window_handle, icon_handle)
            self._taskbar_shell_identity = identity
            self._taskbar_shell_hwnd = window_handle
            self._taskbar_icon_handle = icon_handle
            if old_icon_handle:
                self._destroy_windows_icon(old_icon_handle)
            return None
        except (OSError, ValueError, RuntimeError) as exc:
            if icon_handle:
                self._destroy_windows_icon(icon_handle)
            return str(exc)

    def _refresh_taskbar_icon(self):
        # Reapply ICON_BIG after Qt processes window events. Leave Qt's own
        # icon and ICON_SMALL (the title bar) unchanged.
        if self._taskbar_icon_handle:
            try:
                window_handle = int(self.winId())
                if self._taskbar_shell_identity and self._taskbar_shell_hwnd != window_handle:
                    set_taskbar_identity(window_handle, *self._taskbar_shell_identity)
                    self._taskbar_shell_hwnd = window_handle
                _set_taskbar_large_icon(window_handle, self._taskbar_icon_handle)
            except OSError as exc:
                logging.getLogger("echoplay.ui").warning("Could not refresh taskbar identity: %s", exc)

    @staticmethod
    def _destroy_windows_icon(icon_handle: int):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = ctypes.c_int
        user32.DestroyIcon(ctypes.c_void_p(icon_handle))

    def _setup_shortcuts(self):
        app = QApplication.instance()
        self._global_shortcuts = None
        self._shortcut_editing = False
        actions = {
            "previous": self.play_previous,
            "next": self.play_next,
            "play_pause": self.toggle_play_pause,
            "minimize": self._toggle_window_minimized,
        }
        for action, callback in actions.items():
            sequence = self.shortcut_editors[action].keySequence()
            shortcut = QShortcut(sequence, self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(callback)
            self._shortcuts[action] = shortcut
            self._shortcut_sequences[action] = sequence
            self.shortcut_editors[action].conflictChanged.connect(self.excel_control_borders.update)
        if app.platformName() == "windows":
            self._global_shortcuts = WindowsGlobalShortcuts(app)
            app.focusChanged.connect(self._update_shortcut_editing)
            app.applicationStateChanged.connect(self._update_shortcut_editing)
            for action in actions:
                self._sync_global_shortcut(action)

    def _update_shortcut_editing(self, *_):
        if self._global_shortcuts is None:
            return
        focus = QApplication.focusWidget()
        editing = (
            QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive
            and focus is not None
            and any(focus is editor or editor.isAncestorOf(focus)
                    for editor in self.shortcut_editors.values())
        )
        if editing != self._shortcut_editing:
            self._shortcut_editing = editing
            for action in self._shortcuts:
                self._sync_global_shortcut(action)

    def _sync_global_shortcut(self, action, *, validate_while_editing=False):
        registry = self._global_shortcuts
        if registry is None:
            return
        registry.unregister(action)
        shortcut = self._shortcuts[action]
        if self._shortcut_editing and not validate_while_editing:
            shortcut.setEnabled(False)
            return
        sequence = self._shortcut_sequences[action]
        callback = None if self._shortcut_editing else shortcut.activated.emit
        registration = registry.register(action, sequence, callback)
        shortcut.setEnabled(not self._shortcut_editing and not registration.registered)
        editor = self.shortcut_editors[action]
        editor.set_windows_conflict(registration.conflict)
        editor.setToolTip(
            "Windows 无法注册此组合键，仅在 EchoPlay 窗口内生效。"
            if not sequence.isEmpty() and not registration.registered else ""
        )

    def _release_global_shortcuts(self):
        if self._global_shortcuts is not None:
            self._global_shortcuts.close()
            self._global_shortcuts = None

    def _on_shortcut_changed(self, action: str, sequence: QKeySequence):
        for other_action, other_sequence in self._shortcut_sequences.items():
            if other_action == action or other_sequence.isEmpty() or sequence.isEmpty():
                continue
            if (
                sequence.matches(other_sequence)
                != QKeySequence.SequenceMatch.NoMatch
            ):
                editor = self.shortcut_editors[action]
                editor.blockSignals(True)
                editor.setKeySequence(self._shortcut_sequences[action])
                editor.blockSignals(False)
                QMessageBox.warning(
                    self,
                    "快捷键冲突",
                    f"该快捷键已用于“{self.SHORTCUT_LABELS[other_action]}”，未保存。",
                )
                return

        self._shortcut_sequences[action] = sequence
        self._shortcuts[action].setKey(sequence)
        self._sync_global_shortcut(action, validate_while_editing=True)
        self.settings.setValue(
            f"shortcuts/{action}",
            sequence.toString(QKeySequence.SequenceFormat.PortableText),
        )

    def _reset_shortcuts(self):
        for action, default in self.SHORTCUT_DEFAULTS.items():
            self.shortcut_editors[action].setKeySequence(QKeySequence(default))

