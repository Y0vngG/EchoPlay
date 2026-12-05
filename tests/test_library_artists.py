import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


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
        rows = self.window.library_items
        return [rows.item(i).data(Qt.ItemDataRole.UserRole).title for i in range(rows.count())]

    def test_switch_uses_the_playlist_sidebar_and_sorts_artists_and_their_tracks(self):
        window = self.window
        sidebar = window.library_playlist_list
        by_playlist, by_artist = window.library_browse_modes.buttons()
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
