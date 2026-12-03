import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, Qt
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
        QTest.mouseClick(self.window.library_browse_button, Qt.MouseButton.LeftButton)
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
        title = window.library_playlist_title
        toggle = window.library_browse_button
        sidebar.setCurrentRow(1)
        for skin in ("default", "excel"):
            window._set_skin(skin)
            for theme in ("light", "dark"):
                window._set_theme(theme)
                self.app.processEvents()
                self.assertEqual(title.text(), "歌单")
                self.assertEqual(toggle.text(), "")
                self.assertFalse(toggle.icon().isNull())
                self.assertEqual(toggle.toolTip(), "按歌手浏览")
                self.assertEqual(toggle.geometry().left() - title.geometry().right() - 1, 4)
                if skin == "default":
                    self.assertEqual(window.add_playlist_button.geometry().right(),
                                     window.library_playlist_header.rect().right())
                self.toggle_browse_mode()
                self.assertEqual(title.text(), "歌手")
                self.assertEqual(toggle.toolTip(), "按歌单浏览")
                self.assertEqual(toggle.geometry().left() - title.geometry().right() - 1, 4)
                self.assertFalse(window.add_playlist_button.isVisible())
                self.assertEqual([sidebar.item(i).text() for i in range(sidebar.count())],
                                 ["aster", "Zebra", "陈奕迅", "未知歌手", "周杰伦"])
                if skin == "excel":
                    header = window.library_playlist_header
                    self.assertEqual(header.width(), sidebar.width())
                    self.assertTrue(header.rect().contains(toggle.mapTo(header, QPoint())))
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
        listing.scrollToItem(last, QAbstractItemView.ScrollHint.EnsureVisible)
        self.app.processEvents()
        self.assertIsNone(listing.itemWidget(last))
        position = listing.visualItemRect(last).center()
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.mouseDClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=position)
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
