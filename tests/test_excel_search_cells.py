import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from collections import Counter
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, QSize, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QStyle, QStyleOptionFrame, QStyleOptionToolButton

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.widgets import SearchResultRow
from echoplay.ui.window_frame import WindowsWindowFrame


class ExcelSearchCellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          cls.directory.name)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setOrganizationName("EchoPlayCellTests")
        cls.app.setApplicationName("ExcelSearchCells")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def settle(self):
        for _ in range(3):
            self.app.processEvents()

    def assert_single_sidebar_boundary(self, window, widget):
        origin = widget.mapTo(window, QPoint())
        image = window.grab().toImage()
        colors = {
            window._theme_colors()["border"],
            window.excel_control_borders.property("controlBorderColor"),
            window.excel_control_borders.property("selectionBorderColor"),
        }
        scale = image.devicePixelRatio()
        right = round(origin.x() * scale)
        left = right - 1
        for row in range(0, widget.height(), 28):
            y = int((origin.y() + row + 5.5) * scale)
            if row + 5 >= widget.height() or y >= image.height():
                continue
            self.assertIn(image.pixelColor(left, y).name(), colors, y)
            self.assertNotIn(image.pixelColor(right, y).name(), colors, y)

    def test_library_click_only_highlights_the_row_while_pointer_is_over_it(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            tracks = [Track(f"BV{title}", title, "Artist", "03:00", "", "") for title in ("A", "B")]
            store.add_tracks(tracks)
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                    patch.object(MainWindow, "_start_worker"):
                window = MainWindow(store)
            try:
                window.page_stack.setCurrentWidget(window.library_tab)
                window.show()
                listing = window.library_items
                viewport = listing.viewport()

                def pixel(point):
                    pixmap = viewport.grab()
                    return pixmap.toImage().pixelColor(point * pixmap.devicePixelRatio())

                for skin in ("default", "excel"):
                    window._set_skin(skin)
                    for theme in ("light", "dark"):
                        with self.subTest(skin=skin, theme=theme):
                            window._set_theme(theme)
                            self.settle()
                            listing.set_active_track(tracks[1].playlist_id)
                            QTest.mouseMove(window.search_nav_button, window.search_nav_button.rect().center())
                            self.settle()
                            first, playing = (listing.visualItemRect(listing.item(i)) for i in (0, 1))
                            point = first.center()
                            marker = QPoint(playing.left() + 2, playing.center().y())
                            background = pixel(point)
                            playing_marker = pixel(marker)
                            self.assertEqual(playing_marker.name(), window._theme_colors()["accent"])
                            if skin == "excel":
                                image = viewport.grab().toImage()
                                scale = image.devicePixelRatio()
                                for y in range(playing.top() + 2, playing.bottom() - 2):
                                    for x in range(playing.left() + 5, playing.left() + 9):
                                        self.assertEqual(image.pixelColor(round(x * scale), round(y * scale)), background)
                            QTest.mouseMove(viewport, point)
                            QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point)
                            self.settle()
                            self.assertNotEqual(pixel(point), background)
                            self.assertEqual(listing.selectedItems(), [listing.item(0)])

                            empty = QPoint(point.x(), playing.bottom() + 12)
                            QTest.mouseMove(viewport, empty)
                            self.settle()
                            self.assertEqual(pixel(point), background)
                            QTest.mouseMove(viewport, point)
                            self.settle()
                            self.assertNotEqual(pixel(point), background)

                            QTest.mouseMove(window.search_nav_button, window.search_nav_button.rect().center())
                            self.settle()
                            self.assertEqual(pixel(point), background)
                            self.assertEqual(listing.selectedItems(), [listing.item(0)])
                            self.assertEqual(pixel(marker), playing_marker)
            finally:
                window.close()

    def test_playlist_add_button_stays_in_sidebar_after_resize_and_skin_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch.object(MainWindow, "_start_worker"):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                try:
                    window.page_stack.setCurrentWidget(window.library_tab)
                    window.show()
                    for skin in ("default", "excel", "default"):
                        window._set_skin(skin)
                        for width in (973, 1280, 1501):
                            window.resize(width, 850)
                            self.settle()
                            button = window.add_playlist_button
                            self.assertTrue(button.isVisible())
                            self.assertTrue(window.sidebar.isAncestorOf(button))
                            self.assertEqual(button.text(), "新建歌单")
                            self.assertEqual(button.width(), window.library_playlist_list.width())
                            self.assertEqual(button.height(), 28 if skin == "excel" else 32)
                            self.assertFalse(window.library_playlist_list.verticalScrollBar().isVisible())
                    window._set_skin("excel")
                    window.search_nav_button.click()
                    def enter_playlist_name(dialog):
                        dialog.name_input.setText("侧栏歌单")
                        return 1

                    with patch("echoplay.ui.main_window.PlaylistCreateDialog.exec", enter_playlist_name):
                        window.add_playlist_button.click()
                    self.assertIs(window.page_stack.currentWidget(), window.library_tab)
                    self.assertEqual(window.library_playlist_list.currentItem().text(), "侧栏歌单")
                    self.assertEqual(window.store.list_playlists(), [
                        (window.selected_library_playlist_id, "侧栏歌单")
                    ])
                finally:
                    window.close()

    def test_headers_sidebar_playback_and_settings_follow_worksheet_cells(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch.object(MainWindow, "_start_worker"):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.show()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    for width in (800, 801, 1279, 980, 800):
                        window.resize(width, 700)
                        shared_edges = None
                        for open_page, sheet in (
                            (window.search_nav_button.click, window.excel_search_view),
                            (window.library_browse_modes.button(0).click, window.library_excel_view),
                            (window.settings_nav_button.click, window.settings_excel_cells),
                            (window.sidebar_history_button.click, window.excel_history_view),
                        ):
                            open_page()
                            self.settle()
                            self.assertEqual(window.width(), width)
                            header = window.excel_headers
                            transport = window.excel_transport
                            gutter = window.excel_row_header.width()
                            layout = sheet.layout()
                            if sheet is window.settings_excel_cells:
                                edges = sheet.column_edges
                            else:
                                title_row = 1 if sheet is window.excel_search_view else 0
                                cells = [layout.cellRect(title_row, column) for column in range(12)]
                                edges = tuple(cell.left() for cell in cells) + (cells[-1].right() + 1,)
                                for column in range(2, 12):
                                    self.assertEqual(layout.itemAtPosition(title_row, column).widget().geometry(),
                                                     cells[column])
                                self.assertEqual(layout.scroll_area.viewport().width(), edges[-1])
                            if sheet is window.excel_search_view:
                                self.assertEqual(layout.cellRect(0, 0).height(), 0)
                                self.assertEqual(window.search_button.geometry(), layout.cellRect(2, 8))
                                search_cells = layout.cellRect(2, 0).united(layout.cellRect(2, 7))
                                self.assertEqual(window.search_input.geometry(), search_cells)
                            sidebar_width = window.sidebar.width()
                            boundary = gutter + window.sidebar.property("firstColumnWidth")
                            self.assertEqual(header.column_edges,
                                             (0, gutter, boundary, *(gutter + sidebar_width + x for x in edges)))
                            if shared_edges is None:
                                shared_edges = header.column_edges
                            self.assertEqual(header.column_edges, shared_edges)
                            origin = header.mapTo(window, QPoint())
                            self.assertEqual(origin.x(), 0)
                            self.assertEqual([label.text() for label in window.excel_column_labels],
                                             list("ABCDEFGHIJKLMN"))
                            first_number = window.excel_first_row_number
                            gutter_numbers = window.excel_row_header
                            self.assertEqual((first_number.first_row, gutter_numbers.first_row), (1, 2))
                            self.assertEqual(first_number.font(), gutter_numbers.font())
                            self.assertEqual(first_number.width(), gutter_numbers.width())
                            self.assertEqual(first_number.mapTo(window, QPoint(0, first_number.height())),
                                             gutter_numbers.mapTo(window, QPoint()))
                            self.assertEqual(window.excel_row_header.mapTo(window, QPoint()).x(), origin.x())
                            modes = window.library_browse_modes.buttons()
                            self.assertEqual(sum(button.width() for button in modes), sidebar_width)
                            self.assertLessEqual(max(button.width() for button in modes)
                                                 - min(button.width() for button in modes), 1)
                            left = gutter
                            for button in modes:
                                self.assertEqual(button.mapTo(window, QPoint()).x(), left)
                                left += button.width()
                            self.assertEqual(transport.column_edges, edges)
                            self.assertEqual(transport.width(), edges[-1])
                            self.assertEqual(transport.mapTo(window, QPoint()).x(),
                                             sheet.mapTo(window, QPoint()).x())
                            first_row = header.mapTo(window, QPoint(0, 46)).y()
                            self.assertEqual(window.excel_row_header.mapTo(window, QPoint()).y(), first_row)
                            self.assertEqual(sheet.mapTo(window, QPoint()).y() % 28, first_row % 28)
                            self.assertEqual(window.sidebar.height() % 28, 0)
                            for index, control in enumerate((
                                window.search_nav_button, window.subscriptions_nav_button,
                                window.sidebar_history_button, window.settings_nav_button,
                            )):
                                self.assertEqual(control.height(), 28)
                                self.assertEqual(control.mapTo(window, QPoint()).y(),
                                                 first_row + index * 28)
                            self.assertEqual(window.library_browse_modes.button(0).mapTo(window, QPoint()).y(),
                                             first_row + 4 * 28)
                            self.assertEqual(window.library_playlist_list.mapTo(window, QPoint()).y(),
                                             first_row + 5 * 28)
                            panels = (transport, sheet) if sheet is window.settings_excel_cells else (transport,)
                            for panel in panels:
                                for control, cell in panel._cells.items():
                                    if not control.isHidden():
                                        self.assertTrue(panel.cell_rect(*cell).contains(control.geometry()),
                                                        (control.objectName(), control.geometry(), cell))
                            if sheet is window.settings_excel_cells:
                                bar = window.settings_excel_scroll.verticalScrollBar()
                                original = window.excel_row_header.mapTo(window, QPoint())
                                bar.setValue(41)
                                self.settle()
                                self.assertEqual(bar.value(), 28)
                                self.assertEqual(sheet.mapTo(window, QPoint()).y(), first_row - 28)
                                self.assertEqual(window.excel_row_header.mapTo(window, QPoint()), original)
                                bar.setValue(0)
                    first_image = window.excel_first_row_number.grab().toImage()
                    gutter_image = window.excel_row_header.grab().toImage()
                    border = window._theme_colors()["border"]
                    self.assertEqual(first_image.pixelColor(2, first_image.height() - 1).name(), border)
                    self.assertEqual(gutter_image.pixelColor(2, 0).name(), window._theme_colors()["window"])
                window._set_skin("default")
                self.settle()
                self.assertTrue(window.sidebar.isAncestorOf(window.library_playlist_list))
                self.assertFalse(window.settings_excel_cells.isVisible())
                self.assertLess(window.search_nav_button.y(), window.sidebar_history_button.y())
                self.assertLess(window.sidebar_history_button.y(), window.settings_nav_button.y())
                for button, page in ((window.sidebar_history_button, window.history_tab),
                                     (window.settings_nav_button, window.settings_tab)):
                    button.click()
                    self.assertIs(window.page_stack.currentWidget(), page)
            finally:
                window.close()

    def test_playback_status_stays_in_two_rows_at_every_width(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.show()
                for theme, divider_color in (("light", "#202020"), ("dark", "#bdbdbd")):
                    window._set_theme(theme)
                    status = window.playback_status
                    caption = "1080P · " + "等待音轨解析和缓冲数据" * 4
                    status.setText(caption)
                    for width, height in ((1000, 650), (window.minimumWidth(), 711), (1400, 805)):
                        window.resize(width, height)
                        self.settle()
                        self.assertTrue(status.isVisible())
                        self.assertIs(status.parentWidget(), window.playback_info)
                        self.assertTrue(window.playback_info.rect().contains(status.geometry()))
                        self.assertEqual(status.text(), caption)
                        self.assertFalse(status.grab().isNull())
                        worksheet = window.excel_row_header
                        row_numbers = window.excel_playback_row_header
                        divider = window.excel_playback_divider
                        self.assertEqual(row_numbers.first_row, worksheet.first_row + worksheet.height() // 28)
                        self.assertEqual(row_numbers.height(), 2 * 28)
                        self.assertEqual(row_numbers.mapTo(window, QPoint()).x(),
                                         worksheet.mapTo(window, QPoint()).x())
                        self.assertEqual(divider.width(), window.centralWidget().width())
                        self.assertEqual(divider.height(), 3)
                        self.assertEqual(worksheet.mapTo(window, QPoint(0, worksheet.height())),
                                         divider.mapTo(window, QPoint()))
                        self.assertEqual(divider.mapTo(window, QPoint(0, divider.height())),
                                         row_numbers.mapTo(window, QPoint()))
                        image = divider.grab().toImage()
                        self.assertEqual(image.pixelColor(image.width() // 2, 0).name(), divider_color)
                window._set_skin("default")
                self.assertFalse(window.excel_playback_row_header.isVisible())
                self.assertFalse(window.excel_playback_divider.isVisible())
            finally:
                window.close()

    def test_excel_control_cells_have_shared_edges_and_full_playback_buttons(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.resize(1100, 750)
                window.show()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    for navigate, search_box in (
                        (window.search_nav_button, window.search_input),
                        (window.library_browse_modes.button(0), window.library_filter),
                    ):
                        navigate.click()
                        self.settle()
                        outlines = window.excel_control_borders
                        border = outlines.property("controlBorderColor")
                        accent = outlines.property("selectionBorderColor")
                        image = window.grab().toImage()
                        scale = image.devicePixelRatio()

                        def color_at(x, y, *, vertical_edge=False, horizontal_edge=False):
                            pixel_x = round((x + 1) * scale) - 1 if vertical_edge else int((x + 0.5) * scale)
                            pixel_y = round((y + 1) * scale) - 1 if horizontal_edge else int((y + 0.5) * scale)
                            return image.pixelColor(pixel_x, pixel_y).name()

                        for widget in (window.search_nav_button,
                                       window.library_browse_modes.button(0), search_box):
                            origin = widget.mapTo(window, QPoint())
                            x, y = origin.x(), origin.y()
                            self.assertEqual(color_at(x - 1, y + widget.height() // 2,
                                                      vertical_edge=True), border)
                            self.assertEqual(color_at(x + widget.width() - 1, y + widget.height() // 2,
                                                      vertical_edge=True), border)
                            self.assertEqual(color_at(x + widget.width() // 2, y - 1,
                                                      horizontal_edge=True), border)
                            self.assertEqual(color_at(x + widget.width() // 2, y + widget.height() - 1,
                                                      horizontal_edge=True), border)
                        sidebar = window.sidebar
                        start = sidebar.mapTo(window, QPoint())
                        boundary = start.x() + sidebar.width()
                        title_y = start.y() - 14
                        grid = window._theme_colors()["border"]
                        self.assertEqual(color_at(boundary - 1, title_y, vertical_edge=True), border)
                        self.assertNotIn(color_at(boundary - 2, title_y), (grid, border))
                        self.assertNotIn(color_at(boundary, title_y), (grid, border))
                        sample_x = start.x() + sidebar.width() * 3 // 4
                        self.assertEqual(color_at(sample_x, start.y() - 1, horizontal_edge=True), border)
                        self.assertNotIn(color_at(sample_x, start.y() - 2), (grid, border))
                        self.assertNotIn(color_at(sample_x, start.y()), (grid, border))
                        button = window.add_playlist_button
                        origin = button.mapTo(window, QPoint())
                        self.assertEqual(color_at(origin.x() + button.width() - 1,
                                                  origin.y() + button.height() - 1), accent)

                    transport = window.excel_transport
                    for button in (window.previous_button, window.play_pause_button, window.next_button,
                                   window.volume_button, window.repeat_button, window.shuffle_button,
                                   window.playback_speed_button,
                                   window.playback_queue_button):
                        self.assertEqual(button.geometry(),
                                         transport.cell_rect(*transport._cells[button]).adjusted(0, 0, -1, -1))
                    button = window.repeat_button
                    window._set_playback_order("列表循环")
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
                    self.assertTrue(button.isChecked())
                    self.assertEqual(window._selected_playback_order(), "单曲循环")
                window._set_skin("default")
                self.assertFalse(window.excel_control_borders.isVisible())
                self.assertEqual(window.play_pause_button.size(), QSize(42, 42))
            finally:
                window.close()

    def test_excel_window_resize_uses_whole_rows_and_keeps_the_opposite_edge(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.show()
                frame = WindowsWindowFrame.__new__(WindowsWindowFrame)
                frame.window = window
                for requested_height in (550, 653, 748):
                    window.resize(982, requested_height)
                    self.settle()
                    self.assertEqual(window.width(), 982)
                    self.assertEqual(window.height(), window._snap_excel_window_height(requested_height))
                    self.assertEqual(window.excel_content_scroll_area.height(), window.excel_row_header.height())
                    self.assertEqual(window.excel_row_header.height() % 28, 0)
                    self.assertGreaterEqual(window.height(), window.minimumHeight())

                ratio = window.devicePixelRatioF()
                proposed_height = round((window.height() + 30) * ratio)
                expected_height = round((window.height() + 28) * ratio)
                for edge in (3, 4, 5, 6, 7, 8):
                    bounds = wintypes.RECT(50, 60, 900, 60 + proposed_height)
                    self.assertTrue(frame._snap_resize_rect(bounds, edge))
                    self.assertEqual(bounds.bottom - bounds.top, expected_height)
                    self.assertEqual((bounds.left, bounds.right), (50, 900))
                    self.assertEqual(bounds.bottom if edge <= 5 else bounds.top,
                                     60 + proposed_height if edge <= 5 else 60)

                window.showMaximized()
                self.settle()
                self.assertTrue(window.isMaximized())
                self.assertEqual(window.excel_row_header.mapTo(window, QPoint(0, window.excel_row_header.height())),
                                 window.excel_playback_divider.mapTo(window, QPoint()))
                window.showFullScreen()
                self.settle()
                self.assertTrue(window.isFullScreen())
                self.assertEqual(window.excel_row_header.mapTo(window, QPoint(0, window.excel_row_header.height())),
                                 window.excel_playback_divider.mapTo(window, QPoint()))
                window.showNormal()
                self.settle()
                self.assertEqual(window.excel_top_padding.height(), 0)
                window._set_skin("default")
                window.resize(982, 653)
                self.settle()
                self.assertEqual(window.height(), 653)
            finally:
                window.close()

    def test_taskbar_icon_tiles_reflow_on_resize_and_keep_excel_cell_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                    patch.object(MainWindow, "_start_worker"):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window.settings_nav_button.click()
                window.show()
                selected = window.taskbar_icon_group.checkedButton()

                def assert_layout(width, expected_rows):
                    window.resize(width, 700)
                    self.settle()
                    buttons = (*window.taskbar_icon_buttons.values(), window.taskbar_icon_add_button)
                    self.assertEqual(window.width(), width)
                    self.assertEqual(tuple(Counter(button.y() for button in buttons).values()), expected_rows)
                    self.assertEqual(buttons, tuple(sorted(buttons, key=lambda button: (button.y(), button.x()))))
                    self.assertEqual(window.taskbar_icon_group.checkedButton(), selected)
                    for button in buttons:
                        self.assertTrue(button.isVisible())
                        bounds = button.parentWidget().rect()
                        self.assertTrue(bounds.contains(button.geometry()), (button.text(), bounds, button.geometry()))
                    for button in window.taskbar_icon_buttons.values():
                        self.assertEqual(button.iconSize(), QSize(48, 48))
                    if window.skin == "excel":
                        panel = window.settings_excel_cells
                        for button in buttons:
                            self.assertEqual(button.geometry(), panel.cell_rect_for(button).adjusted(0, 0, -1, -1))
                        return panel.height()
                    for button in buttons:
                        self.assertEqual(button.size(), QSize(112, 104))

                window._set_skin("default")
                assert_layout(800, (4, 2))
                assert_layout(980, (5, 1))
                assert_layout(1080, (6,))
                assert_layout(980, (5, 1))

                window._set_skin("excel")
                assert_layout(800, (4, 2))
                assert_layout(980, (6,))
                window._add_taskbar_icon_tile("custom", "自定义", selected.icon())
                two_row_height = assert_layout(980, (6, 1))
                one_row_height = assert_layout(1800, (7,))
                self.assertEqual(two_row_height - one_row_height, 4 * 28)
                assert_layout(800, (4, 3))

                window._set_skin("default")
                assert_layout(1200, (7,))
                assert_layout(1080, (6, 1))
                assert_layout(800, (4, 3))
            finally:
                window.close()

    def test_excel_settings_use_cell_borders_and_show_complete_shortcuts(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.resize(800, 1100)
                window.settings_nav_button.click()
                window.show()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    self.settle()
                    panel = window.settings_excel_cells
                    colors = window._theme_colors()
                    for editor in window.shortcut_editors.values():
                        field = editor.findChild(QLineEdit)
                        option = QStyleOptionFrame()
                        field.initStyleOption(option)
                        contents = field.style().subElementRect(QStyle.SubElement.SE_LineEditContents,
                                                                option, field)
                        self.assertGreaterEqual(contents.height(), field.fontMetrics().height())
                        self.assertGreater(contents.width(), field.fontMetrics().horizontalAdvance(field.text()))
                        self.assertEqual(option.lineWidth, 0)
                    for button in window.skin_buttons.values():
                        self.assertEqual(button.geometry(), panel.cell_rect_for(button).adjusted(0, 0, -1, -1))

                    first, second = list(window.taskbar_icon_buttons.values())[:2]
                    for selected, other in ((first, second), (second, first)):
                        selected.setChecked(True)
                        self.settle()
                        image = window.grab().toImage()
                        scale = image.devicePixelRatio()

                        def sample(point, *, vertical_edge=False, horizontal_edge=False):
                            x, y = point.x(), point.y()
                            pixel_x = round((x + 1) * scale) - 1 if vertical_edge else int((x + 0.5) * scale)
                            pixel_y = round((y + 1) * scale) - 1 if horizontal_edge else int((y + 0.5) * scale)
                            return image.pixelColor(pixel_x, pixel_y).name()

                        for button in (selected, window.excel_skin_button):
                            cell = panel.cell_rect_for(button)
                            top = panel.mapTo(window, QPoint(cell.center().x(), cell.top() - 1))
                            handle = panel.mapTo(window, cell.bottomRight())
                            self.assertEqual(sample(top), colors["accent"])
                            self.assertEqual(sample(handle), colors["accent"])
                        cell = panel.cell_rect_for(other)
                        edge = panel.mapTo(window, QPoint(cell.center().x(), cell.top() - 1))
                        self.assertEqual(sample(edge, horizontal_edge=True), colors["border"])
                        self.assertEqual(sample(edge + QPoint(0, 1)), colors["panel"])
                        option_button = window.quality_buttons["360P"]
                        cell = panel.cell_rect_for(option_button)
                        edge = panel.mapTo(window, QPoint(cell.right(), cell.center().y()))
                        self.assertEqual(sample(edge, vertical_edge=True), colors["border"])
                        self.assertEqual(sample(edge - QPoint(1, 0)), colors["panel"])
            finally:
                window.close()

    def test_discovery_cards_share_single_pixel_worksheet_edges(self):
        with tempfile.TemporaryDirectory() as directory, patch("echoplay.ui.main_window.load_session", return_value={}):
            window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.search_nav_button.click()
                window.show()
                for width in (977, 1120):
                    window.resize(width, 770)
                    self.settle()
                    colors = window._theme_colors()
                    for index, card in enumerate(window.discovery_cards):
                        card.setProperty("pointerHover", True)
                        image = window.grab().toImage()
                        scale = image.devicePixelRatio()
                        origin = card.mapTo(window, QPoint())
                        left, right = origin.x(), origin.x() + card.width()
                        top, bottom = origin.y(), origin.y() + card.height()
                        edges = window.excel_search_layout.column_edges
                        self.assertEqual(card.x(), edges[index * 4])
                        self.assertEqual(card.x() + card.width(), edges[index * 4 + 4])
                        for x, y, dx, dy in ((left, top + 8, 1, 0), (right, top + 8, 1, 0),
                                             (left + 8, top, 0, 1), (left + 8, bottom, 0, 1)):
                            samples = [image.pixelColor(round(x * scale) + i * dx,
                                                        round(y * scale) + i * dy).name()
                                       for i in range(-3, 3)]
                            self.assertEqual(samples.count(colors["accent"]), 1, samples)
                            self.assertNotIn(colors["border"], samples)
                        card.setProperty("pointerHover", False)
            finally:
                window.close()

    def test_horizontal_resize_moves_columns_by_one_and_keeps_grid_strokes_one_pixel(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.search_nav_button.click()
                window.resize(975, 700)
                window.show()
                self.settle()
                grid = window._theme_colors()["border"]
                previous = None
                for width in (*range(976, 1010), *range(1008, 975, -1)):
                    window.resize(width, window.height())
                    image = window.grab().toImage()
                    scale = image.devicePixelRatio()
                    headers = window.excel_headers
                    edges = headers.column_edges
                    self.assertEqual(edges[-1] + window.results.verticalScrollBar().width(), width)
                    if previous is not None:
                        direction = edges[-1] - previous[-1]
                        self.assertTrue(all(new - old in (0, direction) for new, old in zip(edges, previous)))
                    previous = edges
                    ruler_y = headers.mapTo(window, QPoint(0, 27)).y()
                    title_y = window.excel_search_view.mapTo(window, QPoint(0, 10)).y()
                    content_y = window.results.viewport().mapTo(window, QPoint(0, 9)).y()
                    for boundary in edges[-5:-1]:
                        near = round(boundary * scale)
                        vertical_lines = []
                        for y in (ruler_y, title_y, content_y):
                            pixel_y = int((y + 0.5) * scale)
                            hits = [x for x in range(near - 3, near + 2)
                                    if image.pixelColor(x, pixel_y).name() == grid]
                            self.assertEqual(len(hits), 1, (width, boundary, scale, hits))
                            vertical_lines.append(hits)
                        self.assertEqual(vertical_lines, vertical_lines[:1] * 3)
            finally:
                window.close()

    def test_excel_quality_highlights_immediately_and_settings_tiles_center_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.settings_nav_button.click()
                window.show()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    for width in (801, 1280):
                        window.resize(width, 950)
                        self.settle()
                        for quality in ("360P", "1080P"):
                            button = window.quality_buttons[quality]
                            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                            self.settle()
                            self.assertTrue(button.isChecked())
                            self.assertTrue(button.hasFocus())
                            image = button.grab().toImage()
                            self.assertEqual(image.pixelColor(5, 5).name(), window._theme_colors()["accent"])
                        hires = window.quality_buttons["HiRes"]
                        self.assertFalse(hires.isEnabled())
                        idle = hires.grab().toImage().pixelColor(5, 5)
                        point = hires.rect().center()
                        enter = QEnterEvent(QPointF(point), QPointF(hires.mapTo(window, point)),
                                            QPointF(hires.mapToGlobal(point)))
                        QApplication.sendEvent(hires, enter)
                        self.assertFalse(hires.property("pointerHover"))
                        self.assertEqual(hires.grab().toImage().pixelColor(5, 5), idle)
                        window.button_pointer_state._set_style_state(hires, "pointerHover", True)
                        self.assertEqual(hires.grab().toImage().pixelColor(5, 5), idle)
                        window.button_pointer_state._set_style_state(hires, "pointerHover", False)
                        for tile in (*window.taskbar_icon_buttons.values(), *window.skin_buttons.values()):
                            option = QStyleOptionToolButton()
                            tile.initStyleOption(option)
                            icon, text = tile._content_rects(option)
                            self.assertLessEqual(abs(icon.center().x() - text.center().x()), 1)
                            self.assertLessEqual(abs(icon.top() - (tile.height() - text.bottom() - 1)), 1)
                            self.assertEqual(text.top() - icon.bottom() - 1, 5)
                            # A move inside the tile must restore hover even without a new Enter.
                            QApplication.sendEvent(tile, QEvent(QEvent.Type.Leave))
                            point = tile.rect().center()
                            move = QMouseEvent(QEvent.Type.MouseMove, QPointF(point), QPointF(tile.mapToGlobal(point)),
                                               Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                               Qt.KeyboardModifier.NoModifier)
                            QApplication.sendEvent(tile, move)
                            self.assertTrue(tile.property("pointerHover"))
                            self.assertEqual(tile.grab().toImage().pixelColor(4, 4).name(),
                                             window._theme_colors()["hover"])
                            QApplication.sendEvent(tile, QEvent(QEvent.Type.Leave))
                        self.assertTrue(all(not button.toolTip() for button in window.skin_buttons.values()))
            finally:
                window.close()

    def test_excel_button_drag_out_clears_hover_and_cancels_click(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.settings_nav_button.click()
                window.login_button.hide()
                window.logout_button.show()
                window.resize(1100, 1100)
                window.show()
                self.settle()
                buttons = [window.logout_button, window.settings_shortcut_reset, window.quality_buttons["360P"],
                           window.taskbar_icon_buttons["excel"], window.default_skin_button,
                           window.search_nav_button, window.add_playlist_button, window.playback_queue_button]
                if window.window_title_bar is not None:
                    buttons.append(window.window_title_bar.close_button)
                for button in buttons:
                    with self.subTest(button=button.text() or button.objectName()):
                        spy = QSignalSpy(button.clicked)
                        button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                        idle_sample = button.grab().toImage().pixelColor(5, 5).name()
                        button.setFocus(Qt.FocusReason.TabFocusReason)
                        QTest.mousePress(button, Qt.MouseButton.LeftButton)
                        self.assertTrue(button.isDown())
                        button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                        if button is window.logout_button:
                            self.assertEqual(button.grab().toImage().pixelColor(5, 5).name(),
                                             window._theme_colors()["hover"])
                        outside = QPoint(button.width() + 10, button.height() // 2)

                        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(outside), QPointF(button.mapToGlobal(outside)),
                                           Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                           Qt.KeyboardModifier.NoModifier)
                        QApplication.sendEvent(button, move)
                        self.assertFalse(button.underMouse())
                        self.assertFalse(button.isDown())
                        self.assertFalse(button.property("keyboardFocus"))
                        self.assertEqual(button.grab().toImage().pixelColor(5, 5).name(), idle_sample)
                        QTest.mouseRelease(button, Qt.MouseButton.LeftButton, pos=outside)
                        self.assertEqual(spy.count(), 0)
            finally:
                window.close()

    def test_excel_keeps_only_actual_hover_and_current_page_highlights(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.show()
                self.settle()
                discover = window.search_nav_button
                history = window.sidebar_history_button
                settings = window.settings_nav_button

                def sample(button):
                    return button.grab().toImage().pixelColor(5, 5).name()

                def enter_without_leave(button):
                    point = button.rect().center()
                    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                    event = QEnterEvent(QPointF(point), QPointF(button.mapTo(window, point)),
                                        QPointF(button.mapToGlobal(point)))
                    QApplication.sendEvent(button, event)

                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    self.settle()
                    colors = window._theme_colors()
                    settings.click()
                    enter_without_leave(discover)
                    self.assertEqual(sample(discover), colors["hover"])
                    enter_without_leave(history)
                    history.click()
                    self.assertTrue(discover.underMouse())  # Reproduce Qt retaining the old native hover flag.
                    self.assertEqual(sample(discover), colors["panel"])
                    self.assertEqual(sample(history), colors["hover"])

                    enter_without_leave(settings)
                    self.assertEqual(sample(settings), colors["hover"])
                    with patch.object(QApplication, "widgetAt", return_value=window.history_results.viewport()):
                        QTest.qWait(65)
                    self.assertEqual(sample(settings), colors["panel"])
                    self.assertTrue(history.isChecked())
                    self.assertEqual(sample(history), colors["hover"])
            finally:
                window.close()

    def test_excel_shortcut_focus_uses_cell_selection_instead_of_fill(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window._set_skin("excel")
                window.settings_nav_button.click()
                window.resize(1100, 850)
                window.show()
                self.settle()
                panel = window.settings_excel_cells
                colors = window._theme_colors()
                first, second = list(window.shortcut_editors.values())[:2]
                for editor, other in ((first, second), (second, first)):
                    if editor is first:
                        QTest.mouseClick(editor.findChild(QLineEdit), Qt.MouseButton.LeftButton)
                    else:
                        editor.setFocus(Qt.FocusReason.TabFocusReason)
                    self.settle()
                    image = window.grab().toImage()
                    scale = image.devicePixelRatio()

                    def sample(point):
                        return image.pixelColor(int((point.x() + 0.5) * scale),
                                                int((point.y() + 0.5) * scale)).name()

                    cell = panel.cell_rect_for(editor)
                    top = panel.mapTo(window, QPoint(cell.center().x(), cell.top() - 1))
                    self.assertEqual(sample(top), colors["accent"])
                    self.assertEqual(sample(panel.mapTo(window, cell.bottomRight())), colors["accent"])
                    self.assertEqual(sample(top + QPoint(0, 6)), colors["panel"])
                    cell = panel.cell_rect_for(other)
                    top = panel.mapTo(window, QPoint(cell.center().x(), cell.top() - 1))
                    self.assertEqual(sample(top), colors["border"])

                for editor in window.shortcut_editors.values():
                    editor.set_windows_conflict(True)
                self.settle()
                image = window.grab().toImage()
                scale = image.devicePixelRatio()
                stroke = round(2 * scale)
                conflict_color = window.excel_control_borders.property("shortcutConflictColor")
                for upper, lower in (("previous", "play_pause"), ("next", "minimize")):
                    for action in (upper, lower):
                        cell = panel.cell_rect_for(window.shortcut_editors[action])
                        point = panel.mapTo(window, QPoint(cell.center().x(), cell.bottom() + 1))
                        x, edge = round(point.x() * scale), round(point.y() * scale)
                        self.assertEqual(sum(
                            image.pixelColor(x, y).name() == conflict_color
                            for y in range(edge - stroke - 1, edge + stroke + 1)
                        ), stroke, action)
            finally:
                window.close()

    def test_merged_cells_scroll_with_content_and_restore_default_cards(self):
        tracks = [Track(f"BV12345678{i:02d}", f"Video title {i}", "Artist", "03:00", "", "")
                  for i in range(1, 31)]
        for theme in ("light", "dark"):
            with self.subTest(theme=theme), tempfile.TemporaryDirectory() as directory:
                with patch("echoplay.ui.main_window.load_session", return_value={}), \
                     patch.object(MainWindow, "_start_worker"), \
                     patch.object(MainWindow, "_prefetch_search_result_pages"):
                    window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                    try:
                        window._set_skin("excel")
                        window._set_theme(theme)
                        window.resize(1280, 850)
                        window.page_stack.setCurrentWidget(window.search_tab)
                        window._append_search_results(tracks[:15], 1)
                        window._append_search_results(tracks[15:], 2)
                        window.show()
                        self.settle()
                        item = next(iter(window.search_result_row_items.values()))
                        row = window.results.itemWidget(item).findChild(SearchResultRow)
                        self.assertEqual(item.sizeHint().height(), 56)
                        self.assertEqual(row.height(), 56)
                        self.assertEqual(row.cover_cell.width(),
                                         window.excel_search_layout.cellRect(0, 2).left())
                        self.assertTrue(row.metadata.isHidden())
                        self.assertFalse(row.button.isHidden())
                        self.assertTrue(row.badge.isHidden())
                        self.assertTrue(window.search_status.isHidden())
                        self.assertEqual(window.results.item(0).sizeHint().height(), 28)
                        self.assertEqual(window.results.y(), 56)
                        self.assertEqual(window.results.item(16).sizeHint().height(), 28)
                        initial_top = window.results.visualItemRect(item).top()
                        window.results.verticalScrollBar().setValue(27)
                        self.settle()
                        self.assertEqual(window.results.visualItemRect(item).top(), initial_top - 28)
                        self.assertEqual(window.results.verticalScrollBar().value(), 28)
                        image = window.results.viewport().grab().toImage()
                        rect = window.results.visualItemRect(item)
                        border = window._theme_colors()["border"]
                        self.assertEqual(image.pixelColor(10, rect.bottom()).name(), border)
                        parts = [Track(tracks[0].bvid, "Collection", "Artist", "03:00", "", "",
                                       page_number=i, part_title=f"Part {i}") for i in range(1, 13)]
                        window._search_result_pages_loaded(item, parts)
                        self.settle()
                        self.assertEqual(item.sizeHint().height() % 28, 0)
                        self.assertFalse(row.badge.isHidden())
                        container = window.results.itemWidget(item)
                        details = window.search_result_page_lists[id(item)]
                        self.assertEqual(item.sizeHint().height(), 56 + details.height())
                        cover_edge = row.cover_cell.mapTo(
                            container, QPoint(row.cover_cell.width() - 1, 0)).x()
                        details_edge = details.mapTo(container, QPoint()).x()
                        self.assertEqual(cover_edge, details_edge)
                        rendered = container.grab().toImage()
                        border_color = window._theme_colors()["border"]
                        self.assertEqual(rendered.pixelColor(cover_edge, 10).name(), border_color)
                        self.assertEqual(rendered.pixelColor(details_edge, 66).name(), border_color)
                        for x in (1, cover_edge // 2, cover_edge, rendered.width() - 2):
                            self.assertEqual(rendered.pixelColor(x, rendered.height() - 1).name(), border_color)
                        panel = window.search_result_page_panels[id(item)]
                        self.assert_single_sidebar_boundary(window, panel)
                        # Hovering a result must not erase the empty worksheet
                        # cells below its cover, including after scrolling.
                        for target in (row, details.viewport(), window.search_input):
                            QTest.mouseMove(target, QPoint(10, 10))
                            self.settle()
                            image = panel.grab().toImage()
                            for y in (27, 55, 83):
                                self.assertEqual(image.pixelColor(10, y).name(), border_color)
                            x = window.excel_search_layout.cellRect(0, 1).left() - 1
                            self.assertEqual(image.pixelColor(x, 10).name(), border_color)
                        window.results.verticalScrollBar().setValue(21)
                        self.settle()
                        self.assertEqual(panel.grab().toImage().pixelColor(10, 27).name(), border_color)
                        for offset in (0, 1, 13, 27, 41, 9):
                            window.results.verticalScrollBar().setValue(offset)
                            self.settle()
                            self.assertEqual(window.results.verticalScrollBar().value() % 28, 0)
                            image = window.results.viewport().grab().toImage()
                            top = panel.mapTo(window.results.viewport(), QPoint()).y()
                            for local_y in range(panel.height() - 1):
                                y = top + local_y
                                if 0 <= y < image.height():
                                    expected = (border_color if (local_y + 1) % 28 == 0
                                                else window._theme_colors()["panel"])
                                    self.assertEqual(image.pixelColor(10, y).name(), expected,
                                                     (theme, offset, local_y))
                        window._set_skin("default")
                        self.settle()
                        self.assertFalse(row.metadata.isHidden())
                        self.assertFalse(row.button.isHidden())
                        self.assertFalse(row.badge.isHidden())
                        self.assertEqual(row.cover.size().toTuple(), (104, 58))
                        window._set_skin("excel")
                        self.settle()
                        self.assertEqual(row.height(), 56)
                        self.assertTrue(row.metadata.isHidden())
                    finally:
                        window.close()

    def test_background_grid_matches_columns_around_search_results(self):
        for theme in ("light", "dark"):
            with self.subTest(theme=theme), tempfile.TemporaryDirectory() as directory:
                with patch("echoplay.ui.main_window.load_session", return_value={}):
                    window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                try:
                    window._set_skin("excel")
                    window._set_theme(theme)
                    window.page_stack.setCurrentWidget(window.search_tab)
                    window.show()
                    self.settle()
                    image = window.results.viewport().grab().toImage()
                    background = window._theme_colors()["panel"]
                    border = window._theme_colors()["border"]
                    self.assertEqual(image.pixelColor(10, 10).name(), background)
                    for y in (27, 55, 83, 111):
                        self.assertEqual(image.pixelColor(10, y).name(), border)
                    for column in (1, 2, 5, 11):
                        x = window.excel_search_layout.cellRect(0, column).left() - 1
                        self.assertEqual(image.pixelColor(x, 10).name(), border)
                    track = Track("BV1234567890", "Result", "Artist", "03:00", "", "")
                    with patch.object(window, "_prefetch_search_result_pages"):
                        window._append_search_results([track], 1)
                    self.settle()
                    populated = window.results.viewport().grab().toImage()
                    for y in (111, 139, 167):
                        self.assertEqual(populated.pixelColor(10, y).name(), border)
                        x = window.excel_search_layout.cellRect(0, 1).left() - 1
                        self.assertEqual(populated.pixelColor(x, y - 5).name(), border)
                    window._clear_search_results()
                    self.settle()
                    empty = window.results.viewport().grab().toImage()
                    self.assertEqual(empty.pixelColor(10, 27).name(), border)
                    window._append_search_results([], 1)
                    self.settle()
                    self.assertEqual(window.results.viewport().grab().toImage().pixelColor(10, 55).name(), border)
                finally:
                    window.close()

    def test_library_background_grid_only_covers_unused_space(self):
        for theme in ("light", "dark"):
            with self.subTest(theme=theme), tempfile.TemporaryDirectory() as directory:
                store = LibraryStore(Path(directory) / "library.db")
                for number in range(1, 4):
                    store.add(Track("BV1234567890", "Collection", "Artist", "03:00", "", "",
                                    page_number=number, part_title=f"Part {number}",
                                    video_title="Collection"))
                store.add(Track("BV1234567891", "Following", "Artist", "03:00", "", ""))
                with patch("echoplay.ui.main_window.load_session", return_value={}), \
                     patch.object(MainWindow, "_start_worker"):
                    window = MainWindow(store)
                    try:
                        window._set_skin("excel")
                        window._set_theme(theme)
                        window.resize(1280, 850)
                        window.page_stack.setCurrentWidget(window.library_tab)
                        window.show()
                        self.settle()
                        listing = window.library_items
                        grid = window.library_excel_layout
                        origin = listing.geometry().left() + listing.viewport().geometry().left()
                        column_x = grid.cellRect(2, 8).left() - origin - 1
                        border = window._theme_colors()["border"]
                        background = window._theme_colors()["panel"]
                        image = listing.viewport().grab().toImage()
                        self.assertEqual(image.pixelColor(column_x, 10).name(), background)
                        self.assertEqual(listing.count(), 4)
                        self.assertEqual(image.pixelColor(column_x, 205).name(), background)
                        self.assertEqual(image.pixelColor(column_x, 235).name(), border)
                        self.assertEqual(image.pixelColor(10, 251).name(), border)
                        window.library_filter.setText("no matching song")
                        window.refresh_library()
                        self.settle()
                        self.assertEqual(listing.count(), 0)
                        empty = listing.viewport().grab().toImage()
                        self.assertEqual(empty.pixelColor(column_x, 10).name(), border)
                        self.assertEqual(empty.pixelColor(10, 27).name(), border)
                        self.assert_single_sidebar_boundary(window, window.library_filter)
                        self.assert_single_sidebar_boundary(window, listing.viewport())
                    finally:
                        window.close()

    def test_flat_library_rows_align_on_startup_resize_and_skin_switch(self):
        for theme in ("light", "dark"):
            with self.subTest(theme=theme), tempfile.TemporaryDirectory() as directory:
                QSettings().setValue("appearance/skin", "excel")
                store = LibraryStore(Path(directory) / "library.db")
                for number in range(1, 13):
                    store.add(Track("BV1234567890", "Collection", "Artist", "03:00", "", "",
                                    page_number=number, part_title=f"Part {number}",
                                    video_title="Collection"))
                for number in range(1, 14):
                    store.add(Track(f"BV00000000{number:02d}", f"Following {number}",
                                    "Artist", "03:00", "", ""))
                for number in range(25):
                    store.create_playlist(f"Playlist {number}")
                with patch("echoplay.ui.main_window.load_session", return_value={}), \
                     patch.object(MainWindow, "_start_worker"):
                    window = MainWindow(store)
                    try:
                        window._set_theme(theme)
                        window.resize(1280, 850)
                        window.show()
                        window.page_stack.setCurrentWidget(window.library_tab)
                        listing = window.library_items
                        self.assertEqual(listing.count(), 25)
                        item = listing.item(0)
                        self.settle()
                        sidebar = window.library_playlist_list
                        scrollbar = sidebar.verticalScrollBar()
                        self.assertTrue(scrollbar.isVisible())
                        self.assertFalse(sidebar.horizontalScrollBar().isVisible())
                        self.assertGreater(scrollbar.maximum(), 0)
                        self.assertEqual(scrollbar.width(), 6)
                        self.assertEqual(sidebar.width() - sidebar.viewport().width(), 6)
                        viewport = sidebar.viewport()
                        point = viewport.rect().center()
                        wheel = QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                            QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                        QApplication.sendEvent(viewport, wheel)
                        self.assertGreater(scrollbar.value(), 0)
                        initial_width = listing.visualItemRect(item).width()
                        for width in (1280, 1450):
                            window._set_skin("default")
                            self.settle()
                            self.assertTrue(scrollbar.isVisible())
                            self.assertEqual(scrollbar.width(), 6)
                            window.resize(width, 850)
                            window._set_skin("excel")
                            self.settle()
                            self.assertTrue(scrollbar.isVisible())
                            self.assertEqual(scrollbar.width(), 6)
                            self.assert_single_sidebar_boundary(window, listing.viewport())
                            self.assertGreaterEqual(listing.visualItemRect(item).width(), initial_width)
                            for index in range(5):
                                bounds = listing.visualItemRect(listing.item(index))
                                self.assertEqual(bounds.top(), index * 56)
                                self.assertEqual(bounds.height(), 56)
                        self.assertGreater(listing.visualItemRect(item).width(), initial_width)
                        self.assertGreater(listing.verticalScrollBar().maximum(), 0)
                        self.assertGreater(scrollbar.maximum(), 0)
                        for offset in (0, 13, 27):
                            listing.verticalScrollBar().setValue(offset)
                            self.settle()
                            self.assert_single_sidebar_boundary(window, listing.viewport())
                            actual = listing.verticalScrollBar().value()
                            self.assertEqual(actual % 28, 0)
                            self.assertEqual(listing.visualItemRect(item).top(), -actual)
                    finally:
                        window.close()

    def test_excel_search_and_history_have_working_add_buttons_at_right_edge(self):
        track = Track("BV1234567890", "A long collection title " * 8,
                      "Artist", "03:00", "", "")
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            extra_tracks = [Track(f"BVextra{i}", f"Extra {i}", "Artist", "03:00", "", "")
                            for i in range(25)]
            for extra in extra_tracks:
                store.record_playback(extra)
            store.record_playback(track)
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch.object(MainWindow, "_start_worker"):
                window = MainWindow(store)
                try:
                    window.page_stack.setCurrentWidget(window.search_tab)
                    window.show()
                    for history in (False, True):
                        if history:
                            window.show_playback_history()
                            listing = window.history_results
                            view = window.excel_history_view
                            item = listing.item(0)
                        else:
                            window._clear_search_results()
                            window._append_search_results([track] + extra_tracks, 1)
                            listing = window.results
                            view = window.excel_search_view
                            item = listing.item(1)
                        for theme in ("light", "dark"):
                            window._set_skin("excel")
                            window._set_theme(theme)
                            for width in (973, 1280, 1501):
                                window.resize(width, 850)
                                self.settle()
                                container = window.search_result_containers[id(item)]
                                row = container.findChild(SearchResultRow)
                                button = row.button
                                self.assertTrue(button.isVisible())
                                cell = view.layout().cellRect(1, 10)
                                button_left = button.mapTo(view, QPoint()).x()
                                self.assertEqual(button_left, cell.left() - 1)
                                self.assertGreater(listing.verticalScrollBar().maximum(), 0)
                                border = window._theme_colors()["border"]
                                self.assertEqual(button.grab().toImage().pixelColor(0, 10).name(), border)
                                self.assertLessEqual(abs(button.geometry().right() - row.contentsRect().right()), 1)
                                title_edge = row.title.mapTo(row, QPoint(row.title.width(), 0)).x()
                                self.assertLessEqual(title_edge, button.x())
                                with patch.object(window, "add_to_library") as add, \
                                     patch.object(window, "_request_play_track") as play:
                                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                                    self.settle()
                                    if history:
                                        add.assert_called_once_with(track, from_history=True)
                                    else:
                                        add.assert_called_once_with(track)
                                    play.assert_not_called()
                                self.assertFalse(window.search_result_click_timer.isActive())
                            window._set_skin("default")
                            self.settle()
                            self.assertTrue(button.isVisible())
                            self.assertEqual(button.maximumWidth(), 16777215)
                finally:
                    window.close()

    def test_filtered_parts_leave_an_empty_worksheet_below_them(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            for number in range(1, 21):
                store.add(Track("BVcollection", "Collection", "Artist", "03:00", "", "",
                                page_number=number, video_title="Collection",
                                part_title=("Match " if number <= 2 else "Other ") + str(number)))
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch.object(MainWindow, "_start_worker"):
                window = MainWindow(store)
                try:
                    window.page_stack.setCurrentWidget(window.library_tab)
                    window.show()
                    window._set_skin("excel")
                    window.library_filter.setText("Match")
                    window.refresh_library()
                    listing = window.library_items
                    self.assertEqual(listing.count(), 2)
                    for theme in ("light", "dark"):
                        window._set_theme(theme)
                        for width in (973, 1280, 1501):
                            window.resize(width, 800)
                            self.settle()
                            viewport = listing.viewport()
                            image = viewport.grab().toImage()
                            border = window._theme_colors()["border"]
                            for y in range(139, image.height(), 28):
                                for x in (10, image.width() // 2, image.width() - 2):
                                    self.assertEqual(image.pixelColor(x, y).name(), border)
                            origin = listing.geometry().left() + viewport.geometry().left()
                            for column in range(4, 10):
                                edge = window.library_excel_layout.cellRect(2, column).left() - origin - 1
                                self.assertEqual(image.pixelColor(edge, 130).name(), border)
                finally:
                    window.close()
