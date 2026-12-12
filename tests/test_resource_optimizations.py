import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import io
import sqlite3
import wave
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QPoint, QPointF, QSettings, QSize, Qt
from PySide6.QtGui import QEnterEvent, QImage, QKeySequence, QMouseEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QLabel, QLineEdit, QMessageBox

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.global_shortcuts import ShortcutRegistration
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

    def test_library_covers_recover_missing_stale_and_cached_invalid_images(self):
        png = QByteArray()
        buffer = QBuffer(png)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image = QImage(6, 6, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        self.assertTrue(image.save(buffer, "PNG"))
        buffer.close()
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            missing = replace(track(), bvid="BVA000000001", title="Missing")
            stale = replace(track(), bvid="BVA000000002", title="Stale",
                            cover_url="https://cover.test/old.png")
            cached = replace(track(), bvid="BVA000000003", title="Cached",
                             cover_url="https://cover.test/current.png")
            store.add_tracks([missing, replace(missing, page_number=2), stale, cached])
            current_urls = {
                missing.bvid: "https://cover.test/missing.png",
                stale.bvid: "https://cover.test/replacement.png",
                cached.bvid: cached.cover_url,
            }

            def cover(track, *, refresh=False):
                if track.cover_url == current_urls[track.bvid] and refresh:
                    return track.bvid, bytes(png)
                return track.bvid, b"invalid image"

            def metadata(video_url):
                bvid = video_url.rsplit("/", 1)[-1]
                return replace(track(), bvid=bvid, cover_url=current_urls[bvid])

            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch("echoplay.ui.main_window.fetch_cover", side_effect=cover), \
                 patch("echoplay.ui.main_window.fetch_video_from_url", side_effect=metadata):
                window = MainWindow(store)
                try:
                    window._set_skin("default")
                    window.show()
                    self.app.processEvents()
                    window._load_visible_library_covers()
                    self.assertTrue(window.cover_pool.waitForDone(2000))
                    self.app.processEvents()
                    for entry in (missing, stale, cached):
                        self.assertTrue(window.library_items.cover_pixmap(entry.bvid))
                        self.assertEqual(store.get_track(entry).cover_url, current_urls[entry.bvid])
                    second = store.get_track(replace(missing, page_number=2))
                    self.assertEqual(second.cover_url, current_urls[missing.bvid])
                    self.assertFalse(window._library_cover_pending)
                finally:
                    window.close()

    def test_visible_cover_retries_without_scrolling(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            entry = track()
            store.add(entry)
            image = QImage(112, 112, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.blue)
            responses = iter((QImage(), image))
            requests = []

            def fetch(_window, requested):
                requests.append(requested.bvid)
                return next(responses)

            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                 patch("echoplay.ui.main_window._LIBRARY_COVER_RETRY_SECONDS", 0.02), \
                 patch.object(MainWindow, "_fetch_library_cover", fetch):
                window = MainWindow(store)
                try:
                    window._set_skin("default")
                    window.show()
                    for _ in range(100):
                        if window.library_items.cover_pixmap(entry.bvid):
                            break
                        QTest.qWait(10)
                    self.assertTrue(window.library_items.cover_pixmap(entry.bvid))
                    self.assertEqual(requests, [entry.bvid, entry.bvid])
                finally:
                    window.close()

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
        previous_loop = settings.value("playback/loop_order")
        with tempfile.TemporaryDirectory() as directory, \
             patch("echoplay.ui.main_window.load_session", return_value={}), \
             patch.object(MainWindow, "_start_worker"):
            try:
                for mode in ("列表循环", "单曲循环", "随机播放"):
                    window = MainWindow(LibraryStore(Path(directory) / "library.db"))
                    try:
                        window._set_playback_order(mode)
                        self.assertEqual(QSettings().value("playback/order"), mode)
                    finally:
                        window.close()
                    restored = MainWindow(LibraryStore(Path(directory) / "library.db"))
                    try:
                        self.assertEqual(restored._selected_playback_order(), mode)
                        self.assertEqual(restored.playback_order, mode)
                        self.assertEqual(restored.shuffle_button.isChecked(), mode == "随机播放")
                        self.assertEqual(restored.repeat_button.isChecked(), mode != "随机播放")
                        if mode == "随机播放":
                            restored.shuffle_button.click()
                            self.assertEqual(restored._selected_playback_order(), "单曲循环")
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
                if previous_loop is None:
                    settings.remove("playback/loop_order")
                else:
                    settings.setValue("playback/loop_order", previous_loop)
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
                ribbon = window.excel_ribbon
                self.assertTrue(ribbon.isVisible())
                original_height = ribbon.height()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    expected = ribbon.pixmap().size()
                    for show in (window.showFullScreen, window.showNormal,
                                 window.showMaximized, window.showNormal):
                        show()
                        self.app.processEvents()
                        self.assertEqual(ribbon.pixmap().size(), expected)
                        self.assertEqual(ribbon.height(), original_height)
                        if window.isFullScreen() or window.isMaximized():
                            rendered = ribbon.grab().toImage()
                            source = ribbon.pixmap().toImage()
                            self.assertEqual(rendered.pixelColor(rendered.width() - 1, 4),
                                             source.pixelColor(source.width() - 1, 4))
                    # Reproduce the Windows restore ordering: the state still
                    # reports maximized after the client has become narrower.
                    window.resize(1100, 800)
                    with patch.object(window, "isMaximized", return_value=True):
                        window._update_excel_ribbon_display_size()
                        self.assertEqual(ribbon.pixmap().size(), expected)
                window._set_skin("default")
                self.assertTrue(ribbon.isHidden())
            finally:
                window.close()

    def test_ribbon_crops_right_side_at_unchanged_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            ribbon = window._make_excel_ribbon()
            try:
                ribbon.show()
                ratio = ribbon.devicePixelRatioF()
                ribbon.set_display_width(1440, ratio)
                expected_height = ribbon.height()
                for theme in ("light", "dark"):
                    ribbon.set_theme(theme)
                    source = ribbon.pixmap().toImage()
                    ribbon.resize(1440, expected_height)
                    self.app.processEvents()
                    full = ribbon.grab().toImage()
                    for width in (1440, 1330, 1001, 800, 1440):
                        ribbon.resize(width, expected_height)
                        self.app.processEvents()
                        rendered = ribbon.grab().toImage()
                        self.assertEqual(ribbon.height(), expected_height)
                        self.assertEqual(ribbon.pixmap().size(), source.size())
                        scale = source.width() / 2560
                        header_y = round(35 * scale)
                        self.assertEqual(rendered.copy(0, header_y, rendered.width(), 1),
                                         full.copy(0, header_y, rendered.width(), 1))
                        band_y = source.height() // 2
                        left_width = rendered.width() - round(64 * scale) - 2
                        self.assertEqual(rendered.copy(0, band_y, left_width, 1),
                                         full.copy(0, band_y, left_width, 1))
                        for y in (119, 121, 138, 185, 256, 265):
                            row = round(y * source.height() / (326 if theme == "light" else 322))
                            for distance in (4, 7, 12, 16, 22):
                                offset = round(distance * scale)
                                actual = rendered.pixelColor(rendered.width() - offset, row).getRgb()[:3]
                                expected = full.pixelColor(full.width() - offset, row).getRgb()[:3]
                                self.assertLessEqual(max(abs(a - b) for a, b in zip(actual, expected)), 30)
                        for left, right in ((1015, 1568), (2290, 2532)):
                            for x in range(round(left * scale), min(round(right * scale), rendered.width()), 3):
                                background = rendered.pixelColor(x, 0).getRgb()[:3]
                                for y in (20, 35, 48):
                                    pixel = rendered.pixelColor(x, round(y * scale)).getRgb()[:3]
                                    self.assertLessEqual(max(abs(a - b) for a, b in zip(pixel, background)), 2)
            finally:
                ribbon.close()
                window.close()

    def test_window_restores_size_and_maximized_state(self):
        settings = QSettings()
        settings.remove("window/geometry")
        self.addCleanup(settings.remove, "window/geometry")
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                for maximized in (False, True):
                    with self.subTest(maximized=maximized):
                        window = MainWindow(store)
                        window.show()
                        window.resize(window.minimumWidth(), 620)
                        self.app.processEvents()
                        if maximized:
                            window.showMaximized()
                            self.app.processEvents()
                        saved_size = window.size()
                        window.close()

                        restored = MainWindow(store)
                        try:
                            restored.show()
                            self.app.processEvents()
                            self.assertEqual(restored.isMaximized(), maximized)
                            self.assertEqual(restored.size(), saved_size)
                        finally:
                            restored.close()

    def test_windows_shortcut_conflict_is_visible_and_keeps_the_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
            ):
                window = MainWindow(store)
            try:
                window._release_global_shortcuts()
                registry = window._global_shortcuts = Mock()
                editor = window.shortcut_editors["next"]
                line = editor.findChild(QLineEdit)
                hint = editor.findChild(QLabel, "shortcutConflictHint")

                def assert_outline(color):
                    image = line.grab().toImage()
                    width, height = image.width(), image.height()
                    x, y = width // 2, height // 2
                    stroke = max(1, round(image.devicePixelRatio()))
                    for px, py, dx, dy in ((x, 0, 0, 1), (x, height - 1, 0, -1),
                                           (0, y, 1, 0), (width - 1, y, -1, 0)):
                        self.assertEqual(sum(
                            image.pixelColor(px + i * dx, py + i * dy).name() == color
                            for i in range(stroke + 1)
                        ), stroke)

                window.resize(1100, 880)
                window.show()
                window.settings_nav_button.click()
                for skin in ("default", "excel"):
                    with self.subTest(skin=skin):
                        window._set_skin(skin)
                        window._set_theme("light")
                        registry.register.return_value = ShortcutRegistration(registered=True, conflict=True)
                        editor.setKeySequence(QKeySequence("Ctrl+C"))
                        self.app.processEvents()
                        self.assertEqual(settings.value("shortcuts/next"), "Ctrl+C")
                        self.assertFalse(window._shortcuts["next"].isEnabled())
                        self.assertTrue(hint.isVisible())
                        self.assertEqual(hint.text(), "与windows快捷键冲突")
                        self.assertTrue(line.rect().contains(hint.geometry()))
                        self.assertTrue(hint.alignment() & Qt.AlignmentFlag.AlignRight)
                        self.assertGreaterEqual(line.textMargins().right(),
                                                hint.fontMetrics().horizontalAdvance(hint.text()))
                        red = "#bb2030"
                        if skin == "excel":
                            panel = window.settings_excel_cells
                            cell = panel.cell_rect_for(editor)
                            image = window.grab().toImage()
                            scale = image.devicePixelRatio()
                            for point in (QPoint(cell.center().x(), cell.top() - 1), cell.bottomRight()):
                                mapped = panel.mapTo(window, point)
                                self.assertEqual(image.pixelColor(int((mapped.x() + 0.5) * scale),
                                                                  int((mapped.y() + 0.5) * scale)).name(), red)
                        else:
                            QTest.mouseClick(line, Qt.MouseButton.LeftButton)
                            self.app.processEvents()
                            self.assertTrue(line.hasFocus())
                            assert_outline(red)
                        registry.register.return_value = ShortcutRegistration(registered=True)
                        editor.setKeySequence(QKeySequence("Ctrl+Alt+Right"))
                        self.assertTrue(hint.isHidden())
                        if skin == "default":
                            accent = window._theme_colors()["accent"]
                            self.app.processEvents()
                            assert_outline(accent)
                            window.settings_nav_button.setFocus()
                            self.app.processEvents()
                            image = line.grab().toImage()
                            self.assertNotEqual(image.pixelColor(image.width() // 2, 0).name(), accent)
            finally:
                window.close()

    def test_playlist_sidebar_scrollbar_tracks_overflow(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            store.create_playlist("1")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            settings.setValue("appearance/skin", "excel")
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
            ):
                window = MainWindow(store)
            try:
                window.resize(800, 550)
                window.show()
                listing = window.library_playlist_list
                bar = listing.verticalScrollBar()

                def assert_rows_fit(count=2):
                    QTest.qWait(30)
                    self.assertEqual(listing.count(), count)
                    self.assertFalse(bar.isVisible())
                    self.assertEqual(bar.maximum(), 0)
                    self.assertTrue(listing.viewport().rect().contains(
                        listing.visualItemRect(listing.item(count - 1)),
                    ))

                assert_rows_fit()
                for skin in ("excel", "default"):
                    with self.subTest(skin=skin):
                        window._set_skin(skin)
                        extra = [store.create_playlist(str(i)) for i in range(2, 10)]
                        window._refresh_library_playlists()
                        QTest.qWait(30)
                        self.assertTrue(bar.isVisible())
                        self.assertGreater(bar.maximum(), 0)
                        listing.scrollToBottom()
                        self.assertGreater(bar.value(), 0)
                        window.resize(1000, 950)
                        assert_rows_fit(10)
                        window.resize(800, 550)
                        QTest.qWait(30)
                        self.assertTrue(bar.isVisible())
                        for playlist_id in extra:
                            store.delete_playlist(playlist_id)
                        window._refresh_library_playlists()
                        assert_rows_fit()
            finally:
                window.close()

    def test_minimize_shortcut_restores_previous_window_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
            ):
                window = MainWindow(store)
            try:
                self.assertEqual(window.settings_shortcut_labels["minimize"].text(), "最小化/恢复窗口")
                self.assertEqual(window.settings_shortcut_description.text(), "支持全局快捷键。")
                for maximized, show in ((False, window.showNormal), (True, window.showMaximized)):
                    with self.subTest(maximized=maximized):
                        show()
                        self.app.processEvents()
                        shortcut = window._shortcuts["minimize"]
                        shortcut.activated.emit()
                        self.assertTrue(window.isMinimized())
                        shortcut.activated.emit()
                        self.assertTrue(window.isVisible())
                        self.assertFalse(window.isMinimized())
                        self.assertEqual(window.isMaximized(), maximized)
            finally:
                window.close()

    def test_integrated_title_bar_and_window_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                caption = window.window_title_bar
                if caption is None:
                    self.skipTest("The integrated window frame is used on Windows.")
                window._set_skin("default")
                window.show()
                self.app.processEvents()
                self.assertTrue(caption.isAncestorOf(window.sidebar_brand))
                self.assertEqual(caption.width(), window.centralWidget().width())

                def close_icon_color():
                    image = caption.close_button.icon().pixmap(QSize(24, 24)).toImage()
                    return image.pixelColor(image.width() // 2, image.height() // 2).name()

                close_button = caption.close_button
                close_button.setProperty("pointerHover", False)
                close_button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                try:
                    caption.apply_theme(window._theme_colors()["foreground"])
                    self.assertEqual(close_icon_color(), window._theme_colors()["foreground"])
                finally:
                    close_button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)

                caption.maximize_button.click()
                self.assertTrue(window.isMaximized())
                self.assertEqual(caption.maximize_button.accessibleName(), "还原")
                caption.maximize_button.click()
                self.assertFalse(window.isMaximized())
                caption.minimize_button.click()
                self.assertTrue(window.isMinimized())
                window.showNormal()
                window._set_skin("excel")
                self.app.processEvents()
                self.assertTrue(window.sidebar_brand.isHidden())
                self.assertTrue(window.excel_headers.isAncestorOf(window.excel_sheet_title))
                self.assertTrue(window.excel_sheet_title.isVisible())
                self.assertTrue(window.excel_ribbon.isVisible())
                self.assertTrue(caption.isVisible())
                self.assertIs(caption.parentWidget(), window.excel_ribbon)
                self.assertEqual(window.excel_ribbon.mapTo(window, QPoint()).y(), 0)
                band_width, scale = window.excel_ribbon.title_band_metrics()
                self.assertEqual(caption.width(), min(band_width, window.excel_ribbon.width()))
                extent = round(72 * scale)
                for button in (caption.minimize_button, caption.maximize_button, caption.close_button):
                    self.assertEqual(button.size(), QSize(extent, extent))
                    self.assertEqual(button.iconSize(), QSize(round(28 * scale), round(28 * scale)))
                    self.assertIs(caption.hit_target(button.mapTo(window, button.rect().center())), button)
                self.assertEqual(caption.close_button.geometry().right(), caption.rect().right())
                self.assertIs(caption.hit_target(caption.mapTo(window, QPoint(20, extent // 2))), caption)
                for theme, expected in (("light", "#fcfcfd"), ("dark", "#21262b")):
                    window._set_theme(theme)
                    for button in (caption.minimize_button, caption.maximize_button):
                        point = button.rect().center()
                        enter = QEnterEvent(QPointF(point), QPointF(button.mapTo(window, point)),
                                            QPointF(button.mapToGlobal(point)))
                        QApplication.sendEvent(button, enter)
                        self.assertEqual(button.grab().toImage().pixelColor(4, 4).name(), expected)
                        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
                    window.button_pointer_state._set_hovered(close_button)
                    self.assertEqual(close_icon_color(), "#ffffff")
                    self.assertEqual(close_button.grab().toImage().pixelColor(4, 4).name(), "#c42b1c")
                    with patch.object(QApplication, "widgetAt", return_value=None):
                        window.button_pointer_state._check_pointer()
                    self.assertEqual(close_icon_color(), window._theme_colors()["foreground"])
                self.assertEqual(caption.maximize_button.accessibleName(), "最大化")
                caption.maximize_button.click()
                self.app.processEvents()
                self.assertTrue(window.isMaximized())
                self.assertFalse(window.isFullScreen())
                self.assertEqual(caption.maximize_button.accessibleName(), "还原")
                caption.maximize_button.click()
                self.app.processEvents()
                self.assertFalse(window.isMaximized())
                self.assertFalse(window.isFullScreen())
                self.assertEqual(caption.maximize_button.accessibleName(), "最大化")
                caption.minimize_button.click()
                self.assertTrue(window.isMinimized())
                window.showNormal()
                window._set_skin("default")
                self.app.processEvents()
                self.assertIs(caption.parentWidget(), window.centralWidget())
                self.assertEqual(caption.close_button.size(), QSize(46, 36))
                window._set_skin("excel")
                self.app.processEvents()
                caption.close_button.click()
                self.assertFalse(window.isVisible())
            finally:
                window.close()

    def test_outlined_buttons_use_equal_strokes_at_their_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
            ):
                window = MainWindow(store)
            try:
                window._set_skin("default")
                window.resize(1100, 880)
                window.show()
                colors = window._theme_colors()

                def assert_outline(widget, expected):
                    image = widget.grab().toImage()
                    width, height = image.width(), image.height()
                    x, y = width // 2, height // 2
                    stroke = max(1, round(image.devicePixelRatio()))
                    for px, py, dx, dy in ((x, 0, 0, 1), (x, height - 1, 0, -1),
                                           (0, y, 1, 0), (width - 1, y, -1, 0)):
                        edge = [image.pixelColor(px + i * dx, py + i * dy).name() for i in range(stroke + 2)]
                        self.assertEqual(edge.count(expected), stroke,
                                         (widget.objectName() or widget.text(), (px, py), edge))

                def assert_hover_outline(button, expected):
                    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                    point = button.rect().center()
                    QApplication.sendEvent(button, QEnterEvent(QPointF(point), QPointF(button.mapTo(window, point)),
                                                               QPointF(button.mapToGlobal(point))))
                    assert_outline(button, expected)
                    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                    QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))

                window.search_nav_button.click()
                self.app.processEvents()
                for card in window.discovery_cards:
                    assert_hover_outline(card, colors["accent"])
                assert_hover_outline(window.add_playlist_button, colors["border"])
                assert_hover_outline(window.volume_button, colors["border"])
                window.settings_nav_button.click()
                self.app.processEvents()
                reset = window.settings_shortcut_reset
                QApplication.sendEvent(reset, QEvent(QEvent.Type.Leave))
                point = QPointF(reset.rect().center())
                move = QMouseEvent(QEvent.Type.MouseMove, point, QPointF(reset.mapToGlobal(point.toPoint())),
                                  Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(reset, move)
                self.assertTrue(reset.property("pointerHover"))
                assert_outline(reset, colors["accent"])
                assert_hover_outline(window.quality_buttons["360P"], colors["accent"])

                dialog = QMessageBox(window)
                dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
                dialog.show()
                try:
                    self.app.processEvents()
                    assert_hover_outline(dialog.button(QMessageBox.StandardButton.Ok), colors["accent"])
                finally:
                    dialog.close()

                name_dialog = QInputDialog(window)
                name_dialog.setWindowTitle("新建歌单")
                name_dialog.setLabelText("歌单名称：")
                name_dialog.show()
                try:
                    self.app.processEvents()
                    field = name_dialog.findChild(QLineEdit)
                    QTest.mouseClick(field, Qt.MouseButton.LeftButton)
                    self.app.processEvents()
                    self.assertTrue(field.hasFocus())
                    assert_outline(field, colors["accent"])
                finally:
                    name_dialog.close()
            finally:
                window.close()

    def test_default_settings_tile_hover_preserves_only_selected_border(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.sqlite3")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            settings.setValue("appearance/taskbar_icon_source", "excel")
            with (
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
            ):
                window = MainWindow(store)
            try:
                window._set_skin("default")
                window.settings_nav_button.click()
                window.show()
                self.assertTrue(window.taskbar_icon_buttons["excel"].isChecked())
                tiles = (*window.taskbar_icon_buttons.values(), window.taskbar_icon_add_button,
                         *window.skin_buttons.values())
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    self.app.processEvents()
                    for tile in tiles:
                        with self.subTest(theme=theme, tile=tile.toolTip() or tile.text()):
                            QApplication.sendEvent(tile, QEvent(QEvent.Type.Leave))
                            idle = tile.grab().toImage()
                            point = tile.rect().center()
                            move = QMouseEvent(QEvent.Type.MouseMove, QPointF(point), QPointF(tile.mapToGlobal(point)),
                                               Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                               Qt.KeyboardModifier.NoModifier)
                            QApplication.sendEvent(tile, move)
                            self.assertTrue(tile.property("pointerHover"))
                            image = tile.grab().toImage()
                            x = image.width() // 2
                            edge = image.pixelColor(x, 0)
                            if tile.isChecked():
                                accent = window._theme_colors()["accent"]
                                y = image.height() // 2
                                for side in (
                                    [image.pixelColor(x, i).name() for i in range(4)],
                                    [image.pixelColor(x, image.height() - 1 - i).name() for i in range(4)],
                                    [image.pixelColor(i, y).name() for i in range(4)],
                                    [image.pixelColor(image.width() - 1 - i, y).name() for i in range(4)],
                                ):
                                    self.assertEqual(side.count(accent), max(1, round(image.devicePixelRatio())))
                                self.assertEqual(edge, idle.pixelColor(x, 0))
                            else:
                                # The rounded background can be antialiased along the top edge.
                                self.assertLessEqual(edge.alpha(), image.pixelColor(x, 4).alpha())
                                self.assertNotEqual(image.pixelColor(x, 4), idle.pixelColor(x, 4))
                            QApplication.sendEvent(tile, QEvent(QEvent.Type.Leave))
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
