import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import closing
from pathlib import Path
from dataclasses import replace
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import QSettings, Qt
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem, QPushButton
from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


class PlaybackHistoryTests(unittest.TestCase):
    def test_history_playing_marker_matches_video_and_part(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            first = Track("BVbook", "Book", "Reader", "36:23", "", "", page_count=3)
            third = replace(first, page_number=3)
            cases = ((third, [3]), (first, [1]), (replace(first, page_number=2), []),
                     (replace(first, bvid="BVother"), []))
            store.record_playback(first)
            store.record_playback(third)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
                closing(MainWindow(store)) as window,
                patch.object(window.media_player, "playbackState", return_value=QMediaPlayer.PlaybackState.PlayingState),
            ):
                window.sidebar_history_button.click()
                listing = window.history_results
                for skin in ("default", "excel"):
                    window._set_skin(skin)
                    self.assertEqual(listing.count(), 2)
                    markers = []
                    for index in range(listing.count()):
                        item = listing.item(index)
                        page = item.data(Qt.ItemDataRole.UserRole).page_number
                        markers.append((page, window.search_result_play_indicators[id(item)]))
                    for active, expected in cases:
                        with self.subTest(skin=skin, track=active.track_id):
                            window.current_track = active
                            window.active_play_id = active.playback_id
                            window._update_library_playing_indicator()
                            lit = [p for p, marker in markers if "transparent" not in marker.styleSheet()]
                            self.assertEqual(lit, expected)
            app.processEvents()

    def test_history_search_filters_only_history_as_you_type(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            first = Track("BVfirst", "Song One", "Uploader A", "03:00", "", "",
                          artist="Singer", part_title="Acoustic", video_title="Collection")
            second = Track("BVsecond", "Song Two", "Uploader B", "03:00", "", "")
            store.record_playback(first)
            store.record_playback(second)
            store.add(replace(first, bvid="BVlibrary", title="Library Exclusive"))
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(store)
                try:
                    window.show()
                    window.sidebar_history_button.click()
                    field = window.history_search_input
                    listing = window.history_results

                    def visible_tracks():
                        return [listing.item(i).data(Qt.ItemDataRole.UserRole)
                                for i in range(listing.count()) if not listing.item(i).isHidden()]

                    for skin in ("default", "excel"):
                        with self.subTest(skin=skin):
                            window._set_skin(skin)
                            window.search_nav_button.click()
                            window.search_input.setText("Discover query")
                            app.processEvents()
                            search_height = window.search_input.height()
                            window.sidebar_history_button.click()
                            app.processEvents()
                            self.assertTrue(field.isVisible())
                            self.assertEqual(field.height(), search_height)
                            self.assertFalse(window.history_tab.findChildren(QPushButton, "searchButton"))
                            self.assertLess(field.mapToGlobal(field.rect().bottomLeft()).y(),
                                            listing.mapToGlobal(listing.rect().topLeft()).y())
                            self.assertEqual(visible_tracks(), [second, first])
                            QTest.keyClicks(field, "  aCoUsTiC  ")
                            app.processEvents()
                            self.assertEqual(visible_tracks(), [first])
                            self.assertTrue(listing.visualItemRect(listing.item(0)).isEmpty())
                            self.assertFalse(listing.visualItemRect(listing.item(1)).isEmpty())
                            self.assertFalse(listing.itemWidget(listing.item(0)).isVisible())
                            self.assertTrue(listing.itemWidget(listing.item(1)).isVisible())
                            for query in ("singer", "song one", "uploader a", "collection"):
                                field.setText(query)
                                self.assertEqual(visible_tracks(), [first])
                            field.setText("Library Exclusive")
                            self.assertEqual(visible_tracks(), [])
                            self.assertIn("没有匹配", window.history_status.text())
                            field.clear()
                            self.assertEqual(visible_tracks(), [second, first])
                    self.assertEqual(window.search_input.text(), "Discover query")
                    self.assertEqual(store.list_playback_history(), [second, first])
                finally:
                    window.close()

    def test_history_limit_recency_pages_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'library.db'
            store = LibraryStore(path)
            tracks = [Track(f'BV{i}', f'Track {i}', 'Author', '03:00', '', '') for i in range(105)]
            for track in tracks:
                store.record_playback(track)
            self.assertEqual(store.list_playback_history(), list(reversed(tracks[5:])))
            store.record_playback(tracks[10])
            self.assertEqual(store.list_playback_history()[0], tracks[10])
            self.assertEqual(len(store.list_playback_history()), 100)
            part = replace(tracks[10], page_number=2, page_url='https://www.bilibili.com/video/BV10?p=2')
            store.record_playback(part)
            history = LibraryStore(path).list_playback_history()
            self.assertEqual(history[:2], [part, tracks[10]])
            self.assertEqual(len(history), 100)
            self.assertEqual(store.list_tracks(), [])

    def test_browsing_history_has_its_own_page_and_preserves_search_results(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
            app.setOrganizationName('EchoPlayHistoryTests')
            app.setApplicationName('HistoryTests')
            store = LibraryStore(Path(directory) / 'library.db')
            with patch('echoplay.ui.main_window.load_session', return_value={}), patch.object(MainWindow, '_start_worker'):
                window = MainWindow(store)
                try:
                    window.page_stack.setCurrentWidget(window.search_tab)
                    window.show()
                    window.sidebar_history_button.click()
                    self.assertIs(window.page_stack.currentWidget(), window.history_tab)
                    self.assertEqual(window.history_results.count(), 0)
                    self.assertIn('暂无浏览记录', window.history_status.text())
                    track = Track('BV1', 'Song', 'Author', '03:00', '', '')
                    window._request_play_track(track, record_history=True)
                    window.active_play_id = track.playback_id
                    window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
                    window._on_playback_state_changed(QMediaPlayer.PlaybackState.PausedState)
                    window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
                    self.assertEqual(store.list_playback_history(), [track])
                    found = Track('BV2', 'Found', 'Author', '04:00', '', '')
                    window.search_input.setText('last query')
                    window.search_status.setText('search status')
                    window.search_keyword = 'last query'
                    window._append_search_results([found] * 10, 1)
                    found_item = window.results.item(1)
                    generation = window.search_generation
                    for skin in ('default', 'excel'):
                        window._set_skin(skin)
                        for theme in ('light', 'dark'):
                            window._set_theme(theme)
                            window.page_stack.setCurrentWidget(window.search_tab)
                            app.processEvents()
                            window.results.verticalScrollBar().setValue(120)
                            scroll = window.results.verticalScrollBar().value()
                            buttons = window.search_tab.findChildren(QPushButton, "searchButton")
                            self.assertEqual(buttons, [window.search_button])
                            if skin == "default":
                                self.assertEqual(window.search_controls_layout.count(), 2)
                                self.assertEqual(window.search_button.width(), 72)
                                self.assertTrue(window.search_controls.rect().contains(
                                    window.search_button.geometry()))
                                self.assertGreater(window.search_button.geometry().left(),
                                                   window.search_input.geometry().right())
                            window.sidebar_history_button.click()
                            app.processEvents()
                            self.assertEqual(window.sidebar_history_button.text(), "浏览记录")
                            self.assertTrue(window.sidebar_history_button.isChecked())
                            self.assertIs(window.page_stack.currentWidget(), window.history_tab)
                            self.assertFalse(window.search_input.isVisible())
                            self.assertEqual(window.history_results.count(), 1)
                            self.assertEqual(window.history_results.item(0).data(Qt.ItemDataRole.UserRole), track)
                            window.page_stack.setCurrentWidget(window.search_tab)
                            app.processEvents()
                            self.assertEqual(window.search_input.text(), 'last query')
                            self.assertEqual(window.search_status.text(), 'search status')
                            self.assertEqual(window.search_keyword, 'last query')
                            self.assertEqual(window.search_generation, generation)
                            self.assertIs(window.results.item(1), found_item)
                            self.assertEqual(window.results.verticalScrollBar().value(), scroll)
                    store.record_playback(found)
                    window.show_playback_history()
                    self.assertIs(window.results.item(1), found_item)
                    self.assertEqual(window.history_results.count(), 2)
                    for i in range(100):
                        store.record_playback(replace(found, bvid=f'BV-history-{i}'))
                    window.show_playback_history()
                    self.assertEqual(window.history_results.count(), 100)
                    self.assertIn('最多 100 条', window.history_status.text())
                    self.assertIs(window.results.item(1), found_item)
                    window._clear_search_results()
                    self.assertEqual(window.results.count(), 0)
                    self.assertEqual(window.history_results.count(), 100)
                finally:
                    window.close()

    def test_long_collection_history_details_match_search_without_blank_gap(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
            app.setOrganizationName("EchoPlayHistoryLayoutTests")
            app.setApplicationName("LayoutTests")
            store = LibraryStore(Path(directory) / "library.db")
            track = Track("BV1", "Long collection title " * 12, "Author", "03:00", "", "")
            store.record_playback(track)
            pages = [replace(track, page_number=i + 1, part_title=f"Part {i + 1}")
                     for i in range(20)]
            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch.object(MainWindow, "_start_worker"):
                window = MainWindow(store)
                try:
                    window._set_skin("default")
                    window.page_stack.setCurrentWidget(window.search_tab)
                    window.resize(1100, 800)
                    window.show()
                    app.processEvents()
                    sizes = []
                    for history in (True, False):
                        if history:
                            window.show_playback_history()
                            item = window.history_results.item(0)
                        else:
                            window.search_nav_button.click()
                            window._clear_search_results()
                            window._append_search_results([track], 1)
                            item = window.results.item(1)
                        app.processEvents()
                        window._search_result_pages_loaded(item, pages)
                        for _ in range(4):
                            app.processEvents()
                        container = window.search_result_containers[id(item)]
                        row = container.layout().itemAt(0).widget()
                        panel = window.search_result_page_panels[id(item)]
                        details = window.search_result_page_lists[id(item)]
                        self.assertEqual(details.y(), 0)
                        self.assertEqual(panel.y() - row.geometry().bottom() - 1, 6)
                        self.assertEqual(panel.height(), details.height() + 8)
                        self.assertLessEqual(item.sizeHint().height(),
                                             row.height() + details.height() + 14)
                        sizes.append(item.sizeHint().height())
                    self.assertEqual(sizes[0], sizes[1])
                finally:
                    window.close()

    def test_only_successful_search_playback_is_recorded_not_library_or_auto_next(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
            app.setOrganizationName('HistoryOriginTests');app.setApplicationName('OriginTests')
            store = LibraryStore(Path(directory) / 'library.db')
            library = Track('BVlibrary', 'Library', 'Artist', '03:00', '', '')
            searched = Track('BVsearch', 'Search', 'Artist', '03:00', '', '')
            part = replace(searched, page_number=2, part_title='Part 2')
            for track in (library, searched): store.add(track)
            def item(track):
                result = QListWidgetItem()
                result.setData(Qt.ItemDataRole.UserRole, track)
                return result
            with patch('echoplay.ui.main_window.load_session', return_value={}), \
                 patch.object(MainWindow, '_start_worker'):
                window = MainWindow(store)
                try:
                    def started():
                        window.pending_play_id = None
                        window.active_play_id = window.current_track.playback_id
                        window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
                    with patch.object(store, 'record_playback', wraps=store.record_playback) as record:
                        window.play_library_track(item(library));started()
                        record.assert_not_called()
                        self.assertEqual(store.list_playback_history(), [])
                        window.play_search_result(item(searched))
                        self.assertEqual(store.list_playback_history(), [])
                        started()
                        window._on_playback_state_changed(QMediaPlayer.PlaybackState.PausedState)
                        window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
                        record.assert_called_once_with(searched)
                        window.play_library_track(item(searched));started()
                        self.assertEqual(record.call_count, 1)
                        window._play_search_page(item(part))
                        played_part = window.current_track
                        started()
                        self.assertEqual(store.list_playback_history(), [played_part, searched])
                        self.assertEqual(record.call_count, 2)
                        window._play_track(library);started()
                        self.assertEqual(record.call_count, 2)
                        # A search request that never starts must not leak its
                        # history policy into a following library request.
                        window.play_search_result(item(part))
                        window.play_library_track(item(library));started()
                        self.assertEqual(record.call_count, 2)
                        self.assertEqual(store.list_playback_history(), [played_part, searched])
                finally:
                    window.close()
