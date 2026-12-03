import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import io
import sqlite3
import wave
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.widgets import MarqueeLabel
from echoplay.services.prefetch import AudioPrefetch
from echoplay.services.playback import AudioStream


def track(page=1, standalone=False):
    return Track("BV1234567890", "Collection", "Artist", "03:00", "",
                 "https://www.bilibili.com/video/BV1234567890",
                 page_number=page, part_title=f"Part {page}",
                 video_title="Collection", is_standalone=standalone)


class ResourceOptimizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          cls.directory.name)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setOrganizationName("EchoPlayResourceTests")
        cls.app.setApplicationName("ResourceTests")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_collection_membership_survives_single_part_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            first, second, standalone = track(1), track(2), track(1, True)
            store.add_tracks([first, second, standalone])
            self.assertEqual(store.get_track(first), first)
            self.assertEqual(store.get_track(standalone), standalone)
            self.assertEqual(set(store.list_collection_tracks(first.bvid)), {first, second})
            store.remove_library_page(second.bvid, second.page_number)
            self.assertIsNone(store.get_track(second))
            self.assertEqual(store.list_collection_bvids(), {first.bvid})
            self.assertEqual(set(store.list_tracks()), {first, standalone})
            self.assertEqual(store.remove_library_collection(first.bvid), 1)
            self.assertEqual(store.list_collection_bvids(), set())
            self.assertEqual(store.list_tracks(), [standalone])

    def test_playlist_batch_rolls_back_and_counts_only_new_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            first, second = track(1), track(2)
            store.add_tracks([first, second])
            playlist = store.create_playlist("Test")
            with self.assertRaises(sqlite3.IntegrityError):
                store.add_tracks_to_playlist(playlist, [first, track(3)])
            self.assertEqual(store.list_playlist_tracks(playlist), [])
            self.assertEqual(store.add_tracks_to_playlist(playlist, [first, first, second]), 2)
            self.assertEqual(store.add_tracks_to_playlist(playlist, [second]), 0)
            self.assertEqual(set(store.list_playlist_tracks(playlist)), {first, second})

    def test_playback_order_survives_window_restart(self):
        settings = QSettings()
        previous = settings.value("playback/order")
        with tempfile.TemporaryDirectory() as directory, \
             patch("echoplay.ui.main_window.load_session", return_value={}), \
             patch.object(MainWindow, "_start_worker"):
            try:
                for mode in ("列表循环", "单曲循环", "随机播放"):
                    window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                    try:
                        window.playback_order_buttons[mode].click()
                        self.assertEqual(QSettings().value("playback/order"), mode)
                    finally:
                        window.close()
                    restored = MainWindow(LibraryStore(Path(directory) / "library.db"))
                    try:
                        self.assertEqual(restored._selected_playback_order(), mode)
                        self.assertEqual(restored.playback_order, mode)
                        self.assertTrue(restored.playback_order_buttons[mode].isChecked())
                    finally:
                        restored.close()
                settings.setValue("playback/order", "invalid")
                settings.sync()
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                try:
                    self.assertEqual(window._selected_playback_order(), "列表循环")
                finally:
                    window.close()
            finally:
                if previous is None:
                    settings.remove("playback/order")
                else:
                    settings.setValue("playback/order", previous)
                settings.sync()

    def test_count_matches_saved_playlist_after_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            for item in [track(1), track(2), track(1, True)]:
                store.add(item)
            playlist = store.create_playlist("Test")
            store.add_track_to_playlist(playlist, track(1))
            self.assertEqual(store.count_tracks(), 3)
            self.assertEqual(store.count_tracks(playlist), len(store.list_playlist_tracks(playlist)))
            store.remove(track().bvid, 1, False)
            self.assertEqual(store.count_tracks(playlist), 0)

    def test_hidden_marquee_stops_timer_and_resumes(self):
        label = MarqueeLabel("Long title " * 50)
        label.resize(100, 30)
        self.assertFalse(label._scroll_timer.isActive())
        label.show()
        self.app.processEvents()
        self.assertTrue(label._scroll_timer.isActive())
        label.hide()
        self.assertFalse(label._scroll_timer.isActive())
        label.show()
        self.app.processEvents()
        self.assertTrue(label._scroll_timer.isActive())
        label.close()

    def test_filter_coalesces_edits_and_all_themes_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            store.add(track())
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                filter_timeout = QSignalSpy(window._library_filter_timer.timeout)
                with patch.object(window, "_list_current_library_tracks",
                                  wraps=window._list_current_library_tracks) as listing:
                    for query in ("C", "Co", "Col"):
                        window.library_filter.setText(query)
                    self.assertEqual(listing.call_count, 0)
                    self.assertTrue(filter_timeout.wait(2000))
                    self.assertGreater(listing.call_count, 0)
                    self.assertEqual(window.library_items.count(), 1)
                for skin in ("excel", "default"):
                    for theme in ("dark", "light"):
                        window._set_skin(skin)
                        window._set_theme(theme)
                        self.app.processEvents()
                window.library_filter.setText("no matching result")
                self.assertTrue(filter_timeout.wait(2000))
                self.assertEqual(window.library_items.count(), 0)
            finally:
                window.close()

    def test_prefetched_track_reuses_preloaded_player(self):
        raw = io.BytesIO()
        with wave.open(raw, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00" * 64000)
        item = track()
        job = AudioPrefetch(item, {})
        job._result = (AudioStream("https://audio.test", {}, "test", "wav"),
                       bytearray(raw.getvalue()))
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            store.add(item)
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                window._next_audio_prefetch = job
                window._prepare_preloaded_audio(job)
                QTest.qWait(100)
                _, buffer, player = window._preloaded_audio
                with patch.object(window, "_schedule_next_audio_prefetch"), \
                     patch.object(window, "_start_worker") as start:
                    window._request_play_track(item, require_library=True)
                    self.assertIs(window.media_player, player)
                    self.assertIs(window.audio_buffer, buffer)
                    start.assert_not_called()
            finally:
                window.close()

    def test_ribbon_size_stays_fixed_across_window_state_transitions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                window._set_skin("excel")
                window.show()
                self.app.processEvents()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    expected = window.excel_ribbon.pixmap().size()
                    for show in (window.showFullScreen, window.showNormal,
                                 window.showMaximized, window.showNormal):
                        show()
                        self.app.processEvents()
                        self.assertEqual(window.excel_ribbon.pixmap().size(), expected)
                    # Reproduce the Windows restore ordering: the state still
                    # reports maximized after the client has become narrower.
                    window.resize(1100, 800)
                    with patch.object(window, "isMaximized", return_value=True):
                        window._update_excel_ribbon_display_size()
                        self.assertEqual(window.excel_ribbon.pixmap().size(), expected)
            finally:
                window.close()

    def test_library_double_click_plays_the_selected_part(self):
        for skin in ("default", "excel"):
            with self.subTest(skin=skin), tempfile.TemporaryDirectory() as directory:
                store = LibraryStore(Path(directory) / "library.db")
                first, second, third, standalone = track(1), track(2), track(3), track(1, True)
                store.add_tracks([first, second, third, standalone])
                with patch("echoplay.ui.main_window.load_session", return_value={}), \
                     patch.object(MainWindow, "_start_worker") as worker:
                    window = MainWindow(store)
                    try:
                        window._set_skin(skin)
                        window.page_stack.setCurrentWidget(window.library_tab)
                        window.show()
                        self.app.processEvents()
                        item = next(item for item in window.library_row_items.values()
                                    if item.data(Qt.ItemDataRole.UserRole).playlist_id == second.playlist_id)
                        viewport = window.library_items.viewport()
                        position = window.library_items.visualItemRect(item).center()
                        worker.reset_mock()
                        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=position)
                        self.assertTrue(item.isSelected())
                        worker.assert_not_called()
                        self.assertEqual(window.library_items.count(), 4)
                        QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=position)
                        worker.assert_called_once()
                        self.assertEqual(window.current_track.playlist_id, second.playlist_id)
                        self.assertEqual(window.current_track.title, second.part_title)
                        self.assertEqual(
                            [entry.playlist_id for entry in window.playlist],
                            [window.library_items.item(index).data(Qt.ItemDataRole.UserRole).playlist_id
                             for index in range(window.library_items.count())],
                        )
                    finally:
                        window.close()
