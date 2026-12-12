import os
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QCursor, QEnterEvent, QHoverEvent, QWheelEvent
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QInputDialog, QMenu, QMessageBox

from echoplay.library_naming import TitleSuggestions
from echoplay.models import CreatorSubscription, Track
from echoplay.services.bilibili import fetch_video_pages
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.library_add_dialog import LibraryAddDialog
from echoplay.ui.playlist_create_dialog import PlaylistCreateDialog


class LibraryArtistTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
        self.app.setOrganizationName("EchoPlayTests")
        self.app.setApplicationName("LibraryArtists")
        self.store = LibraryStore(Path(directory) / "library.db")
        self.tracks = [
            Track(f"BV{index}", title, author, "3:00", "", "", artist=artist)
            for index, (title, author, artist) in enumerate((
                ("Z song", "Uploader", "周杰伦"),
                ("安静", "Other uploader", "周杰伦"),
                ("A song", "Uploader", "周杰伦"),
                ("彩虹", "Uploader", "周杰伦"),
                ("十年", "陈奕迅", None),
                ("Second Band", "Zebra", None),
                ("First Band", "Uploader", "aster"),
                ("Instrumental", "Uploader", ""),
            ))
        ]
        self.store.add_tracks(self.tracks)
        self.playlist_id = self.store.create_playlist("收藏")
        self.store.add_track_to_playlist(self.playlist_id, self.tracks[4])
        self.enterContext(patch("echoplay.ui.main_window.load_session", return_value={}))
        self.enterContext(patch.object(MainWindow, "_start_worker"))
        self.window = MainWindow(self.store)
        self.addCleanup(self.window.close)
        self.window.page_stack.setCurrentWidget(self.window.library_tab)
        self.window.show()
        self.app.processEvents()

    def toggle_browse_mode(self):
        window = self.window
        button = window.library_browse_modes.button(int(not window.library_by_artist))
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()

    def select_artist(self, name):
        sidebar = self.window.library_playlist_list
        item = next(sidebar.item(i) for i in range(sidebar.count()) if sidebar.item(i).text() == name)
        QTest.mouseClick(sidebar.viewport(), Qt.MouseButton.LeftButton, pos=sidebar.visualItemRect(item).center())
        self.app.processEvents()

    def visible_titles(self):
        window = self.window
        rows = window.favorite_results if window.library_browse_modes.button(2).isChecked() else window.library_items
        return [rows.item(i).data(Qt.ItemDataRole.UserRole).title for i in range(rows.count())]

    def test_sidebar_reordering_persists_independently_with_fixed_all_rows(self):
        window = self.window
        sidebar = window.library_playlist_list
        self.store.create_playlist("第二个歌单")
        self.store.create_playlist("第三个歌单")
        first_folder = self.store.create_playlist("第一个收藏夹", favorites=True)
        self.store.create_playlist("第二个收藏夹", favorites=True)
        self.store.create_playlist("第三个收藏夹", favorites=True)
        window._refresh_library_playlists()

        def drag(source, target):
            start = sidebar.visualItemRect(sidebar.item(source)).center()
            end = sidebar.visualItemRect(sidebar.item(target)).center()
            QTest.mousePress(sidebar.viewport(), Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(sidebar.viewport(), end)
            QTest.mouseRelease(sidebar.viewport(), Qt.MouseButton.LeftButton, pos=end)

        for favorites, skin, pinned in ((False, "default", "全部歌曲"), (True, "excel", "全部收藏")):
            with self.subTest(favorites=favorites):
                window._set_skin(skin)
                window.library_browse_modes.button(2 if favorites else 0).click()
                self.app.processEvents()
                self.assertEqual(sidebar.item(0).text(), pinned)
                self.assertFalse(sidebar.item(0).flags() & Qt.ItemFlag.ItemIsDragEnabled)
                self.assertTrue(sidebar.item(3).flags() & Qt.ItemFlag.ItemIsDragEnabled)
                before = self.store.list_playlists(favorites=favorites)
                drag(0, 3)
                self.assertEqual(self.store.list_playlists(favorites=favorites), before)
                drag(3, 0)
                self.assertEqual(sidebar.currentItem().text(), before[-1][1])
                self.assertEqual(sidebar.item(0).text(), pinned)
                reopened = LibraryStore(self.store.path)
                self.assertEqual(reopened.list_playlists(favorites=favorites), [before[-1], *before[:-1]])
                if not favorites:
                    self.assertEqual(reopened.list_playlists(favorites=True)[0][0], first_folder)

        window.library_browse_modes.button(0).click()
        self.assertEqual(sidebar.item(1).text(), "第三个歌单")
        window.library_browse_modes.button(1).click()
        self.assertFalse(sidebar.item(1).flags() & Qt.ItemFlag.ItemIsDragEnabled)

    def test_dragged_collection_floats_within_the_sidebar_and_animates_the_gap(self):
        window = self.window
        sidebar = window.library_playlist_list
        for favorites, skin in ((False, "default"), (True, "excel")):
            with self.subTest(skin=skin):
                for name in ("升序一", "升序二", "升序三"):
                    self.store.create_playlist(name, favorites=favorites)
                window._set_skin(skin)
                window.library_browse_modes.button(2 if favorites else 0).click()
                window._refresh_library_playlists()
                self.app.processEvents()
                original = self.store.list_playlists(favorites=favorites)
                last_row = sidebar.count() - 1
                last = sidebar.visualItemRect(sidebar.item(last_row))
                viewport = sidebar.viewport()
                area = sidebar._drag_area()
                QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=last.center())
                QTest.mouseMove(viewport, QPoint(last.center().x(), 1))
                self.assertEqual(sidebar._floating_rect(area).top(), area.top())
                self.assertEqual(sidebar._floating_rect(area).left(), last.left())
                self.assertEqual(sidebar._drop_row, 1)
                self.assertEqual(self.store.list_playlists(favorites=favorites), original)
                sidebar._row_animation.setCurrentTime(sidebar._row_animation.duration() // 2)
                animated_offset = sidebar._offset_for_row(1)
                self.assertGreater(animated_offset, 0)
                self.assertLess(animated_offset, last.height())
                sidebar._row_animation.setCurrentTime(sidebar._row_animation.duration())
                self.assertEqual(sidebar._offset_for_row(1), last.height())
                QTest.mouseMove(viewport, QPoint(viewport.width() + 60, viewport.height() + 50))
                self.assertEqual(sidebar._floating_rect(area).bottom(), area.bottom())
                self.assertEqual(sidebar._floating_rect(area).left(), last.left())
                QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=QPoint(last.center().x(), 1))
                self.assertEqual(self.store.list_playlists(favorites=favorites), [original[-1], *original[:-1]])
                self.assertIsNone(sidebar._drop_row)

                first = sidebar.visualItemRect(sidebar.item(1))
                QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=first.center())
                QTest.mouseMove(viewport, last.bottomLeft() + QPoint(6, 0))
                sidebar._row_animation.setCurrentTime(sidebar._row_animation.duration() // 2)
                self.assertLess(sidebar._offset_for_row(2), 0)
                QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=last.bottomLeft() + QPoint(6, 0))
                self.assertEqual(self.store.list_playlists(favorites=favorites), original)

    def test_drag_scrolls_at_both_edges_and_stops_in_center(self):
        window = self.window
        sidebar = window.library_playlist_list
        viewport = sidebar.viewport()
        bar = sidebar.verticalScrollBar()
        for skin, favorites in (("default", False), ("excel", True)):
            with self.subTest(skin=skin):
                window._set_skin(skin)
                window.library_browse_modes.button(2 if favorites else 0).click()
                for index in range(40):
                    self.store.create_playlist(f"List {index}", favorites=favorites)
                window._refresh_library_playlists()
                self.app.processEvents()
                original = self.store.list_playlists(favorites=favorites)
                bar.setValue(0)
                x = viewport.rect().center().x()
                start = sidebar.visualItemRect(sidebar.item(1)).center()
                QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
                bottom = QPoint(x, viewport.height() + 5)
                try:
                    QTest.mouseMove(viewport, QPoint(x, viewport.height() - 18))
                    QTest.qWait(240)
                    self.assertGreater(bar.value(), 0)
                    QTest.mouseMove(viewport, viewport.rect().center())
                    stopped = bar.value()
                    QTest.qWait(70)
                    self.assertEqual(bar.value(), stopped)
                    QTest.mouseMove(viewport, QPoint(x, -5))
                    QTest.qWait(180)
                    self.assertEqual(bar.value(), 0)
                    self.assertEqual(sidebar._drop_row, 1)
                    QTest.mouseMove(viewport, bottom)
                    for _ in range(300):
                        if not sidebar._drag_scroll.isActive():
                            break
                        sidebar._scroll_while_dragging()
                    self.assertEqual(bar.value(), bar.maximum())
                    self.assertEqual(sidebar._drop_row, sidebar.count())
                finally:
                    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=bottom)
                self.assertFalse(sidebar._drag_scroll.isActive())
                self.assertEqual(self.store.list_playlists(favorites=favorites), original[1:] + original[:1])

    def test_switch_uses_the_playlist_sidebar_and_sorts_artists_and_their_tracks(self):
        window = self.window
        sidebar = window.library_playlist_list
        by_playlist, by_artist = (window.library_browse_modes.button(index) for index in (0, 1))
        sidebar.setCurrentRow(1)
        for skin in ("default", "excel"):
            window._set_skin(skin)
            for theme in ("light", "dark"):
                window._set_theme(theme)
                self.app.processEvents()
                self.assertTrue(by_playlist.isChecked())
                self.assertTrue(by_artist.isVisible())
                self.assertTrue(all(sidebar.item(row).icon().isNull() == (skin == "excel")
                                    for row in range(sidebar.count())))
                self.assertGreater(window.add_playlist_button.geometry().top(),
                                   sidebar.geometry().bottom())
                self.toggle_browse_mode()
                self.assertTrue(by_artist.isChecked())
                self.assertFalse(window.add_playlist_button.isVisible())
                self.assertEqual([sidebar.item(i).text() for i in range(sidebar.count())],
                                 ["aster", "Zebra", "陈奕迅", "未知歌手", "周杰伦"])
                self.select_artist("周杰伦")
                self.assertEqual(self.visible_titles(), ["A song", "Z song", "安静", "彩虹"])
                self.select_artist("陈奕迅")
                self.assertEqual(self.visible_titles(), ["十年"])
                self.select_artist("未知歌手")
                self.assertEqual(self.visible_titles(), ["Instrumental"])

                self.toggle_browse_mode()
                self.assertTrue(window.add_playlist_button.isVisible())
                self.assertEqual(sidebar.currentItem().data(Qt.ItemDataRole.UserRole), self.playlist_id)
                self.assertEqual(self.visible_titles(), ["十年"])

    def test_artist_playback_uses_all_tracks_by_the_selected_artist(self):
        window = self.window
        self.toggle_browse_mode()
        self.select_artist("周杰伦")
        window.library_filter.setText("安静")
        window.refresh_library()
        self.assertEqual(self.visible_titles(), ["安静"])
        window.play_library_track(window.library_items.item(0))
        window.pending_play_id = None
        self.assertEqual([track.title for track in window.playlist], ["A song", "Z song", "安静", "彩虹"])
        self.toggle_browse_mode()
        window.play_next()
        self.assertEqual(window.current_track.title, "彩虹")
        self.assertEqual(window.current_track.artist, "周杰伦")

    def test_artist_search_matches_row_hover_width_and_filters_names(self):
        window = self.window
        search = window.artist_search_input
        sidebar = window.library_playlist_list
        artist_tab = window.library_browse_modes.button(1)
        self.store.add_tracks([
            Track(f"BVArtist{number}", "Song", f"Artist {number:02}", "3:00", "", "")
            for number in range(40)
        ])

        def assert_aligned_to_row():
            viewport = sidebar.viewport()
            row = sidebar.visualItemRect(sidebar.item(0))
            self.assertEqual(search.width(), row.width())
            self.assertEqual(search.mapTo(window, QPoint()).x(),
                             viewport.mapTo(window, row.topLeft()).x())

        self.assertFalse(search.isVisible())
        artist_tab.click()
        for skin in ("default", "excel"):
            with self.subTest(skin=skin):
                window._set_skin(skin)
                window._resize_sidebar(230 if skin == "default" else 265)
                self.app.processEvents()
                self.assertTrue(search.isVisible())
                self.assertEqual(search.height(), artist_tab.height())
                self.assertTrue(sidebar.verticalScrollBar().isVisible())
                assert_aligned_to_row()
                self.assertGreaterEqual(search.mapTo(window, QPoint()).y(),
                                        artist_tab.mapTo(window, QPoint(0, artist_tab.height())).y())
                search.clear()
                with patch.object(self.store, "list_artists", wraps=self.store.list_artists) as artists:
                    QTest.keyClicks(search, "  zeBRA ")
                    self.app.processEvents()
                    self.assertEqual([sidebar.item(index).text() for index in range(sidebar.count())], ["Zebra"])
                    self.assertEqual(self.visible_titles(), ["Second Band"])
                    self.assertFalse(sidebar.verticalScrollBar().isVisible())
                    assert_aligned_to_row()
                    artists.assert_not_called()
                search.setText("未知")
                self.assertEqual(sidebar.currentItem().text(), "未知歌手")
                self.assertEqual(self.visible_titles(), ["Instrumental"])
                search.setText("没有匹配")
                self.assertEqual(sidebar.count(), 0)
                self.assertEqual(window.library_items.count(), 0)
                self.assertEqual(window.playlist, [])
                search.clear()
                self.assertGreater(sidebar.count(), 1)
            window.library_browse_modes.button(0).click()
            self.assertFalse(search.isVisible())
            self.assertEqual(sidebar.item(0).text(), "全部歌曲")
            window.library_browse_modes.button(2).click()
            self.assertFalse(search.isVisible())
            artist_tab.click()

    def test_favorites_have_independent_folders_tracks_and_playback(self):
        window = self.window
        sidebar = window.library_playlist_list
        by_playlist = window.library_browse_modes.button(0)
        by_favorites = window.library_browse_modes.button(2)
        sidebar.setCurrentRow(1)
        track = Track("BVFavorite", "Favorite only", "Author", "3:00", "", "")

        by_favorites.click()
        self.assertEqual([sidebar.item(0).text(), window.library_title.text()], ["全部收藏"] * 2)
        self.assertEqual(window.add_playlist_button.text(), "新建收藏夹")
        self.assertEqual(self.visible_titles(), [])
        def create_empty_folder(dialog):
            dialog.name_input.setText("收藏")
            dialog.accept()
            return dialog.result()

        with patch.object(PlaylistCreateDialog, "exec", create_empty_folder):
            window.add_playlist_button.click()
        self.assertEqual(window.selected_favorite_folder_id, self.playlist_id)
        self.assertEqual(sidebar.currentItem().text(), "收藏")
        self.assertEqual(self.store.list_playlists(), self.store.list_playlists(favorites=True))

        window.search_nav_button.click()
        window._append_search_results([track], 0)
        self.app.processEvents()

        class FavoriteMenu(QMenu):
            def exec(self, _position):
                submenu = next(action.menu() for action in self.actions() if action.text() == "收藏到")
                return next(action for action in submenu.actions() if action.text() == "收藏")

        with patch("echoplay.ui.main_window.QMenu", FavoriteMenu):
            window.show_search_result_context_menu(window.results.visualItemRect(window.results.item(0)).center())
        by_favorites.click()
        self.assertEqual(self.visible_titles(), [track.title])
        self.assertEqual(self.store.list_favorites(self.playlist_id), [track])
        self.assertFalse(self.store.contains(track))
        window.play_search_result(window.favorite_results.item(0))
        self.assertEqual(window.current_track, track)
        self.assertEqual(window.playlist, [track])
        by_playlist.click()
        self.assertEqual(self.visible_titles(), ["十年"])
        self.assertEqual(window.playlist, [track])
        self.assertEqual(window.add_playlist_button.text(), "新建歌单")

        by_favorites.click()
        with patch.object(QInputDialog, "getText", return_value=("改名", True)):
            window._rename_library_playlist()
        self.assertEqual(sidebar.currentItem().text(), "改名")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window._delete_library_playlist()
        self.assertEqual(sidebar.currentItem().text(), "全部收藏")
        self.assertEqual(self.visible_titles(), [track.title])
        self.assertEqual(window.playlist, [])
        reopened = LibraryStore(self.store.path)
        self.assertEqual(reopened.list_playlists(), [(self.playlist_id, "收藏")])
        self.assertEqual(reopened.list_playlists(favorites=True), [])
        self.assertEqual(reopened.list_favorites(), [track])

    def test_favorite_membership_and_library_deletions_are_independent(self):
        store = self.store
        track = self.tracks[4]
        folder = store.create_playlist("Favorites", favorites=True)
        self.assertTrue(store.add_favorite(track, folder))
        self.assertFalse(store.add_favorite(track, folder))
        self.assertEqual(store.remove_favorites([track], folder), 1)
        self.assertEqual(store.list_favorites(), [track])
        self.assertEqual(store.list_favorites(folder), [])
        self.assertEqual(store.list_playlist_tracks(self.playlist_id), [track])

        store.add_favorite(track, folder)
        self.assertEqual(store.remove_favorites([track]), 1)
        self.assertEqual(store.list_favorites(folder), [])
        self.assertEqual(store.list_playlist_tracks(self.playlist_id), [track])

        store.add_favorite(track, folder)
        store.remove(track.bvid, track.page_number, track.is_standalone)
        self.assertEqual(store.list_playlist_tracks(self.playlist_id), [])
        self.assertEqual(store.list_favorites(folder), [track])

        store.delete_playlist(folder, favorites=True)
        with self.assertRaises(sqlite3.IntegrityError):
            store.add_favorite(self.tracks[0], folder)
        self.assertEqual(store.list_favorites(), [track])

    def test_renaming_a_favorite_updates_each_folder_without_renaming_the_library_track(self):
        window = self.window
        track = self.tracks[4]
        folder = self.store.create_playlist("自建收藏夹", favorites=True)
        self.store.add_favorite(track, folder)
        window.library_browse_modes.button(2).click()
        sidebar = window.library_playlist_list
        sidebar.setCurrentRow(1)
        self.app.processEvents()

        testcase = self

        class RenameMenu(QMenu):
            def exec(self, _position):
                testcase.assertNotIn("收藏到", [action.text() for action in self.actions()])
                return next(action for action in self.actions() if action.text() == "重命名")

        listing = window.favorite_results
        point = listing.visualItemRect(listing.item(0)).center()
        with patch("echoplay.ui.main_window.QMenu", RenameMenu), \
                patch.object(QInputDialog, "getText", return_value=("  我的收藏名称  ", True)):
            listing.customContextMenuRequested.emit(point)
        self.assertEqual(self.visible_titles(), ["我的收藏名称"])
        sidebar.setCurrentRow(0)
        self.assertEqual(self.visible_titles(), ["我的收藏名称"])
        reopened = LibraryStore(self.store.path)
        self.assertEqual(reopened.list_favorites(folder)[0].title, "我的收藏名称")
        self.assertEqual(reopened.list_favorites()[0].video_title, track.title)
        self.assertEqual(reopened.list_playlist_tracks(self.playlist_id), [track])

    def test_discovery_recommends_played_playlists_and_current_favorites(self):
        window = self.window
        track = self.tracks[4]
        other = self.store.create_playlist("Other")
        self.store.add_track_to_playlist(other, track)
        window._refresh_library_playlists()
        window.library_playlist_list.setCurrentRow(1)
        window.play_library_track(window.library_items.item(0))
        self.assertEqual(self.store.discovery_recommendations(), [(None, "全部歌曲", len(self.tracks))])
        window.pending_play_id = None
        window.active_play_id = track.playback_id
        window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
        self.assertEqual(self.store.list_playback_history(), [])
        self.store.record_playlist_playback(other, track)
        self.store.record_playlist_playback(self.playlist_id, track)
        self.assertEqual([key for key, _, _ in LibraryStore(self.store.path).discovery_recommendations()],
                         [self.playlist_id, other, None])
        self.store.add_favorite(track)
        self.store.rename_favorite(track, "Renamed")
        window.search_nav_button.click()
        for skin in ("default", "excel", "default"):
            window._set_skin(skin)
            self.app.processEvents()
            cards = [card for card in window.recommendation_cards if card.isVisible()]
            self.assertEqual([card.text() for card in cards], ["收藏", "Other", "全部歌曲", "Renamed"])
            self.assertEqual(cards[0].width(), window.discovery_cards[0].width())
        cards[1].click()
        self.assertEqual(window.selected_library_playlist_id, other)
        self.assertTrue(window.library_tab.isVisible())
        window.search_nav_button.click()
        cards[3].click()
        self.assertTrue(window.favorite_results.isVisible())
        self.assertEqual(window.current_track.title, "Renamed")
        self.store.remove_favorites([track])
        self.store.delete_playlist(other)
        window.search_nav_button.click()
        self.assertEqual(window.recommendation_count, 2)
        window.search_input.setText("test")
        self.assertFalse(window.recommendation_heading.isVisible())

    def test_all_songs_moves_with_recent_playlist_and_favorite_plays(self):
        window = self.window
        track = self.tracks[4]
        self.store.add_favorite(track)
        self.store.record_playlist_playback(self.playlist_id, track)
        window.library_playlist_list.setCurrentRow(1)
        window.search_nav_button.click()
        cards = window.recommendation_cards

        def started():
            window.pending_play_id = None
            window.active_play_id = window.current_track.playback_id
            window._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)

        self.assertEqual(cards[1].text(), "全部歌曲")
        cards[1].playRequested.emit()
        self.assertEqual(len(window.playlist), len(self.tracks))
        self.assertEqual(window.current_track, window.playlist[0])
        self.assertEqual(cards[1].text(), "全部歌曲")
        started()
        self.assertEqual(cards[0].text(), "全部歌曲")
        cards[2].playRequested.emit()
        started()
        self.assertEqual([card.text() for card in cards[:3]], [track.title, "全部歌曲", "收藏"])
        cards[2].playRequested.emit()
        started()
        self.assertEqual([card.text() for card in cards[:3]], ["收藏", track.title, "全部歌曲"])
        self.assertEqual([title for _, title, _ in LibraryStore(self.store.path).discovery_recommendations()],
                         ["收藏", track.title, "全部歌曲"])
        cards[2].click()
        self.assertIsNone(window.selected_library_playlist_id)
        self.assertEqual(window.library_items.count(), len(self.tracks))

    def test_recommendation_play_icon_only_on_hover_and_keeps_discovery_open(self):
        window = self.window
        self.store.record_playlist_playback(self.playlist_id, self.tracks[4])
        video = Track("BVseries", "Series", "UP", "30:00", "", "", page_count=3)
        self.store.add_favorite(video)
        self.store.save_favorite_progress(video, 2, 45_000)
        window.search_nav_button.click()
        playlist, all_songs, favorite = window.recommendation_cards[:3]
        def move_to(widget):
            QTest.mouseMove(window.windowHandle(), widget.mapTo(window, widget.rect().center()))

        for skin in ("default", "excel"):
            window._set_skin(skin)
            self.app.processEvents()
            for card in (playlist, all_songs, favorite):
                self.assertEqual(card.toolTip(), "")
                point = card.play_rect().center()
                def icon_color():
                    pixmap = card.grab()
                    return pixmap.toImage().pixelColor(point * pixmap.devicePixelRatio())
                move_to(window.search_nav_button)
                background = icon_color()
                move_to(card)
                self.assertEqual(icon_color().name(), window._theme_colors()["accent"])
                QTest.mouseMove(window.windowHandle(), card.mapTo(window, point))
                self.assertEqual(icon_color().name(), "#ffffff")
                move_to(card)
                self.assertEqual(icon_color().name(), window._theme_colors()["accent"])
                QTest.mouseMove(window.windowHandle(), card.mapTo(window, point))
                QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=point)
                self.assertTrue(window.discovery_row.isVisible())
                move_to(window.search_nav_button)
                self.assertNotEqual(icon_color().name(), window._theme_colors()["accent"])
                self.assertNotEqual(background.name(), window._theme_colors()["accent"])
                if card is playlist:
                    self.assertEqual(window._playback_library_scope, self.playlist_id)
                    self.assertEqual(window.current_track, self.tracks[4])
                elif card is all_songs:
                    self.assertIsNone(window._playback_library_scope)
                    self.assertEqual(window.current_track, window.playlist[0])
                else:
                    self.assertEqual(window.current_track.page_number, 2)
                    self.assertEqual(window._favorite_resume_ms, 45_000)

    def test_favorite_collection_resumes_last_part_and_respects_explicit_selection(self):
        window = self.window
        root = Track("BVseries", "Series", "UP", "09:00", "", "", page_count=3)
        pages = [replace(root, page_number=i, part_title=f"Part {i}") for i in range(1, 4)]
        self.store.add_favorite(root)
        window.library_browse_modes.button(2).click()
        item = window.favorite_results.item(0)
        window._search_result_pages_loaded(item, pages)
        parts = window.search_result_page_lists[id(item)]
        parts.itemDoubleClicked.emit(parts.item(1))
        window.pending_play_id = None
        window.active_play_id = pages[1].playback_id
        player = window.media_player
        with patch.object(player, "position", return_value=62_345), patch.object(player, "duration", return_value=180_000):
            window.stop_playback()
        self.assertEqual(LibraryStore(self.store.path).favorite_progress(root), (2, 62_345))
        window.play_search_result(item)
        self.assertEqual(window.current_track, pages[1])
        self.assertEqual(window.playlist, pages)
        window.pending_play_id = None
        window.active_play_id = pages[1].playback_id
        with patch.object(player, "duration", return_value=180_000), patch.object(player, "setPosition") as seek:
            with patch.object(player, "isSeekable", return_value=False):
                window._on_duration_changed(180_000)
                seek.assert_not_called()
            with patch.object(player, "isSeekable", return_value=True):
                with patch.object(player, "mediaStatus", return_value=QMediaPlayer.MediaStatus.LoadingMedia):
                    window._on_seekable_changed(True)
                    seek.assert_not_called()
                with patch.object(player, "mediaStatus", return_value=QMediaPlayer.MediaStatus.LoadedMedia):
                    window._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)
                    window._on_seekable_changed(True)
                seek.assert_called_once_with(62_345)
        parts.itemDoubleClicked.emit(parts.item(0))
        self.assertEqual(window.current_track, pages[0])
        self.assertEqual(window._favorite_resume_ms, 0)
        window.pending_play_id = None
        window.active_play_id = pages[0].playback_id
        window._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
        self.assertEqual(self.store.favorite_progress(root), (2, 0))
        self.assertEqual(window.current_track, pages[1])
        self.assertEqual(window._playing_favorite, root)
        window._play_track(pages[2])
        window.pending_play_id = None
        window.active_play_id = pages[2].playback_id
        window._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
        self.assertIsNone(self.store.favorite_progress(root))

    def test_favorite_resume_before_page_metadata_arrives(self):
        window = self.window
        root = Track("BVseries", "Series", "UP", "30:00", "", "https://www.bilibili.com/video/BVseries/?p=1")
        self.store.add_favorite(root)
        self.store.save_favorite_progress(root, 3, 15_000)
        window.library_browse_modes.button(2).click()
        item = window.favorite_results.item(0)
        window.play_search_result(item)
        self.assertEqual(window.current_track.page_number, 3)
        self.assertTrue(window.current_track.page_url.endswith("?p=3"))
        self.assertEqual(window._favorite_resume_ms, 15_000)
        pages = [replace(root, page_number=i, page_count=3) for i in range(1, 4)]
        window._search_result_pages_prefetched(item, pages)
        self.assertEqual(window.playlist, pages)
        self.assertEqual(window.current_track, pages[2])
        window.stop_playback()
        self.assertEqual(self.store.favorite_progress(root), (3, 15_000))

    def test_long_favorite_progress_survives_cache_cleanup_and_is_isolated(self):
        window = self.window
        track = Track("BVlong", "Long", "UP", "60:00", "", "", page_count=1)
        self.store.add_favorite(track)
        window.library_browse_modes.button(2).click()
        item = window.favorite_results.item(0)
        window.play_search_result(item)
        window.pending_play_id = None
        window.active_play_id = track.playback_id
        player = window.media_player
        with patch.object(player, "position", return_value=70_000), patch.object(player, "duration") as duration:
            duration.return_value = 180_000
            window._on_playback_state_changed(QMediaPlayer.PlaybackState.PausedState)
            self.assertIsNone(self.store.favorite_progress(track))
            duration.return_value = 3_600_000
            window._favorite_save_at = 0
            window._on_position_changed(70_000)
            self.assertEqual(self.store.favorite_progress(track), (1, 70_000))
            window.stop_playback()
        window.settings_cache_clear.click()
        window.play_search_result(item)
        self.assertEqual(window._favorite_resume_ms, 70_000)
        window.stop_playback()
        window._request_play_track(track, record_history=True)
        self.assertEqual(window._favorite_resume_ms, 0)
        self.assertEqual(self.store.favorite_progress(track), (1, 70_000))
        self.store.remove_favorites([track])
        self.assertIsNone(self.store.favorite_progress(track))

    def test_favorite_collection_click_loads_and_toggles_details_like_search(self):
        window = self.window
        collection = Track("BVCollection", "自定义收藏名称", "UP", "06:00", "", "", page_count=2)
        first = replace(collection, title="原标题", part_title="第一首")
        second = replace(first, page_number=2, part_title="第二首")
        standalone = replace(second, title="单独收藏", is_standalone=True)
        folder = self.store.create_playlist("我的收藏夹", favorites=True)
        self.store.add_favorite(collection, folder)
        self.store.add_favorite(standalone, folder)
        window.library_browse_modes.button(2).click()
        self.app.processEvents()
        listing = window.favorite_results
        item = next(listing.item(index) for index in range(listing.count())
                    if listing.item(index).data(Qt.ItemDataRole.UserRole) == collection)
        row = window.search_result_containers[id(item)].layout().itemAt(0).widget()
        panel = window.search_result_page_panels[id(item)]
        self.assertNotIn(id(item), window.search_result_page_lists)

        def click_row(widget):
            QTest.mouseClick(widget, Qt.MouseButton.LeftButton,
                             pos=QPoint(widget.width() // 2, 10))
            self.assertTrue(window.search_result_click_timer.isActive())
            window.search_result_click_timer.stop()
            window._process_pending_search_result_click()
            self.app.processEvents()

        with patch.object(window, "_start_worker") as start:
            self.assertTrue(listing.isVisible())
            self.assertTrue(window.search_result_collection_badges[id(item)].isVisible())
            self.assertTrue(panel.isHidden())
            click_row(row)
            worker = start.call_args.args[0]
            self.assertIs(worker.function, fetch_video_pages)
            worker.signals.succeeded.emit([first, second])
            self.app.processEvents()
            self.assertFalse(panel.isHidden())
            details = window.search_result_page_lists[id(item)]
            self.assertEqual([details.item(i).text() for i in range(details.count())], ["第一首", "第二首"])
            start.reset_mock()

            for skin in ("default", "excel", "default", "excel"):
                window._set_skin(skin)
                self.app.processEvents()
                self.assertTrue(panel.isVisible())
                self.assertTrue(row.button.isHidden())
                if skin == "excel":
                    self.assertGreater(row.badge.geometry().right(), row.width() * 0.9)
                expanded_height = listing.visualItemRect(item).height()
                click_row(row)
                self.assertTrue(panel.isHidden())
                self.assertLess(listing.visualItemRect(item).height(), expanded_height)
                click_row(row)
                self.assertTrue(panel.isVisible())
                self.assertIs(window.search_result_page_lists[id(item)], details)
            start.assert_not_called()

            window.library_playlist_list.setCurrentRow(1)
            self.app.processEvents()
            # The same saved video expands in a specific folder using the cached pages.
            item = next(listing.item(i) for i in range(listing.count())
                        if listing.item(i).data(Qt.ItemDataRole.UserRole) == collection)
            panel = window.search_result_page_panels[id(item)]
            if panel.isHidden():
                click_row(window.search_result_containers[id(item)].layout().itemAt(0).widget())
            self.assertTrue(panel.isVisible())
            part_item = next(listing.item(i) for i in range(listing.count())
                             if listing.item(i).data(Qt.ItemDataRole.UserRole) == standalone)
            part_row = window.search_result_containers[id(part_item)].layout().itemAt(0).widget()
            self.assertTrue(part_row.button.isHidden())
            click_row(part_row)
            self.assertTrue(window.search_result_page_panels[id(part_item)].isHidden())
            start.assert_not_called()
            details = window.search_result_page_lists[id(item)]
            details.itemDoubleClicked.emit(details.item(1))
            self.assertEqual(window.current_track, second)
            self.assertEqual(window.playlist, [first, second])
            self.assertFalse(self.store.contains(collection))

    def test_legacy_favorite_recovers_known_collection_metadata_and_keeps_it_after_rename(self):
        window = self.window
        collection = Track("BVLegacy", "Original", "UP", "06:00", "", "")
        pages = [replace(collection, page_number=number, part_title=f"P{number}") for number in (1, 2)]
        self.store.add_favorite(collection)
        window.library_browse_modes.button(2).click()
        listing = window.favorite_results
        item = listing.item(0)
        self.assertFalse(window.search_result_collection_badges[id(item)].property("hasPages"))

        with patch.object(window, "_start_worker") as start:
            window._prefetch_search_result_pages()
            worker = start.call_args.args[0]
            self.assertIs(worker.function, fetch_video_pages)
            window.toggle_search_result_pages(item)
            worker.signals.succeeded.emit(pages)
            self.assertFalse(window.search_result_page_panels[id(item)].isHidden())
            self.assertTrue(window.search_result_collection_badges[id(item)].property("hasPages"))
        self.assertEqual(self.store.get_favorite(collection).page_count, 2)

        window._video_pages_cache.clear()
        with patch.object(QInputDialog, "getText", return_value=("Renamed", True)):
            window._rename_favorite(item.data(Qt.ItemDataRole.UserRole))
        item = listing.item(0)
        self.assertTrue(window.search_result_collection_badges[id(item)].isVisible())
        persisted = LibraryStore(self.store.path).get_favorite(collection)
        self.assertEqual((persisted.title, persisted.page_count), ("Renamed", 2))

    def test_sidebar_drag_persists_across_skins_and_window_reopen(self):
        window = self.window
        window.resize(1150, 720)
        window._set_skin("default")
        self.app.processEvents()

        def drag_sidebar(delta):
            handle = window.sidebar.resize_handle
            point = handle.rect().center()
            original = window.sidebar.width()
            QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseMove(handle, point + QPoint(delta, 0))
            QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
            self.app.processEvents()
            self.assertEqual(window.sidebar.width(), original + delta)

        drag_sidebar(65)
        window._set_skin("excel")
        self.app.processEvents()
        self.assertEqual(window.sidebar.width(), 255)
        drag_sidebar(25)
        self.assertEqual(window.excel_playback_info.width(), window.sidebar.width())
        self.assertEqual(window.excel_headers.column_edges[3],
                         window.excel_row_header.width() + window.sidebar.width())
        window._set_skin("default")
        window.close()
        reopened = MainWindow(self.store)
        self.addCleanup(reopened.close)
        reopened.show()
        self.app.processEvents()
        self.assertEqual(reopened.sidebar.width(), 280)

    def test_add_playlist_dropdown_highlights_hover_without_a_selection_stripe(self):
        window = self.window
        for skin in ("default", "excel"):
            window._set_skin(skin)
            for theme in ("light", "dark"):
                with self.subTest(skin=skin, theme=theme):
                    window._set_theme(theme)
                    dialog = LibraryAddDialog(TitleSuggestions("Song", "", []), False, window,
                                              playlists=self.store.list_playlists())
                    try:
                        dialog.show()
                        QTest.mouseMove(dialog.title_input)
                        combo = dialog.playlist_field
                        self.assertEqual(combo.currentText(), "全部歌曲")
                        self.assertIsNone(combo.currentData())

                        def pixel(image, point):
                            scale = image.devicePixelRatio()
                            return image.pixelColor(round(point.x() * scale), round(point.y() * scale))

                        self.app.processEvents()
                        center = combo.rect().center()
                        combo_resting = pixel(combo.grab().toImage(), center)
                        QTest.mouseMove(combo, center)
                        combo_global = QPointF(combo.mapToGlobal(center))
                        self.app.sendEvent(combo, QEnterEvent(QPointF(center), QPointF(center), combo_global))
                        self.assertNotEqual(pixel(combo.grab().toImage(), center), combo_resting)
                        combo.showPopup()
                        self.app.processEvents()
                        view = combo.view()
                        viewport = view.viewport()
                        self.assertTrue(view.isVisible())
                        first_option = combo.model().index(0, 0)
                        self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
                        view.setCurrentIndex(first_option)
                        self.app.processEvents()
                        selected = view.visualRect(first_option)
                        target = view.visualRect(combo.model().index(1, 0)).center()

                        before = viewport.grab().toImage()
                        for x in range(0, 7):
                            self.assertEqual(pixel(before, QPoint(x, selected.center().y())),
                                             pixel(before, selected.center()))
                        global_point = QPointF(viewport.mapToGlobal(target))
                        self.app.sendEvent(viewport, QEnterEvent(QPointF(target), QPointF(target), global_point))
                        QTest.mouseMove(viewport, target)
                        self.app.sendEvent(viewport, QHoverEvent(
                            QEvent.Type.HoverMove, QPointF(target), global_point, QPointF(-1, -1),
                        ))
                        self.app.processEvents()
                        self.assertNotEqual(pixel(viewport.grab().toImage(), target), pixel(before, target))
                        QTest.mouseMove(dialog.title_input)
                        self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
                        self.app.sendEvent(combo, QEvent(QEvent.Type.Leave))
                        self.app.processEvents()
                        self.assertTrue(view.isVisible())
                        self.assertEqual(pixel(viewport.grab().toImage(), target), pixel(before, target))
                        self.assertEqual(pixel(combo.grab().toImage(), center), combo_resting)
                        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=target)
                        self.assertEqual(combo.currentData(), self.playlist_id)
                    finally:
                        dialog.playlist_field.hidePopup()
                        dialog.close()
                        dialog.deleteLater()

    def test_excel_result_hover_covers_every_cell_and_clears_on_leave(self):
        window = self.window
        window._set_skin("excel")
        self.assertTrue(window.subscriptions_nav_button.icon().isNull())
        self.assertTrue(all(button.icon().isNull() for button in window.library_browse_modes.buttons()))
        window.search_nav_button.click()
        window._append_search_results([self.tracks[0]], 0)
        self.app.processEvents()
        item = window.results.item(0)
        row = window.results.itemWidget(item).layout().itemAt(0).widget()
        points = (QPoint(2, 2), QPoint(row.width() // 2, 2), QPoint(row.button.geometry().right() - 10, 2))

        def colors():
            self.app.processEvents()
            image = row.grab().toImage()
            scale = image.devicePixelRatio()
            return [image.pixelColor(round(point.x() * scale), round(point.y() * scale)) for point in points]

        for theme in ("light", "dark"):
            window._set_theme(theme)
            QTest.mouseMove(window.search_nav_button)
            self.app.sendEvent(row, QEvent(QEvent.Type.Leave))
            self.assertEqual(colors(), [QColor(window._theme_colors()["panel"])] * 3)
            point = points[0]
            QTest.mouseMove(row, point)
            self.app.sendEvent(row, QEnterEvent(QPointF(point), QPointF(point), QPointF(row.mapToGlobal(point))))
            self.assertEqual(colors(), [window._theme_colors()["hover_color"]] * 3)
            QTest.mouseMove(window.search_nav_button)
            self.app.sendEvent(row, QEvent(QEvent.Type.Leave))
            self.assertEqual(colors(), [QColor(window._theme_colors()["panel"])] * 3)

    def test_dialog_dropdown_and_text_field_use_even_pixel_outlines(self):
        window = self.window
        window._set_skin("default")
        for theme in ("light", "dark"):
            window._set_theme(theme)
            dialog = LibraryAddDialog(TitleSuggestions("Song", "", []), False, window,
                                      playlists=self.store.list_playlists())
            try:
                dialog.show()
                dialog.activateWindow()
                for control in (dialog.playlist_field, dialog.title_input):
                    other = dialog.title_input if control is dialog.playlist_field else dialog.playlist_field
                    for focused in (True, False):
                        (control if focused else other).setFocus()
                        self.app.processEvents()
                        self.assertEqual(control.hasFocus(), focused)
                        image = control.grab().toImage()
                        stroke = max(1, round(image.devicePixelRatio()))
                        colors = window._theme_colors()
                        expected = [colors["accent" if focused else "border"]] * stroke + [colors["panel"]]
                        x, y = image.width() // 2, image.height() // 2
                        edges = ((x, 0, 0, 1), (x, image.height() - 1, 0, -1),
                                 (0, y, 1, 0), (image.width() - 1, y, -1, 0))
                        for left, top, dx, dy in edges:
                            self.assertEqual([image.pixelColor(left + dx * i, top + dy * i).name()
                                              for i in range(stroke + 1)], expected)
            finally:
                dialog.close()
                dialog.deleteLater()

    def test_excel_sidebar_playlist_hover_clears_even_without_qt_leave(self):
        window = self.window
        window._set_skin("excel")
        listing = window.library_playlist_list
        viewport = listing.viewport()
        self.app.processEvents()
        selected = listing.visualItemRect(listing.item(0)).center() + QPoint(-30, 0)
        hovered = listing.visualItemRect(listing.item(1)).center() + QPoint(-30, 0)

        def colors():
            self.app.processEvents()
            image = viewport.grab().toImage()
            scale = image.devicePixelRatio()
            return [image.pixelColor(round(point.x() * scale), round(point.y() * scale)).name()
                    for point in (selected, hovered)]

        theme = window._theme_colors()
        self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
        self.assertEqual(colors(), [theme["badge"], theme["panel"]])
        position = viewport.mapToGlobal(hovered)
        outside = window.library_browse_modes.button(0)
        outside_point = outside.mapToGlobal(outside.rect().center())
        with patch.object(QCursor, "pos", return_value=position):
            self.app.sendEvent(viewport, QHoverEvent(
                QEvent.Type.HoverMove, QPointF(hovered), QPointF(position), QPointF(-1, -1),
            ))
            self.assertEqual(colors(), [theme["badge"], theme["hover"]])
        # The pointer check must clear the hover even if the widget retains Qt's native hover flags.
        with patch.object(QCursor, "pos", return_value=outside_point), \
                patch.object(QApplication, "widgetAt", return_value=outside):
            QTest.qWait(65)
        self.assertEqual(colors(), [theme["badge"], theme["panel"]])

    def test_excel_subscription_grid_aligns_with_columns_and_fills_empty_rows(self):
        window = self.window
        self.store.set_creator_subscription(CreatorSubscription(42, "Author"), True)
        window._set_skin("excel")
        window.subscriptions_nav_button.click()
        self.app.processEvents()
        grid = window.subscriptions_grid
        listing = window.subscription_list
        edges = grid.column_edges
        title = window.subscriptions_title
        self.assertEqual(title.geometry(), grid.cellRect(0, 0).united(grid.cellRect(0, 1)))
        self.assertEqual(listing.viewport().width(), edges[-1])
        self.assertEqual(listing.y(), title.height())
        border = QColor(window._theme_colors()["border"])

        for populated in (True, False):
            if not populated:
                self.store.set_creator_subscription(CreatorSubscription(42, "Author"), False)
                window._refresh_subscriptions()
                self.app.processEvents()
            image = listing.viewport().grab().toImage()
            scale = image.devicePixelRatio()
            x = round(edges[1] * scale) - 1
            y = round((title.height() * 3 + 4) * scale)
            self.assertEqual(image.pixelColor(x, y), border)
            self.assertNotEqual(image.pixelColor(x - 1, y), border)
            level = round(title.height() * 3 * scale) - 1
            self.assertEqual(image.pixelColor(x - 10, level), border)

    def test_library_favorite_and_subscription_rows_draw_matching_separators(self):
        window = self.window
        window.store.add_favorite(self.tracks[0])
        window.store.set_creator_subscription(CreatorSubscription(42, "Author"), True)
        for skin in ("default", "excel"):
            window._set_skin(skin)
            for theme in ("light", "dark"):
                with self.subTest(skin=skin, theme=theme):
                    window._set_theme(theme)
                    border = QColor(window._theme_colors()["border"])
                    for open_page, listing in (
                        (window.library_browse_modes.button(0).click, window.library_items),
                        (window.library_browse_modes.button(2).click, window.favorite_results),
                        (window.subscriptions_nav_button.click, window.subscription_list),
                    ):
                        open_page()
                        self.app.processEvents()
                        rect = listing.visualItemRect(listing.item(0))
                        image = listing.viewport().grab().toImage()
                        scale = image.devicePixelRatio()
                        x = round(rect.width() * scale * 0.7)
                        edge = round((rect.bottom() + 1) * scale)
                        self.assertEqual(image.pixelColor(x, edge - 1), border, listing.objectName())
                        self.assertNotEqual(image.pixelColor(x, edge - 2), border, listing.objectName())

    def test_library_opens_from_sidebar_without_separate_tab(self):
        window = self.window
        window._set_skin("default")
        window.search_nav_button.click()
        self.assertFalse(window.library_nav_button.isVisible())
        sidebar = window.library_playlist_list
        current_item = sidebar.currentItem()
        self.assertFalse(sidebar.property("libraryPageActive"))
        QTest.mouseClick(sidebar.viewport(), Qt.MouseButton.LeftButton,
                         pos=sidebar.visualItemRect(sidebar.currentItem()).center())
        self.assertIs(window.page_stack.currentWidget(), window.library_tab)
        self.assertTrue(sidebar.property("libraryPageActive"))

        for button in (window.search_nav_button, window.settings_nav_button, window.sidebar_history_button):
            button.click()
            self.assertIs(window.navigation_group.checkedButton(), button)
            self.assertFalse(sidebar.property("libraryPageActive"))
            self.assertFalse(window.library_browse_modes.checkedButton().property("libraryPageActive"))
            self.assertIs(sidebar.currentItem(), current_item)
        window.library_browse_modes.button(1).click()
        self.assertIs(window.page_stack.currentWidget(), window.library_tab)
        self.assertTrue(window.library_by_artist)
        self.assertTrue(window.library_browse_modes.checkedButton().property("libraryPageActive"))

        window.library_browse_modes.button(0).click()
        window.current_track = window.library_items.item(0).data(Qt.ItemDataRole.UserRole)
        window.search_nav_button.click()
        QTest.mouseClick(window.playback_title, Qt.MouseButton.LeftButton)
        self.assertIs(window.page_stack.currentWidget(), window.search_tab)

        window._set_skin("excel")
        window.settings_nav_button.click()
        self.assertFalse(window.library_nav_button.isVisible())
        self.assertTrue(sidebar.isVisible())
        self.assertFalse(sidebar.property("libraryPageActive"))
        QTest.mouseClick(sidebar.viewport(), Qt.MouseButton.LeftButton,
                         pos=sidebar.visualItemRect(sidebar.currentItem()).center())
        self.assertIs(window.page_stack.currentWidget(), window.library_tab)
        self.assertTrue(sidebar.property("libraryPageActive"))

    def test_large_artist_list_scrolls_and_plays_without_creating_row_widgets(self):
        self.store.add_tracks([
            Track(f"BVlarge{number}", f"Song {number:04}", "Uploader", "3:00", "", "",
                  artist="Large Catalog", is_standalone=True)
            for number in range(1500)
        ])
        self.window.refresh_library()
        self.toggle_browse_mode()
        with patch.object(self.store, "list_artists", wraps=self.store.list_artists) as artists, \
             patch.object(self.store, "list_collection_bvids", wraps=self.store.list_collection_bvids) as collections, \
             patch.object(self.store, "count_artist_tracks", wraps=self.store.count_artist_tracks) as count:
            self.select_artist("Large Catalog")
            artists.assert_not_called()
            collections.assert_not_called()
            count.assert_not_called()

        listing = self.window.library_items
        self.assertEqual(listing.count(), 1500)
        first = listing.item(0)
        last = listing.item(1499)
        self.assertEqual(first.text(), "Song 0000")
        self.assertEqual(last.text(), "Song 1499")
        self.assertIsNone(listing.itemWidget(first))
        scrollbar = listing.verticalScrollBar()
        scrollbar.setValue(scrollbar.minimum())
        position = listing.visualItemRect(first).center()
        for _ in range(3):
            wheel = QWheelEvent(
                QPointF(position), QPointF(listing.viewport().mapToGlobal(position)),
                QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(listing.viewport(), wheel)
        QTest.qWait(200)
        self.assertEqual(scrollbar.value(), 216)
        listing.scrollToItem(last, QAbstractItemView.ScrollHint.EnsureVisible)
        self.app.processEvents()
        self.assertIsNone(listing.itemWidget(last))
        position = listing.visualItemRect(last).center()
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=position)
        with patch.object(self.store, "list_artist_tracks", wraps=self.store.list_artist_tracks) as tracks:
            QTest.mouseDClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=position)
            tracks.assert_not_called()
        self.assertEqual(self.window.current_track.title, "Song 1499")
        self.assertEqual(len(self.window.playlist), 1500)

    def test_removing_the_last_song_by_an_artist_updates_the_sidebar(self):
        self.toggle_browse_mode()
        self.select_artist("未知歌手")
        self.window.library_items.item(0).setSelected(True)
        self.window.remove_selected()
        sidebar = self.window.library_playlist_list
        self.assertNotIn("未知歌手", [sidebar.item(i).text() for i in range(sidebar.count())])
        self.assertEqual(sidebar.currentItem().text(), "aster")
        self.assertEqual(self.visible_titles(), ["First Band"])
