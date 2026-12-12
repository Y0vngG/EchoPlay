from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QSizePolicy

from echoplay.ui.widgets import ExcelSheetStack
from echoplay.ui.icons import WINDOW_CLOSE_RED, _make_control_icon


class ThemeMixin:
    def _sync_library_sidebar_highlight(self):
        active = self.page_stack.currentWidget() is self.library_tab
        for widget in (self.library_playlist_list, *self.library_browse_modes.buttons()):
            if widget.property("libraryPageActive") == active:
                continue
            widget.setProperty("libraryPageActive", active)
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()
        self.library_playlist_list.viewport().update()

    def _apply_theme(self):
        excel = self.skin == "excel"
        search_layout_changed = self.search_tab.currentIndex() != int(excel)
        self._excel_column_geometry = None
        colors = self._theme_colors()
        self._outline_colors = colors
        dark = self.theme == "dark"
        shortcut_conflict = "#ff797f" if dark else "#bb2030"
        excel_outline = "#bdbdbd" if dark else "#202020"
        caption_hover = ("#21262b" if dark else "#fcfcfd") if excel else colors["hover"]
        sidebar_surface = colors["panel"] if dark else colors["window"]
        content_surface = colors["window"] if dark else colors["panel"]
        self.library_items.setProperty("coverColor", colors["cover"])
        self.library_items.setProperty("activeRowColor", QColor(colors["badge"]))
        for listing in (self.results, self.history_results, self.creator_results, self.favorite_results,
                        self.subscription_list):
            listing.setProperty("excelCells", excel)
            listing.setProperty("sheetColor", colors["panel"])
            listing.setProperty("gridColor", colors["border"])
            listing.setProperty("textColor", colors["foreground"])
        self.library_items.setProperty("excelCells", excel)
        self.library_items.setProperty("sheetColor", colors["panel"])
        self.library_items.setProperty("gridColor", colors["border"])
        self.library_items.setProperty("rowHoverColor", colors["hover_color"])
        self.library_items.viewport().update()
        self.excel_ribbon.set_theme(self.theme)
        self.excel_ribbon.setVisible(excel)
        self.excel_headers.setVisible(excel)
        if not excel:
            self.excel_top_padding.setFixedHeight(0)
        for sheet in (self.excel_headers, self.excel_transport, self.settings_excel_cells):
            sheet.setProperty("excelGridColor", colors["border"])
            sheet.update()
        self.excel_playback_info.setProperty("gridColor", colors["border"])
        self.excel_playback_info.update()
        self.excel_row_header.setVisible(excel)
        self.page_stack.setMinimumHeight(0)
        for row_header in (self.excel_first_row_number, self.excel_row_header, self.excel_playback_row_header):
            row_header.setProperty("excelSheetColor", colors["window"])
            row_header.setProperty("excelGridColor", colors["border"])
            row_header.setProperty("excelTextColor", colors["muted"])
            row_header.update()
        self._update_excel_sheet_content_minimum_height()
        target_layout = self.excel_sheet_content_layout if excel else self.body_layout
        if target_layout.indexOf(self.sidebar) < 0:
            target_layout.insertWidget(int(excel), self.sidebar)
            self.sidebar.show()
        if not excel:
            self._apply_default_sidebar_width()
            for button in self.library_browse_modes.buttons():
                button.setMinimumWidth(0)
                button.setMaximumWidth(16777215)
        self.sidebar.set_worksheet_grid(excel, colors["border"])
        self.sidebar_layout.setContentsMargins(*((0, 0, 0, 0) if excel else (10, 12, 10, 8)))
        self.sidebar_layout.setSpacing(0 if excel else 3)
        for spacing in (self.sidebar_section_spacing, self.sidebar_list_spacing):
            spacing.changeSize(0, 0 if excel else 6)
        self.sidebar_separator.setVisible(not excel)
        self.library_playlist_sidebar.layout().setSpacing(0 if excel else 4)
        mode_inset = 0 if excel else 1
        self.library_mode_layout.setContentsMargins(mode_inset, mode_inset, mode_inset, mode_inset)
        self.add_playlist_button.setFixedHeight(ExcelSheetStack.cell_height if excel else 32)
        title_bar = self.window_title_bar
        self._configure_excel_caption(excel)
        brand_layout = self.sidebar_layout
        if title_bar is not None:
            title_bar.brand_area.setVisible(not excel)
            title_bar.brand_area.setFixedWidth(self.sidebar.width())
            brand_layout = title_bar.brand_layout
            title_bar.apply_theme(colors["foreground"])
        if not excel and brand_layout.indexOf(self.sidebar_brand) < 0:
            brand_layout.insertWidget(0, self.sidebar_brand)
        self.sidebar_brand.setVisible(not excel)
        brand_height = title_bar.height() if title_bar is not None else 40
        self.sidebar_brand.setFixedHeight(28 if excel else brand_height)
        self.sidebar_brand.layout().setContentsMargins(6, 0, 0, 0)
        self.root_layout.setContentsMargins(0, 0, 0, 0)
        self.root_layout.setSpacing(0)
        if excel:
            self._update_excel_ribbon_display_size()
        for button in self.navigation_group.buttons():
            button.setFixedHeight(ExcelSheetStack.cell_height if excel else 38)
            button.setIconSize(QSize(18, 18) if excel else QSize(22, 22))
        self._set_excel_history_page(excel)
        self._set_subscription_layout(excel)
        self.creator_grid.setContentsMargins(*(0, 0, 0, 0) if excel else (18, 12, 18, 12))
        if not excel:
            self.creator_grid.set_column_edges(None)
        self.history_status.setMinimumHeight(ExcelSheetStack.cell_height if excel else 0)
        self.history_status.setMaximumHeight(ExcelSheetStack.cell_height if excel else 16777215)
        self._set_excel_search_page(excel)
        self.chart_back.setIcon(_make_control_icon("back", QColor(colors["foreground"])))
        self.chart_back.setFixedHeight(ExcelSheetStack.cell_height if excel else 32)
        if excel:
            self.chart_back.setMinimumWidth(0)
            self.chart_back.setMaximumWidth(16777215)
        self.music_charts.apply_skin(excel)
        self.search_status.setVisible(
            self._active_chart != "music" and (
                not excel or not self.results.count() or self._active_chart == "bilibili"
                or self._search_manual_retry_page is not None
            )
        )
        self._set_excel_library_page(excel)
        if excel:
            self.settings_cache_clear.setMinimumWidth(0)
        self._set_excel_settings(excel)
        for area in (self.results, self.history_results, self.creator_results, self.favorite_results, self.library_items,
                     self.subscription_list,
                     self.library_playlist_list, self.settings_excel_scroll,
                     self.excel_content_scroll_area):
            area.set_worksheet_scroll(excel)
        self.library_playlist_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if excel else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        if self.playback_layout_stack.currentIndex() != int(excel):
            self._set_playback_layout(excel)
        self._sync_library_sidebar_highlight()
        self.playback_cover.setVisible(not excel)
        for area in (self.results, self.history_results, self.creator_results, self.favorite_results,
                     self.library_items, self.subscription_list, self.settings_excel_scroll):
            area.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOn if excel else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
        self.add_playlist_button.setIcon(
            QIcon() if excel else _make_control_icon("playlist_add", QColor(colors["foreground"]))
        )
        self.library_filter.setMinimumHeight(
            ExcelSheetStack.cell_height if excel else 0
        )
        self.library_filter.setMaximumHeight(
            ExcelSheetStack.cell_height if excel else 16777215
        )
        self.library_filter.setMaximumWidth(16777215 if excel else 280)
        self._update_library_playlist_rows()
        for search_input in (self.search_input, self.history_search_input, self.creator_search_input):
            search_input.setMinimumHeight(ExcelSheetStack.cell_height if excel else 0)
            search_input.setMaximumHeight(ExcelSheetStack.cell_height if excel else 16777215)
        self.search_button.setMinimumHeight(
            ExcelSheetStack.cell_height if excel else 0
        )
        self.search_button.setMaximumHeight(
            ExcelSheetStack.cell_height if excel else 16777215
        )
        self.search_button.setSizePolicy(
            QSizePolicy.Policy.Ignored if excel else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.search_button.setMinimumWidth(0 if excel else 72)
        self.search_button.setMaximumWidth(16777215 if excel else 72)
        self.search_button.setText("搜索" if excel else "")
        self.search_button.setIcon(QIcon() if excel else _make_control_icon("search", QColor("#ffffff")))
        self.search_button.setIconSize(QSize(20, 20))
        self.search_history_popup.delete_button.setIcon(
            _make_control_icon("close", QColor(colors["muted"])))
        search_popup_style = f"""
            QListView#recentSearchKeywords {{
                background: {colors['panel']}; color: {colors['foreground']};
                border: 1px solid {colors['border']};
                border-radius: {0 if excel else 10}px;
                padding: 4px 0;
            }}
            QListView::item {{ min-height: 28px; padding: 0 36px 0 8px; }}
            QLabel#recentSearchTitle {{ color: {colors['muted']}; }}
            QToolButton#recentSearchClearButton {{
                color: {colors['accent']}; background: transparent;
                border: none; border-radius: 4px; padding: 2px 4px;
            }}
            QToolButton#recentSearchClearButton:hover {{
                background: {colors['hover']};
            }}
            QToolButton#recentSearchDeleteButton {{
                color: {colors['muted']}; background: transparent;
                border: none; border-radius: 4px; padding: 0; font-size: 18px;
            }}
            QToolButton#recentSearchDeleteButton[pointerHover="true"] {{
                color: {colors['accent']}; background: {colors['hover']};
            }}
            QListView::item:hover {{
                background: {colors['hover']}; color: {colors['foreground']};
            }}
            QListView::item:selected,
            QListView::item:selected:hover {{ background: {colors['accent']}; color: #ffffff; }}
        """
        self.search_history_popup.setStyleSheet(search_popup_style)
        self._suggestion_popup.setStyleSheet(search_popup_style)
        self.search_status.setMinimumHeight(
            ExcelSheetStack.cell_height if excel else 0
        )
        self.search_input.setPlaceholderText("搜索关键词，或粘贴 B 站视频链接")
        self.search_input.setToolTip(
            "输入关键词或粘贴 B 站视频链接" if excel else ""
        )
        self.page_stack.setProperty("excelGridEnabled", excel)
        self.page_stack.setProperty("excelSheetColor", colors["panel"])
        self.page_stack.setProperty("excelGridColor", colors["border"])
        self.page_stack.update()
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("无法应用主题：QApplication 尚未初始化。")
        palette = app.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(colors["window"]))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(colors["foreground"]))
        palette.setColor(QPalette.ColorRole.Base, QColor(colors["panel"]))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors["window"]))
        palette.setColor(QPalette.ColorRole.Text, QColor(colors["foreground"]))
        palette.setColor(QPalette.ColorRole.Button, QColor(colors["panel"]))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors["foreground"]))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(colors["accent"]))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.Link, QColor(colors["accent"]))
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(colors["muted"]))
        app.setPalette(palette)
        playing_page_pixmap = QPixmap(16, 16)
        playing_page_pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(playing_page_pixmap)
        painter.fillRect(0, 0, 3, 16, QColor(colors["accent"]))
        painter.end()
        self.playing_page_icon = QIcon(playing_page_pixmap)
        excel_search_button_color = colors["accent"]
        stylesheet = f"""
            QWidget#mainRoot {{
                background-color: {colors["window"]};
                color: {colors["foreground"]};
                font-family: "Segoe UI";
                font-size: 14px;
            }}
            QLabel#brandTitle {{
                color: {colors["foreground"]};
                font-size: 19px;
                font-weight: 700;
            }}
            QLabel#chartTitle {{
                font-size: 18px;
                font-weight: 600;
            }}
            QListWidget#chartBoards, QTableView#chartSongs {{
                background: {colors["panel"]};
                color: {colors["foreground"]};
                padding: 0;
                border: none;
                gridline-color: {colors["border"]};
                outline: none;
            }}
            QListWidget#chartBoards::item {{
                padding: 0 8px;
                height: {"28px" if excel else "36px"};
                border-radius: {"0" if excel else "6px"};
            }}
            QTableView#chartSongs::item {{
                padding: 0 8px;
                border: none;
            }}
            QListWidget#chartBoards::item:disabled, QTableView#chartSongs QHeaderView::section {{
                background: {colors["panel"]};
                color: {colors["muted"]};
                padding: 0 8px;
                height: 32px;
                border: none;
            }}
            QListWidget#chartBoards::item:hover {{
                background: {colors["hover"]};
            }}
            QListWidget#chartBoards::item:selected, QTableView#chartSongs::item:selected {{
                background: {colors["badge"]};
                font-weight: 600;
                color: {colors["accent"]};
            }}
            QTableView#chartSongs::item:selected:first {{
                border-top-left-radius: {"0" if excel else "6px"};
                border-bottom-left-radius: {"0" if excel else "6px"};
            }}
            QTableView#chartSongs::item:selected:last {{
                border-top-right-radius: {"0" if excel else "6px"};
                border-bottom-right-radius: {"0" if excel else "6px"};
            }}
            QFrame#appSidebar {{
                background-color: {sidebar_surface};
                border: none;
                border-right: 1px solid {colors["border"]};
            }}
            QFrame#windowTitleBar {{
                background-color: {"transparent" if excel else content_surface};
                border: none;
            }}
            QFrame#windowTitleBrand {{
                background-color: {sidebar_surface};
                border: none;
                border-right: 1px solid {colors["border"]};
            }}
            QToolButton#windowTitleButton, QToolButton#windowCloseButton {{
                background-color: transparent;
                border: none;
                padding: 0;
            }}
            QToolButton#windowTitleButton[pointerHover="true"] {{
                background-color: {caption_hover};
            }}
            QToolButton#windowTitleButton:pressed {{
                background-color: {colors["badge"]};
            }}
            QToolButton#windowCloseButton[pointerHover="true"] {{
                background-color: {WINDOW_CLOSE_RED};
            }}
            QFrame#sidebarSeparator {{
                background-color: {colors["border"]};
                border: none;
            }}
            QPushButton {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 10px;
                padding: 9px 14px;
            }}
            QPushButton[pixelOutline="true"] {{ border-color: transparent; }}
            QPushButton:disabled {{ color: {colors["muted"]}; }}
            QPushButton#settingsManagementAction {{ text-align: center; }}
            QPushButton#chartBackButton {{
                padding: 0;
                border-radius: {"0" if excel else "10px"};
            }}
            QPushButton#chartBackButton:hover, QPushButton#chartBackButton:pressed {{
                background: {colors["hover"]};
            }}
            QPushButton#videoUploaderLink {{
                background: transparent;
                color: {colors["muted"]};
                border: none;
                padding: 0;
            }}
            QPushButton#videoUploaderLink[pointerHover="true"] {{
                text-decoration: underline;
            }}
            QLabel#creatorAvatar {{
                background: {colors["cover"]};
                color: {colors["muted"]};
                border-radius: {0 if excel else 30}px;
                font-size: 22px;
            }}
            QListWidget#creatorSubscriptions {{
                background: {colors["panel"]};
                border: none;
                border-radius: 0;
                padding: 0;
            }}
            QListWidget#creatorSubscriptions::item {{
                padding: 0 8px;
            }}
            QListWidget#creatorSubscriptions::item:hover,
            QListWidget#creatorSubscriptions[keyboardHighlight="true"]::item:selected:focus {{
                background: {colors["hover"]};
                color: {colors["foreground"]};
            }}
            QFrame#searchResultRow[pointerHover="true"],
            QFrame#searchResultRow[menuHighlight="true"] {{
                background-color: {colors["hover"]};
            }}
            QLabel#subscriptionAvatar {{
                background: {colors["cover"]};
                color: {colors["muted"]};
                border-radius: 20px;
            }}
            QLabel#subscriptionName {{
                font-weight: 600;
            }}
            QPushButton#searchResultAddButton {{
                color: {colors["accent"]};
                font-size: 22px;
                font-weight: 500;
                padding: 4px 12px;
            }}
            QPushButton#searchResultAddButton[pointerHover="true"],
            QPushButton#searchResultAddButton:pressed {{
                color: {colors["accent"]};
                background-color: {colors["hover"]};
            }}
            QToolButton#taskbarIconTile, QToolButton#taskbarIconAdd {{
                background-color: transparent;
                color: {colors["foreground"]};
                border: 1px solid transparent;
                border-radius: 14px;
                padding: 8px;
            }}
            QToolButton#skinOptionTile {{
                background-color: transparent;
                color: {colors["foreground"]};
                border: 1px solid transparent;
                border-radius: 14px;
                padding: 8px;
            }}
            QToolButton#taskbarIconTile:checked,
            QToolButton#skinOptionTile:checked {{
                background-color: {colors["hover"]};
            }}
            QToolButton#taskbarIconTile[pointerHover="true"]:!checked,
            QToolButton#taskbarIconAdd[pointerHover="true"],
            QToolButton#skinOptionTile[pointerHover="true"]:!checked {{
                background-color: {colors["hover"]};
            }}
            QToolButton#taskbarIconAdd {{
                color: {colors["accent"]};
                font-size: 34px;
            }}
            QFrame#libraryBrowseModes {{
                background-color: {sidebar_surface};
                border: 1px solid {colors["border"]};
                border-radius: 9px;
            }}
            QPushButton#libraryBrowseMode {{
                background-color: transparent;
                color: {colors["muted"]};
                border: none;
                outline: none;
                border-radius: 8px;
                padding: 0 4px;
            }}
            QPushButton#libraryBrowseMode[pointerHover="true"] {{
                color: {colors["foreground"]};
                background-color: {colors["hover"]};
            }}
            QPushButton#libraryBrowseMode:checked {{
                color: {colors["foreground"]};
                font-weight: 600;
            }}
            QPushButton#libraryBrowseMode[libraryPageActive="true"]:checked {{
                background-color: {colors["badge"]};
            }}
            QPushButton#playlistAddButton {{
                background-color: transparent;
                color: {colors["foreground"]};
                border: 1px solid transparent;
                outline: none;
                border-radius: 5px;
                text-align: left;
                padding: 0 12px;
            }}
            QPushButton#playlistAddButton[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QPushButton#navigationTab {{
                background-color: transparent;
                color: {colors["foreground"]};
                border: none;
                outline: none;
                border-radius: 6px;
                font-size: 14px;
                text-align: left;
                padding: 0 13px;
            }}
            QPushButton#navigationTab[pointerHover="true"] {{
                background-color: {colors["hover"]};
                color: {colors["foreground"]};
            }}
            QPushButton#navigationTab:checked {{
                background-color: {colors["badge"]};
                font-weight: 600;
            }}
            QPushButton#playbackControlButton {{
                min-width: 32px;
                min-height: 32px;
                padding: 0;
                border: 1px solid transparent;
                background-color: transparent;
                border-radius: 8px;
            }}
            QPushButton#playbackControlButton[pointerHover="true"],
            QPushButton#playbackControlButton[keyboardFocus="true"]:focus {{
                background-color: {colors["hover"]};
            }}
            QPushButton#playbackControlButton[primaryTransport="true"] {{
                min-width: 40px;
                min-height: 40px;
                background-color: {colors["accent"]};
                border-radius: 21px;
            }}
            QPushButton#playbackControlButton[primaryTransport="true"]:disabled {{
                background-color: {colors["badge"]};
            }}
            QToolButton#volumeButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 9px;
                padding: 4px;
            }}
            QToolButton#volumeButton[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QToolButton#playbackOrderButton, QToolButton#playbackSpeedButton, QToolButton#playbackQueueButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 9px;
                padding: 4px;
            }}
            QToolButton#playbackSpeedButton {{
                color: {colors["muted"]};
                font-size: 11px;
                font-weight: 600;
                padding: 0;
            }}
            QToolButton#playbackOrderButton[pointerHover="true"],
            QToolButton#playbackSpeedButton[pointerHover="true"],
            QToolButton#playbackSpeedButton[keyboardFocus="true"]:focus,
            QToolButton#playbackQueueButton[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QToolButton#playbackOrderButton:checked {{
                background-color: {colors["hover"]};
            }}
            QFrame#playbackQueuePopup {{
                background-color: {colors["panel"]};
                border: 1px solid {colors["border"]};
                border-radius: 12px;
            }}
            QListWidget#playbackQueueTracks {{
                border: none;
                padding: 0;
            }}
            QListWidget#playbackQueueTracks::item:focus {{
                background-color: {colors["hover"]};
            }}
            QPushButton#searchButton {{
                background-color: {colors["accent"]};
                color: #ffffff;
                font-weight: 600;
            }}
            QPushButton#searchButton[pointerHover="true"] {{
                background-color: {colors["accent"]};
            }}
            QLineEdit, QListWidget, QComboBox, QPlainTextEdit#playlistImportText {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 10px;
                padding: 8px 10px;
            }}
            QComboBox#playlistDestination {{
                combobox-popup: 0;
                padding-right: 30px;
            }}
            QComboBox#playlistDestination[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QComboBox#playlistDestination::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 28px;
                border: none;
                background: transparent;
            }}
            QListView#playlistDestinationOptions {{
                background: {colors["panel"]};
                color: {colors["foreground"]};
                border: none;
                padding: 4px;
                outline: none;
            }}
            QListView#playlistDestinationOptions::item {{
                min-height: 28px;
                padding: 0 8px;
                border: none;
                border-radius: {0 if excel else 5}px;
            }}
            QListView#playlistDestinationOptions::item:hover {{
                background-color: {colors["hover"]};
                color: {colors["foreground"]};
            }}
            QLineEdit#searchInput {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 10px;
                padding: 8px 10px;
            }}
            QLineEdit#artistSearchInput {{
                border-radius: {0 if excel else 10}px;
                padding: 0 4px;
            }}
            QLineEdit:focus, QKeySequenceEdit:focus {{
                border-color: {colors["accent"]};
            }}
            QKeySequenceEdit QLineEdit:focus,
            QKeySequenceEdit QLineEdit[windowsConflict="true"] {{
                border-color: transparent;
            }}
            QLabel#shortcutConflictHint {{
                color: {shortcut_conflict};
                background: transparent;
            }}
            QProgressBar#playlistImportProgress {{
                color: {colors["foreground"]};
                background-color: {colors["progress_unplayed"]};
                border: 1px solid {colors["border"]};
                border-radius: {0 if excel else 4}px;
                text-align: center;
            }}
            QProgressBar#playlistImportProgress::chunk {{
                background-color: {colors["accent"]};
                border-radius: {0 if excel else 3}px;
            }}
            QSlider::groove:horizontal {{
                height: 6px;
                background-color: {colors["progress_track"]};
                border: 1px solid {colors["border"]};
                border-radius: 3px;
            }}
            QSlider::sub-page:horizontal {{
                background-color: {colors["accent"]};
                border-radius: 3px;
            }}
            QSlider::add-page:horizontal {{
                background-color: {colors["progress_unplayed"]};
                border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                width: 14px;
                margin: -5px 0;
                background-color: {colors["panel"]};
                border: 2px solid {colors["accent"]};
                border-radius: 7px;
            }}
            QListView {{
                outline: none;
            }}
            QListWidget::item:hover, QListWidget::item:selected:hover {{
                background-color: {colors["hover"]};
            }}
            QListWidget::item:selected {{
                background-color: transparent;
                border: none;
                outline: none;
            }}
            QListWidget#biliFavoriteFolders,
            QListWidget#biliFavoriteFolders::item,
            QListWidget#playlistImportPreview,
            QListWidget#playlistImportPreview::item {{
                background-color: {colors["panel"]};
            }}
            QListWidget#playlistImportPreview {{
                selection-color: {colors["foreground"]};
            }}
            QListWidget#playlistImportPreview::item {{
                color: {colors["foreground"]};
            }}
            QListWidget#biliFavoriteFolders::item {{
                color: {colors["foreground"]};
                min-height: 24px;
                padding: 2px 6px;
            }}
            QListWidget#biliFavoriteFolders::item:hover,
            QListWidget#playlistImportPreview::item:hover {{
                background-color: {colors["hover"]};
            }}
            QListWidget#biliFavoriteFolders::indicator,
            QListWidget#playlistImportPreview::indicator {{
                width: 16px;
                height: 16px;
                image: none;
                background-color: transparent;
                border: none;
            }}
            QListWidget#searchResults::item:hover,
            QListWidget#searchResults::item:selected:hover {{
                background-color: transparent;
            }}
            QListWidget#searchResultPages {{
                selection-color: {colors["foreground"]};
            }}
            QListWidget#libraryPlaylistList::item:selected {{
                background-color: transparent;
                color: {colors["foreground"]};
                border-radius: 5px;
            }}
            QListWidget#libraryPlaylistList::item:hover,
            QListWidget#libraryPlaylistList::item:selected:hover {{
                background-color: {colors["hover"]};
            }}
            QListWidget#libraryPlaylistList[libraryPageActive="true"]::item:selected {{
                background-color: {colors["badge"]};
            }}
            QListWidget#libraryPlaylistList,
            QListWidget#libraryItems,
            QListWidget#searchResults {{
                background-color: transparent;
                border: none;
                padding: 0;
            }}
            QListWidget#libraryPlaylistList {{
                outline: none;
            }}
            QListWidget#libraryPlaylistList::item {{
                min-height: 30px;
                border: none;
                border-radius: 5px;
                padding: 0 8px 0 11px;
            }}
            QStackedWidget#pageStack {{
                background-color: {content_surface};
                border: none;
            }}
            QWidget#searchPage, QWidget#libraryPage, QWidget#settingsPage {{
                background-color: transparent;
            }}
            QWidget#settingsContent, QWidget#settingsSection,
            QScrollArea#settingsScrollArea,
            QScrollArea#settingsScrollArea QWidget#qt_scrollarea_viewport {{
                background-color: transparent;
            }}
            QLabel#pageTitle, QLabel#settingsTitle {{
                color: {colors["foreground"]};
                font-size: 24px;
                font-weight: 700;
            }}
            QLabel#pageSubtitle, QLabel#settingsDescription {{
                color: {colors["muted"]};
            }}
            QLabel#excelSearchStatusCell {{
                color: {colors["muted"]};
            }}
            QFrame#settingsSeparator {{
                background-color: {colors["border"]};
                border: none;
            }}
            QLabel#settingsSectionTitle, QLabel#discoveryHeading {{
                color: {colors["foreground"]};
                font-size: 20px;
                font-weight: 600;
            }}
            QLabel#settingsAccount {{
                color: {colors["foreground"]};
                font-size: 18px;
                font-weight: 600;
            }}
            QLabel#accountAvatar {{
                background-color: {colors["badge"]};
                color: {colors["accent"]};
                border-radius: 20px;
                font-size: 16px;
                font-weight: 600;
            }}
            QFrame#playbackBar {{
                background-color: {sidebar_surface};
                border: none;
                border-top: 1px solid {colors["border"]};
            }}
            QLabel#playbackCover {{
                background-color: {colors["cover"]};
                color: {colors["muted"]};
                border-radius: 4px;
            }}
            QLabel#mutedText, QLabel#videoPublishedDate {{ color: {colors["muted"]}; }}
            QLabel#coverPlaceholder {{
                background-color: {colors["cover"]};
                color: {colors["muted"]};
            }}
            QLabel#collectionBadge {{
                background-color: {colors["badge"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                padding: 2px 7px;
                font-size: 11px;
            }}
            QLabel#libraryNotification {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 10px;
                font-size: 13px;
            }}
            QMenu {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                padding: 4px;
            }}
            QMenu::item {{
                min-height: 20px;
                padding: 7px 28px 7px 12px;
                margin: 2px 4px;
                border: 1px solid transparent;
                border-radius: 6px;
            }}
            QMenu::item:selected {{
                background-color: {colors["hover"]};
                border-color: transparent;
            }}
            QMenu#playbackRateMenu::indicator {{
                image: none;
                width: 0;
            }}
            QMenu::separator {{
                height: 1px;
                background-color: {colors["border"]};
                margin: 4px 8px;
            }}
            """
        if excel:
            stylesheet += f"""
            QWidget#mainRoot {{
                font-family: "Aptos", "Segoe UI";
                font-size: 13px;
            }}
            QLabel#brandTitle {{
                font-size: 16px;
                font-weight: 600;
            }}
            QLabel#excelSettingsHeading, QLabel#excelSheetTitle {{
                color: {colors["foreground"]};
                font-size: 14px;
                font-weight: 600;
            }}
            QFrame#appSidebar {{
                background-color: {colors["panel"]};
                border: none;
            }}
            QFrame#libraryBrowseModes {{
                background-color: {colors["panel"]};
                border: none;
                border-radius: 0;
            }}
            QPushButton#libraryBrowseMode, QPushButton#playlistAddButton {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: none;
                border-radius: 0;
                padding: 0 4px;
            }}
            QListWidget#libraryPlaylistList::item:selected {{
                border-radius: 0;
            }}
            QPushButton#libraryBrowseMode {{
                text-align: center;
            }}
            QPushButton#playlistAddButton {{
                text-align: center;
            }}
            QPushButton#libraryBrowseMode[pointerHover="true"], QPushButton#playlistAddButton[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QListWidget#libraryPlaylistList::item {{
                background-color: {colors["panel"]};
                border-radius: 0;
                border: none;
                min-height: 0;
                padding: 0 4px;
            }}
            QPushButton {{
                border-radius: 0;
                padding: 6px 10px;
            }}
            QPushButton#navigationTab {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: none;
                border-radius: 0;
                font-size: 12px;
                font-weight: 400;
                padding: 0 6px;
            }}
            QPushButton#navigationTab[pointerHover="true"] {{
                background-color: {colors["hover"]};
                color: {colors["foreground"]};
            }}
            QPushButton#navigationTab:checked {{
                background-color: {colors["hover"]};
                color: {colors["accent"]};
                font-weight: 600;
            }}
            QPushButton#searchButton,
            QPushButton#searchButton[pointerHover="true"],
            QPushButton#searchButton:pressed {{
                background-color: {excel_search_button_color};
                color: #ffffff;
                border: none;
                padding: 0 10px;
            }}
            QLineEdit#searchInput {{
                border-radius: 0;
                border: none;
                padding: 0 10px;
            }}
            QPushButton#playbackControlButton,
            QToolButton#volumeButton,
            QToolButton#playbackQueueButton,
            QToolButton#playbackSpeedButton,
            QToolButton#playbackOrderButton {{
                background-color: {colors["panel"]};
                border: none;
                border-radius: 0;
                min-width: 0;
                min-height: 0;
                padding: 0;
            }}
            QPushButton#playbackControlButton[primaryTransport="true"] {{
                min-width: 0;
                min-height: 0;
                background-color: {colors["panel"]};
                border: none;
                border-radius: 0;
            }}
            QPushButton#playbackControlButton[primaryTransport="true"]:disabled {{
                background-color: {colors["panel"]};
            }}
            QPushButton#playbackControlButton[pointerHover="true"],
            QPushButton#playbackControlButton[keyboardFocus="true"]:focus,
            QToolButton#volumeButton[pointerHover="true"],
            QToolButton#volumeButton[keyboardFocus="true"]:focus,
            QToolButton#playbackQueueButton[pointerHover="true"],
            QToolButton#playbackQueueButton[keyboardFocus="true"]:focus,
            QToolButton#playbackSpeedButton[pointerHover="true"],
            QToolButton#playbackSpeedButton[keyboardFocus="true"]:focus,
            QToolButton#playbackOrderButton[pointerHover="true"],
            QToolButton#playbackOrderButton[keyboardFocus="true"]:focus,
            QToolButton#playbackOrderButton:checked {{
                background-color: {colors["hover"]};
            }}
            QWidget#excelSettingsCells QPushButton,
            QWidget#excelSettingsCells QToolButton,
            QWidget#excelSettingsCells QKeySequenceEdit,
            QWidget#excelSettingsCells QKeySequenceEdit QLineEdit {{
                border: none;
                border-radius: 0;
                padding: 0 8px;
            }}
            QWidget#excelSettingsCells QToolButton,
            QWidget#excelSettingsCells QToolButton:checked,
            QWidget#excelSettingsCells QKeySequenceEdit {{
                background-color: transparent;
                padding: 0;
            }}
            QWidget#excelSettingsCells QToolButton[pointerHover="true"],
            QWidget#excelSettingsCells QToolButton[keyboardFocus="true"]:focus,
            QWidget#excelSettingsCells QPushButton[pointerHover="true"]:enabled,
            QWidget#excelSettingsCells QPushButton:pressed:enabled,
            QWidget#excelSettingsCells QPushButton[keyboardFocus="true"]:focus:!checked:enabled {{
                background-color: {colors["hover"]};
            }}
            QWidget#excelSettingsCells QPushButton#streamQualityOption:checked:enabled {{
                background-color: {colors["accent"]};
            }}
            QLineEdit, QListWidget, QComboBox, QKeySequenceEdit, QPlainTextEdit#playlistImportText {{
                border-radius: 0;
                border: 1px solid {colors["border"]};
            }}
            QLineEdit:focus, QKeySequenceEdit:focus {{
                border-color: {colors["accent"]};
            }}
            QComboBox#playbackOrderCombo {{
                border-radius: 0;
            }}
            QStackedWidget#pageStack {{
                background-color: {colors["panel"]};
                border: 1px solid {colors["border"]};
                border-radius: 0;
            }}
            QFrame#playbackBar {{
                background-color: {colors["window"]};
                border: none;
                border-radius: 0;
            }}
            QFrame#excelPlaybackDivider {{
                background-color: {excel_outline};
                border: none;
            }}
            QWidget#excelTopPadding {{
                background-color: {colors["window"]};
            }}
            QFrame#excelPlaybackInfo {{
                background-color: {colors["panel"]};
                border: none;
            }}
            QFrame#playbackQueuePopup {{
                border-radius: 0;
            }}
            QFrame#settingsSeparator {{
                background-color: {colors["border"]};
            }}
            QLabel#excelRibbonImage {{
                background-color: {colors["window"]};
                border: none;
            }}
            QWidget#excelRowHeader, QLabel#excelColumnHeader {{
                background-color: {colors["window"]};
                color: {colors["muted"]};
                font-size: 11px;
            }}
            QWidget#excelSearchView {{
                background-color: transparent;
            }}
            QLabel#excelSearchTitleCell {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: none;
                font-size: 14px;
                font-weight: 600;
            }}
            QLabel#excelSearchStatusCell {{
                background-color: {colors["panel"]};
                border: none;
                padding: 3px 8px;
            }}
            QLabel#excelSearchBlankCell {{
                background-color: {colors["panel"]};
            }}
            QListWidget#searchResults {{
                background-color: transparent;
                border: none;
                padding: 0;
            }}
            QListWidget#searchResults::item {{
                border-bottom: none;
            }}
            QWidget#searchResultContainer,
            QFrame#searchResultRow {{
                background-color: transparent;
            }}
            QFrame#searchResultRow {{
                background-color: {colors["panel"]};
                border: none;
            }}
            QPushButton#searchResultAddButton {{
                background-color: transparent;
                color: {colors["accent"]};
                border: none;
                border-radius: 0;
                padding: 0 4px;
                font-size: 22px;
            }}
            QPushButton#searchResultAddButton[pointerHover="true"] {{
                background-color: {colors["hover"]};
            }}
            QPushButton#searchResultAddButton:pressed {{
                background-color: {colors["hover"]};
                color: {colors["accent"]};
            }}
            QFrame#searchResultRow QWidget#searchCoverCell {{
                background-color: transparent;
            }}
            QWidget#searchResultContainer {{
                background-color: {colors["panel"]};
            }}
            QListWidget#searchResultPages {{
                background-color: {colors["panel"]};
                border: none;
                border-left: 1px solid transparent;
                padding: 0;
            }}
            QListWidget#searchResultPages::item {{
                padding: 0 4px;
                border-bottom: none;
            }}
            QStackedWidget#pageStack {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#excelContentScrollArea {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#excelContentScrollArea QWidget#qt_scrollarea_viewport {{
                background-color: transparent;
            }}
            QListWidget {{
                background-color: transparent;
            }}
            QListWidget::viewport {{
                background-color: transparent;
            }}
            QListWidget::item {{
                border-bottom: 1px solid {colors["border"]};
            }}
            QListWidget#chartBoards::item, QListWidget#chartBoards::item:disabled {{
                height: 27px;
                border-bottom: 1px solid {colors["border"]};
            }}
            QTableView#chartSongs QHeaderView::section {{
                height: 26px;
                border-top: 1px solid {colors["border"]};
                border-right: 1px solid {colors["border"]};
                border-bottom: 1px solid {colors["border"]};
            }}
            QWidget#excelLibraryView {{
                background-color: transparent;
            }}
            QLabel#excelLibraryTitleCell,
            QLabel#excelLibraryBlankCell {{
                background-color: {colors["panel"]};
                border: none;
            }}
            QLabel#excelLibraryTitleCell {{
                color: {colors["foreground"]};
                font-size: 14px;
                font-weight: 600;
                padding-left: 4px;
            }}
            QLineEdit#libraryFilter {{
                border: none;
                padding: 0 4px;
            }}
            """
        stylesheet += f"""
            QPushButton#streamQualityOption {{
                border-radius: {0 if excel else 8}px;
            }}
            QPushButton#streamQualityOption:checked {{
                background-color: {colors["accent"]};
                color: #ffffff;
                font-weight: 600;
            }}
            QPushButton#streamQualityOption:disabled {{
                background-color: {colors["window"]};
                color: {colors["muted"]};
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background-color: {colors["scroll_track"]};
                border: none;
                margin: 0;
            }}
            QScrollBar:vertical {{ width: 14px; }}
            QScrollBar:horizontal {{ height: 14px; }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background-color: {colors["scroll_handle"]};
                border: 2px solid {colors["scroll_track"]};
                border-radius: {2 if excel else 6}px;
            }}
            QScrollBar::handle:vertical {{ min-height: 28px; }}
            QScrollBar::handle:horizontal {{ min-width: 28px; }}
            QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{
                background-color: {colors["scroll_hover"]};
            }}
            QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed {{
                background-color: {colors["scroll_pressed"]};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: none;
            }}
            QListWidget#libraryPlaylistList QScrollBar:vertical {{
                background-color: {sidebar_surface};
                width: 6px;
            }}
            QListWidget#libraryPlaylistList QScrollBar::handle:vertical {{
                background-color: {colors["muted"]};
                border: 1px solid {sidebar_surface};
                border-radius: 3px;
            }}
            QListWidget#libraryPlaylistList QScrollBar::handle:vertical:hover {{
                background-color: {colors["scroll_hover"]};
            }}
            QListWidget#libraryPlaylistList QScrollBar::handle:vertical:pressed {{
                background-color: {colors["scroll_pressed"]};
            }}
            QAbstractScrollArea::corner {{ background-color: {colors["scroll_track"]}; }}
        """
        stylesheet += f"""
            QLineEdit[pixelOutline="true"],
            QComboBox[pixelOutline="true"],
            QLineEdit#searchInput[pixelOutline="true"],
            QLineEdit#libraryFilter[pixelOutline="true"] {{
                border-color: transparent;
            }}
            QPushButton#searchButton:disabled {{
                background-color: {colors["border"]};
                color: {colors["muted"]};
            }}
        """
        self.setStyleSheet(stylesheet)
        if not excel:
            speed = self.playback_speed_button
            speed.ensurePolished()
            metrics = speed.fontMetrics()
            widest = max(metrics.horizontalAdvance(action.text()) for action in self.playback_rate_actions.values())
            speed.setFixedWidth(max(speed.height(), widest + 12))
            self.chart_back.setFixedWidth(self.discovery_title.sizeHint().width())
            self.settings_cache_clear.setMinimumWidth(self.settings_export_button.sizeHint().width())
        self.progress_slider.setStyleSheet(f"""
            QToolTip {{
                background-color: {colors["panel"]};
                color: {colors["foreground"]};
                border: 1px solid {colors["border"]};
                border-radius: {0 if excel else 6}px;
                padding: 4px 8px;
            }}
        """)
        self.excel_control_borders.setProperty("controlBorderColor", excel_outline)
        self.excel_control_borders.setProperty("gridColor", colors["border"])
        self.excel_control_borders.setProperty("selectionBorderColor", colors["accent"])
        self.excel_control_borders.setProperty("shortcutConflictColor", shortcut_conflict)
        self.excel_control_borders.setVisible(excel)
        if excel:
            self.excel_control_borders.raise_()
        self.library_items.doItemsLayout()
        self.library_columns.update()
        for item_id, item in self.search_result_row_items.items():
            container = self.search_result_containers[item_id]
            container.set_excel(excel, colors["border"])
            if search_layout_changed:
                container.layout().setSpacing(0 if excel else 6)
                page_list = self.search_result_page_lists.get(item_id)
                if page_list is not None and page_list.rendered_pages is not None:
                    self._size_collection_page_list(page_list)
            self._update_search_result_item_size(item)
        self._refresh_sidebar_logo()
        self._refresh_navigation_icons()
        self._refresh_subscription_button()
        if self.page_stack.currentWidget() is self.subscriptions_tab:
            self._refresh_subscriptions()
        else:
            self._render_subscription_badges()
        self._refresh_track_control_icons()
        self._refresh_play_pause_icon()
        self._refresh_volume_icon()
        self._refresh_playback_order_icons()
        self._refresh_playback_rate_selection()
        self._update_library_playing_indicator()
        self.results.viewport().update()
        self.history_results.viewport().update()
        self.favorite_results.viewport().update()
        self._sync_excel_grid_columns()

