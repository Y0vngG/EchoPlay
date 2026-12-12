from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtGui import QColor, QHelpEvent
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QStyle, QStyleOptionSlider, QToolTip

from echoplay.models import Track, VideoChapter
from echoplay.services.bilibili import fetch_video_pages
from echoplay.services.playback import fetch_video_chapters
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


class PlaybackQueueTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
        self.app.setOrganizationName("EchoPlayTests")
        self.app.setApplicationName("PlaybackQueue")
        self.store = LibraryStore(Path(directory) / "library.db")
        self.songs = [Track(f"BV{letter}", letter, "Artist", "3:00", "", "") for letter in "ABCD"]
        self.store.add_tracks(self.songs)
        self.enterContext(patch("echoplay.ui.main_window.load_session", return_value={}))
        self.start_worker = self.enterContext(patch.object(MainWindow, "_start_worker"))
        self.window = MainWindow(self.store)
        self.popup = self.window.playback_queue_popup
        self.addCleanup(self.window.close)
        self.addCleanup(self.popup.hide)
        self.window.show()
        self.app.processEvents()

    def open_queue(self):
        QTest.mouseClick(self.window.playback_queue_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.popup.isVisible())

    def queued_titles(self):
        tracks = self.popup.tracks
        return [tracks.item(index).data(Qt.ItemDataRole.UserRole).title for index in range(tracks.count())]

    def play(self, track):
        self.window.play_library_track(next(item for item in self.window.library_row_items.values()
                                            if item.data(Qt.ItemDataRole.UserRole).playlist_id == track.playlist_id))
        self.window.pending_play_id = None

    def select_new_playlist(self, name, tracks):
        playlist_id = self.store.create_playlist(name)
        self.store.add_tracks_to_playlist(playlist_id, tracks)
        self.window._refresh_library_playlists()
        sidebar = self.window.library_playlist_list
        sidebar.setCurrentRow(sidebar.count() - 1)
        return playlist_id

    def double_click_queue_row(self, row):
        tracks = self.popup.tracks
        position = tracks.visualItemRect(tracks.item(row)).center()
        QTest.mouseClick(tracks.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.mouseDClick(tracks.viewport(), Qt.MouseButton.LeftButton, pos=position)
        self.app.processEvents()

    def double_click_result(self, item):
        container = self.window.search_result_containers[id(item)]
        row = container.layout().itemAt(0).widget()
        QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=row.rect().center())
        self.app.processEvents()

    def finish_current_track(self):
        self.window.pending_play_id = None
        self.window._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)

    def test_playback_chapters_ignore_another_part_and_reuse_cached_metadata(self):
        window = self.window
        track = self.songs[0]
        window._load_playback_chapters(track, 11)
        first_worker = self.start_worker.call_args.args[0]
        window._load_playback_chapters(replace(track, page_number=2), 22)
        second_worker = self.start_worker.call_args.args[0]
        self.assertIs(second_worker.function, fetch_video_chapters)
        self.assertEqual(second_worker.args[1], 22)
        first = (VideoChapter(0, 50000, "Part 1"),)
        second = (VideoChapter(0, 120000, "Part 2"),)
        first_worker.signals.succeeded.emit(first)
        first_worker.signals.finished.emit(first_worker)
        self.app.processEvents()
        self.assertEqual(window.progress_slider._chapters, ())
        second_worker.signals.succeeded.emit(second)
        self.app.processEvents()
        self.assertEqual(window.progress_slider._chapters, second)
        window.stop_playback()
        self.assertEqual(window.progress_slider._chapters, ())
        self.start_worker.reset_mock()
        window._load_playback_chapters(track, 11)
        self.assertEqual(window.progress_slider._chapters, first)
        self.start_worker.assert_not_called()

    def test_chapter_slider_draws_proportional_gaps_and_shows_hover_name(self):
        window = self.window
        slider = window.progress_slider
        chapters = (VideoChapter(0, 20000, "Intro"), VideoChapter(20000, 60000, "A < B"),
                    VideoChapter(60000, 100000, "End"))
        for skin in ("default", "excel"):
            with self.subTest(skin=skin):
                window._set_skin(skin)
                slider.setEnabled(True)
                slider.set_duration(100000)
                slider.setValue(40000)
                slider.set_chapters(chapters)
                self.app.processEvents()
                option = QStyleOptionSlider()
                slider.initStyleOption(option)
                groove = slider.style().subControlRect(
                    QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderGroove, slider,
                )
                left, right = slider._handle_center(0), slider._handle_center(slider.maximum())
                y = groove.center().y()
                point = QPoint(round(left + 0.32 * (right - left)), y)
                self.assertEqual(slider._chapter_at(point), chapters[1])
                with patch.object(QToolTip, "showText") as tooltip:
                    self.app.sendEvent(slider, QHelpEvent(QEvent.Type.ToolTip, point, slider.mapToGlobal(point)))
                    tooltip.assert_called_once_with(slider.mapToGlobal(point), "<span>A &lt; B</span>", slider)
                image = slider.grab().toImage()
                scale = image.devicePixelRatio()
                colors = window._theme_colors()
                for fraction, color in ((0.1, "accent"), (0.5, "progress_unplayed"), (0.8, "progress_unplayed")):
                    x = round((left + fraction * (right - left)) * scale)
                    self.assertEqual(image.pixelColor(x, round(y * scale)), QColor(colors[color]))
                for fraction, adjacent in ((0.2, "accent"), (0.6, "progress_unplayed")):
                    x = round((left + fraction * (right - left)) * scale)
                    self.assertNotEqual(image.pixelColor(x, round(y * scale)), QColor(colors[adjacent]))

    def test_progress_slider_moves_between_samples_and_stops_on_seek(self):
        slider = self.window.progress_slider
        slider.set_duration(100750)
        self.assertEqual(slider.maximum(), 100750)
        slider.set_position(2000)
        slider.set_position(2100, smooth=True)
        animation = slider._position_animation
        self.assertEqual(slider.value(), 2000)
        animation.setCurrentTime(50)
        self.assertEqual(slider.value(), 2050)
        slider.sliderPressed.emit()
        animation.setCurrentTime(100)
        self.assertEqual(slider.value(), 2050)
        slider.set_position(15250)
        self.assertEqual(slider.value(), 15250)

    def test_same_button_opens_and_closes_the_queue_in_window_event_dispatch(self):
        button = self.window.playback_queue_button
        position = button.mapTo(self.window, button.rect().center())
        for visible in (True, False, True, False):
            QTest.mouseClick(self.window.windowHandle(), Qt.MouseButton.LeftButton, pos=position)
            self.app.processEvents()
            self.assertEqual(self.popup.isVisible(), visible)

        self.open_queue()
        QTest.mouseClick(self.window.windowHandle(), Qt.MouseButton.LeftButton, pos=QPoint(1, 1))
        self.app.processEvents()
        self.assertFalse(self.popup.isVisible())

        self.open_queue()
        QTest.keyClick(button, Qt.Key.Key_Escape)
        self.assertFalse(self.popup.isVisible())

    def test_popup_renders_rounded_corners(self):
        self.open_queue()
        underlay = QFrame(self.window)
        swatch = QColor("#cb4e2d")
        underlay.setStyleSheet(f"background-color: {swatch.name()};")
        underlay.setGeometry(self.popup.geometry())
        underlay.show()
        underlay.stackUnder(self.popup)
        self.app.processEvents()

        frame = self.window.grab()
        image = frame.toImage()
        scale = frame.devicePixelRatio()

        def color_at(point):
            return image.pixelColor(int(point.x() * scale), int(point.y() * scale))

        bounds = self.popup.geometry()
        for point in (bounds.topLeft(), bounds.topRight(), bounds.bottomLeft(), bounds.bottomRight()):
            self.assertEqual(color_at(point), swatch)
        self.assertEqual(color_at(bounds.topLeft() + QPoint(bounds.width() // 2, 0)),
                         QColor(self.window._theme_colors()["border"]))

    def test_reopening_the_same_queue_scrolls_back_to_its_first_song(self):
        self.store.add_tracks([Track(f"BV{number}", f"Song {number:02}", "Artist", "3:00", "", "")
                               for number in range(20)])
        self.window.refresh_library()
        self.open_queue()
        tracks = self.popup.tracks
        first_song = tracks.item(0)
        scrollbar = tracks.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), scrollbar.minimum())
        scrollbar.setValue(scrollbar.maximum())
        self.assertLess(tracks.visualItemRect(first_song).bottom(), 0)

        self.popup.hide()
        self.open_queue()
        self.assertIs(tracks.item(0), first_song)
        self.assertEqual(scrollbar.value(), scrollbar.minimum())
        self.assertEqual(tracks.visualItemRect(first_song).top(), 0)

    def test_double_click_plays_that_song_and_refreshes_the_open_queue(self):
        self.play(self.songs[1])
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("CDAB"))
        self.start_worker.reset_mock()
        self.double_click_queue_row(1)
        self.start_worker.assert_called_once()
        self.assertEqual(self.start_worker.call_args.args[0].args[0], self.songs[3])
        self.assertEqual(self.window.current_track, self.songs[3])
        self.assertTrue(self.popup.isVisible())
        self.assertEqual(self.queued_titles(), list("AB"))
        self.assertEqual(self.popup.tracks.visualItemRect(self.popup.tracks.item(0)).top(), 0)

        self.window.pending_play_id = None
        self.window._next_playlist_track(automatic=True)
        self.assertEqual(self.window.current_track, self.songs[0])
        self.assertEqual(self.queued_titles(), ["B"])
        self.window.pending_play_id = None
        self.window.play_next()
        self.assertEqual(self.window.current_track, self.songs[1])
        self.assertEqual(self.queued_titles(), [])

    def test_selecting_the_last_song_keeps_the_queue_empty_until_next_round(self):
        self.window._play_track(self.songs[1])
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("CDAB"))
        self.start_worker.reset_mock()
        self.double_click_queue_row(3)
        self.assertEqual(self.window.current_track, self.songs[1])
        self.start_worker.assert_not_called()
        self.assertEqual(self.queued_titles(), [])

        self.popup.hide()
        self.open_queue()
        self.assertEqual(self.queued_titles(), [])
        with patch.object(self.window, "_start_worker") as start_prefetch:
            self.window._schedule_next_audio_prefetch()
            start_prefetch.assert_not_called()

        self.window.pending_play_id = None
        self.window._next_playlist_track(automatic=True)
        self.assertEqual(self.window.current_track, self.songs[2])
        self.assertEqual(self.queued_titles(), list("DABC"))

    def test_double_click_can_restart_a_single_loop_song_played_from_search(self):
        searched = Track("BVsearch", "Search result", "Artist", "3:00", "", "")
        self.window._request_play_track(searched, record_history=True)
        self.window.pending_play_id = None
        self.window.repeat_button.click()
        self.open_queue()
        self.start_worker.reset_mock()
        self.double_click_queue_row(0)
        self.start_worker.assert_called_once()
        self.assertEqual(self.start_worker.call_args.args[0].args[0], searched)
        self.assertEqual(self.queued_titles(), [])
        self.window.pending_play_id = None
        self.window._next_playlist_track(automatic=True)
        self.assertEqual(self.window.current_track, searched)
        self.assertEqual(self.queued_titles(), [])

    def test_discover_collection_plays_parts_in_order_and_uses_the_same_queue(self):
        result = Track("BVcollection", "Collection", "Artist", "9:00", "", "")
        pages = [
            replace(result, title=f"P{number}", page_number=number, part_title=title)
            for number, title in ((3, ""), (1, "第一首"), (2, "第二首"))
        ]
        self.window._set_skin("excel")
        self.window.search_nav_button.click()
        self.window._append_search_results([result], 0)
        item = self.window.results.item(0)
        self.window._search_result_pages_prefetched(item, pages)
        self.double_click_result(item)
        self.open_queue()
        self.assertEqual(self.window.current_track.title, "P1")
        self.assertEqual(self.queued_titles(), ["P2", "P3", "P1"])
        captions = ["第二首", "P3", "第一首"]
        self.assertEqual([self.popup.tracks.item(i).text() for i in range(3)], captions)
        self.assertEqual([self.popup.tracks.item(i).toolTip() for i in range(3)], captions)
        for title in ("P2", "P3", "P1"):
            self.finish_current_track()
            self.assertEqual(self.window.current_track.title, title)

        self.select_new_playlist("Browsing", [self.songs[3]])
        self.window.refresh_library()
        self.assertEqual(self.queued_titles(), ["P2", "P3", "P1"])
        self.double_click_queue_row(1)
        self.assertEqual(self.window.current_track.title, "P3")
        self.assertEqual(self.queued_titles(), ["P1"])
        self.finish_current_track()
        self.assertEqual(self.window.current_track.title, "P1")
        self.window.toggle_search_result_pages(item)
        part_list = self.window.search_result_page_lists[id(item)]
        part_list.itemDoubleClicked.emit(part_list.item(2))
        self.assertEqual(self.window.current_track.title, "P2")
        self.assertEqual(self.queued_titles(), ["P3", "P1", "P2"])

    def test_discover_shuffle_waits_for_pages_and_keeps_a_full_round_in_sync(self):
        result = Track("BVcollection", "Collection", "Artist", "9:00", "", "")
        pages = [replace(result, title=f"P{number}", page_number=number) for number in (1, 2, 3)]
        self.start_worker.reset_mock()
        self.window.search_nav_button.click()
        self.window._append_search_results([result], 0)
        item = self.window.results.item(0)
        self.window.shuffle_button.click()
        self.double_click_result(item)
        self.open_queue()
        self.assertEqual(self.window.current_track, result)
        fetches = [call.args[0] for call in self.start_worker.call_args_list
                   if call.args[0].function is fetch_video_pages]
        self.assertEqual(len(fetches), 1)
        with patch("echoplay.ui.main_window.shuffle", side_effect=lambda ids: ids.reverse()):
            self.window._clear_search_results()
            fetches[0].signals.succeeded.emit(pages)
            self.app.processEvents()
            self.assertEqual(self.popup.mode_label.text(), "随机播放")
            self.assertEqual(self.queued_titles(), ["P3", "P2"])
            self.finish_current_track()
            self.assertEqual(self.window.current_track.title, "P3")
            self.assertEqual(self.queued_titles(), ["P2"])
            self.finish_current_track()
            self.assertEqual(self.window.current_track.title, "P2")
            self.assertEqual(self.queued_titles(), ["P3", "P2", "P1"])
            self.window._refresh_playback_queue_popup()
            self.assertEqual(self.queued_titles(), ["P3", "P2", "P1"])
            for title in ("P3", "P2", "P1"):
                self.finish_current_track()
                self.assertEqual(self.window.current_track.title, title)

    def test_discover_advances_after_pages_arrive_if_the_first_part_already_ended(self):
        result = Track("BVcollection", "Collection", "Artist", "0:05", "", "")
        pages = [replace(result, title=f"P{number}", page_number=number) for number in (1, 2)]
        self.window.search_nav_button.click()
        self.window._append_search_results([result], 0)
        item = self.window.results.item(0)
        self.double_click_result(item)
        self.window.active_play_id = result.playback_id
        self.start_worker.reset_mock()
        self.finish_current_track()
        self.start_worker.assert_not_called()
        with patch.object(QMediaPlayer, "mediaStatus", return_value=QMediaPlayer.MediaStatus.EndOfMedia):
            self.window._search_result_pages_prefetched(item, pages)
        self.assertEqual(self.window.current_track, pages[1])
        self.start_worker.assert_called_once()

    def test_discover_single_video_repeats_and_drops_metadata_for_older_requests(self):
        single = Track("BVsingle", "Single", "Artist", "3:00", "", "")
        older = replace(single, bvid="BVolder", title="Older collection")
        self.window.search_nav_button.click()
        self.window._append_search_results([older, single], 0)
        first_item, second_item = (self.window.results.item(index) for index in range(2))
        self.window._search_result_pages_prefetched(second_item, [single])
        self.double_click_result(first_item)
        self.double_click_result(second_item)
        self.window._search_result_pages_prefetched(first_item, [older, replace(older, page_number=2)])
        self.open_queue()
        self.assertEqual(self.window.current_track, single)
        for mode in ("列表循环", "随机播放"):
            self.window._set_playback_order(mode)
            self.assertEqual(self.popup.mode_label.text(), "单曲循环")
            self.assertEqual(self.queued_titles(), ["Single"])
            self.assertEqual(self.popup.tracks.item(0).text(), "Single")
            self.start_worker.reset_mock()
            self.finish_current_track()
            self.start_worker.assert_called_once()
            self.assertEqual(self.start_worker.call_args.args[0].args[0], single)
            self.assertEqual(self.window.current_track, single)
            self.assertEqual(self.window.shuffle_button.isChecked(), mode == "随机播放")
            self.assertEqual(self.window.repeat_button.isChecked(), mode == "列表循环")
        self.double_click_queue_row(0)
        self.assertEqual(self.queued_titles(), ["Single"])
        self.play(self.songs[0])
        self.assertEqual(self.popup.mode_label.text(), "随机播放")
        self.assertCountEqual(self.queued_titles(), ["B", "C", "D"])
        self.assertCountEqual([self.popup.tracks.item(i).text() for i in range(3)],
                              ["B  ·  Artist", "C  ·  Artist", "D  ·  Artist"])

    def test_history_collection_uses_the_recorded_part_and_the_shared_queue(self):
        result = Track("BVhistory", "Collection", "Artist", "09:00", "", "")
        pages = [replace(result, title=f"P{number}", page_number=number, part_title=f"第 {number} 首")
                 for number in (1, 2, 3)]
        self.store.record_playback(pages[1])
        self.window.sidebar_history_button.click()
        item = self.window.history_results.item(0)
        self.double_click_result(item)
        self.assertEqual(self.window.current_track, pages[1])
        fetches = [call.args[0] for call in self.start_worker.call_args_list
                   if call.args[0].function is fetch_video_pages]
        self.assertEqual(len(fetches), 1)

        self.open_queue()
        self.assertEqual(self.queued_titles(), ["P2"])
        fetches[0].signals.succeeded.emit(pages)
        self.app.processEvents()
        self.assertEqual(self.queued_titles(), ["P3", "P1", "P2"])
        self.assertEqual(self.popup.tracks.item(0).text(), "第 3 首")
        self.finish_current_track()
        self.assertEqual(self.window.current_track, pages[2])

        self.window.toggle_search_result_pages(item)
        part_list = self.window.search_result_page_lists[id(item)]
        part_list.itemDoubleClicked.emit(part_list.item(0))
        self.assertEqual(self.window.current_track, pages[0])
        with patch("echoplay.ui.main_window.shuffle", side_effect=lambda ids: ids.reverse()):
            self.window.shuffle_button.click()
            self.assertEqual(self.popup.mode_label.text(), "随机播放")
            self.assertEqual(self.queued_titles(), ["P3", "P2"])
            self.finish_current_track()
            self.assertEqual(self.window.current_track, pages[2])
            self.assertEqual(self.queued_titles(), ["P2"])

    def test_history_single_video_keeps_repeating_instead_of_loading_library_tracks(self):
        track = Track("BVhistory", "History song", "Artist", "03:00", "", "")
        self.store.record_playback(track)
        self.window.sidebar_history_button.click()
        item = self.window.history_results.item(0)
        self.window._search_result_pages_prefetched(item, [track])
        self.window.shuffle_button.click()
        self.double_click_result(item)
        self.open_queue()
        self.assertEqual(self.popup.mode_label.text(), "单曲循环")
        self.assertEqual(self.queued_titles(), [track.title])
        self.finish_current_track()
        self.assertEqual(self.window.current_track, track)
        self.assertEqual(self.queued_titles(), [track.title])

    def test_popup_sits_to_the_right_of_modes_and_list_loop_tracks_next_song(self):
        for skin in ("default", "excel"):
            self.window._set_skin(skin)
            for theme in ("light", "dark"):
                self.window._set_theme(theme)
                self.app.processEvents()
                button = self.window.playback_queue_button
                shuffle_button = self.window.shuffle_button
                rate_button = self.window.playback_speed_button
                self.assertGreater(rate_button.geometry().left(), shuffle_button.geometry().right())
                self.assertGreater(button.geometry().left(), rate_button.geometry().right())
                self.assertEqual(button.geometry().center().y(), shuffle_button.geometry().center().y())
                self.assertGreater(button.width(), shuffle_button.width())
                if skin == "excel":
                    self.assertEqual(button.height(), shuffle_button.height())
                else:
                    self.assertEqual(button.text(), "待播列表")
                self.assertFalse(button.icon().isNull())
                self.open_queue()
                self.assertEqual(button.mapToGlobal(button.rect().topLeft()).y() - 6,
                                 self.popup.mapToGlobal(QPoint(0, self.popup.height())).y())
                self.popup.hide()

        self.open_queue()
        self.assertEqual(self.queued_titles(), list("ABCD"))
        self.play(self.songs[1])
        self.assertEqual(self.popup.mode_label.text(), "列表循环")
        self.assertEqual(self.queued_titles(), list("CDAB"))
        self.window.play_next()
        self.assertEqual(self.window.current_track.title, "C")
        self.assertEqual(self.queued_titles(), list("DABC"))

    def test_single_loop_shows_the_current_track_and_manual_next_still_advances(self):
        self.window.repeat_button.click()
        self.open_queue()
        self.assertEqual(self.queued_titles(), [])
        self.assertTrue(self.popup.empty_message.isVisible())
        self.play(self.songs[1])
        self.assertEqual(self.queued_titles(), ["B"])
        self.window._next_playlist_track(automatic=True)
        self.assertEqual(self.window.current_track.title, "B")
        self.window.pending_play_id = None
        self.window.play_next()
        self.assertEqual(self.window.current_track.title, "C")
        self.assertEqual(self.queued_titles(), ["C"])

    def test_loop_shuffle_and_speed_controls(self):
        window = self.window
        window.repeat_button.click()
        self.assertEqual(window._selected_playback_order(), "单曲循环")
        window.shuffle_button.click()
        self.assertEqual(window._selected_playback_order(), "随机播放")
        self.assertFalse(window.repeat_button.isChecked())
        window.repeat_button.click()
        self.assertEqual(window._selected_playback_order(), "单曲循环")
        window.repeat_button.click()
        self.assertEqual(window._selected_playback_order(), "列表循环")
        for skin in ("default", "excel"):
            window._set_skin(skin)
            self.app.processEvents()
            button = window.playback_speed_button
            width = button.width()
            for rate, action in window.playback_rate_actions.items():
                action.trigger()
                self.app.processEvents()
                self.assertEqual(button.width(), width)
                self.assertEqual(button.text(), action.text())
                self.assertGreaterEqual(width, button.fontMetrics().horizontalAdvance(button.text()) + 8)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertTrue(window.playback_rate_menu.isVisible())
            self.assertEqual([action.text() for action in window.playback_rate_menu.actions()],
                             ["2.5×", "2×", "1.75×", "1.5×", "1.25×", "1×"])
            window.playback_rate_actions[2.5].trigger()
            window.playback_rate_menu.hide()
            self.assertEqual(button.text(), "2.5×")
            self.assertEqual(window.media_player.playbackRate(), 2.5)
            self.assertEqual(window.settings.value("playback/rate", type=float), 2.5)
            self.assertEqual([rate for rate, action in window.playback_rate_actions.items() if action.isChecked()], [2.5])

    def test_list_loop_uses_the_full_playlist_even_when_the_library_view_is_filtered(self):
        self.select_new_playlist("First", [self.songs[1], self.songs[3]])
        self.window.library_filter.setText("D")
        self.window.refresh_library()
        self.assertEqual(self.window.library_items.count(), 1)
        self.play(self.songs[3])
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("BD"))

        self.popup.hide()
        second_playlist = self.select_new_playlist("Second", [self.songs[0], self.songs[2]])
        self.assertEqual(self.window.library_items.count(), 0)
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("BD"))
        self.window.play_next()
        self.assertEqual(self.window.current_track.title, "B")
        self.assertEqual(self.queued_titles(), list("DB"))

        self.popup.hide()
        self.window.library_filter.clear()
        self.window.refresh_library()
        self.play(self.songs[2])
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("AC"))
        self.window.library_playlist_list.setCurrentRow(1)
        self.window._add_library_track_to_playlist(second_playlist, self.songs[3])
        self.assertEqual(self.queued_titles(), list("DAC"))

    def test_shuffle_and_queue_jump_stay_with_the_originating_playlist(self):
        self.select_new_playlist("Source", [self.songs[0], self.songs[1], self.songs[3]])
        self.window.library_filter.setText("B")
        self.window.refresh_library()
        self.play(self.songs[1])
        self.window.shuffle_button.click()
        self.select_new_playlist("Browsing", [self.songs[2]])
        with patch("echoplay.ui.main_window.shuffle", side_effect=lambda ids: ids.reverse()):
            self.open_queue()
            self.assertEqual(self.queued_titles(), list("DA"))
            self.double_click_queue_row(0)
            self.assertEqual(self.window.current_track.title, "D")
            self.assertEqual(self.queued_titles(), ["A"])
            self.window.pending_play_id = None
            self.window._next_playlist_track(automatic=True)
            self.assertEqual(self.window.current_track.title, "A")
            self.assertEqual(self.queued_titles(), [])

    def test_playing_the_same_loading_song_can_select_a_new_source_playlist(self):
        self.select_new_playlist("First", self.songs[:2])
        self.window.play_library_track(self.window.library_items.item(0))
        self.start_worker.reset_mock()
        self.select_new_playlist("Second", [self.songs[0], self.songs[2]])
        self.window.play_library_track(self.window.library_items.item(0))
        self.start_worker.assert_not_called()
        self.open_queue()
        self.assertEqual(self.queued_titles(), list("CA"))

    def test_shuffle_uses_the_same_upcoming_order_and_refreshes_on_playlist_changes(self):
        self.play(self.songs[1])
        self.window.shuffle_button.click()
        with patch("echoplay.ui.main_window.shuffle", side_effect=lambda ids: ids.reverse()) as shuffle:
            self.open_queue()
            self.assertEqual(self.queued_titles(), list("DCA"))
            self.popup.hide()
            self.open_queue()
            self.assertEqual(self.queued_titles(), list("DCA"))
            shuffle.assert_called_once()

            self.window.play_next()
            self.assertEqual(self.window.current_track.title, "D")
            self.assertEqual(self.queued_titles(), list("CA"))
            self.window.pending_play_id = None
            self.double_click_queue_row(1)
            self.assertEqual(self.window.current_track.title, "A")
            self.assertEqual(self.queued_titles(), [])

            self.select_new_playlist("Subset", [self.songs[1], self.songs[3]])
            self.assertEqual(self.queued_titles(), [])
            self.play(self.songs[1])
            self.assertEqual(self.queued_titles(), ["D"])

    def test_shuffle_double_click_keeps_only_the_songs_below_the_selected_row(self):
        self.play(self.songs[1])
        self.window.shuffle_button.click()
        with patch("echoplay.ui.main_window.shuffle", side_effect=lambda ids: ids.reverse()) as shuffle:
            self.open_queue()
            self.assertEqual(self.queued_titles(), list("DCA"))
            self.double_click_queue_row(1)
            self.assertEqual(self.window.current_track.title, "C")
            self.assertEqual(self.queued_titles(), ["A"])
            self.window.pending_play_id = None
            self.window._next_playlist_track(automatic=True)
            self.assertEqual(self.window.current_track.title, "A")
            self.assertEqual(self.queued_titles(), [])
            shuffle.assert_called_once()
