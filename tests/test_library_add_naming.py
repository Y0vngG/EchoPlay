import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea

from echoplay.library_naming import library_add_phrases, suggest_library_title
from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.library_add_dialog import LibraryAddDialog
from echoplay.ui.main_window import MainWindow


class LibraryAddNamingTests(unittest.TestCase):
    def test_android_title_and_phrase_rules(self):
        explicit = suggest_library_title("【Hi-Res】歌曲名：《夜曲》 | 原唱：周杰伦 | 周杰伦-十一月的萧邦")
        self.assertEqual((explicit.title, explicit.artist), ("夜曲", "周杰伦"))
        self.assertEqual(explicit.phrases, ["夜曲", "周杰伦", "十一月的萧邦"])

        unlabelled = suggest_library_title("千万级装备试听：Artist A - Song One | ARTIST A | FLAC")
        self.assertEqual(unlabelled.artist, "")
        self.assertEqual(unlabelled.phrases, ["Artist A", "Song One"])
        self.assertEqual(
            library_add_phrases(unlabelled.phrases),
            ["Artist A", "Song One", "Artist", "A", "Song", "One"],
        )
        self.assertEqual(suggest_library_title("千万级装备试听：歌手 | 《歌名》").title, "歌名")
        self.assertEqual(suggest_library_title("Artist A - Song One").title, "Artist A - Song One")

    def test_url_add_cancel_and_collection_metadata_persistence(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
            app.setOrganizationName("EchoPlayTests")
            app.setApplicationName("LibraryAddNaming")
            store = LibraryStore(Path(directory) / "library.db")
            video = Track("BVcollection", "【FLAC】《精选》", "上传者", "6:00", "", "")
            first = Track(video.bvid, "Search display title for P1", video.author, "3:00", "", "",
                          part_title="Artist A - Song One", video_title=video.title)
            second = Track(video.bvid, "Search display title for P2", video.author, "3:00", "", "",
                           page_number=2, part_title="Artist B - Song Two Words", video_title=video.title)

            def fetch_url(_url):
                return video

            def fetch_pages(_track):
                return [second, first]

            def start_worker(_window, worker):
                if worker.function in (fetch_url, fetch_pages):
                    worker.run()

            def choose(dialog, field, phrase):
                row = dialog.findChildren(QScrollArea)[field].widget()
                button = next(button for button in row.findChildren(QPushButton)
                              if button.accessibleName() == phrase)
                button.click()

            def confirm(dialog):
                self.assertEqual(dialog.title_input.text(), first.part_title)
                self.assertEqual(dialog.artist_field.text(), "")
                for area in dialog.findChildren(QScrollArea):
                    phrases = [button.accessibleName() for button in area.widget().findChildren(QPushButton)]
                    self.assertEqual(phrases, ["A", "精选", "One", "Song", "Artist", "Artist A", "Song One"])
                dialog.title_input.selectAll()
                QTest.keyClicks(dialog.title_input, " ")
                self.assertFalse(dialog.join_button.isEnabled())
                choose(dialog, 0, "One")
                choose(dialog, 1, "Artist A")
                self.assertTrue(dialog.join_button.isEnabled())
                dialog.join_button.click()
                return dialog.result()

            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                    patch("echoplay.ui.main_window.fetch_video_from_url", fetch_url), \
                    patch("echoplay.ui.main_window.fetch_video_pages", fetch_pages), \
                    patch.object(MainWindow, "_start_worker", start_worker):
                window = MainWindow(store)
                try:
                    playlist = store.create_playlist("歌单")
                    window.selected_library_playlist_id = playlist
                    window.search_input.setText("https://www.bilibili.com/video/BVcollection")
                    with patch.object(LibraryAddDialog, "exec", return_value=0):
                        window.search()
                    self.assertEqual(store.list_tracks(), [])
                    self.assertTrue(window.search_button.isEnabled())
                    self.assertIn("取消", window.search_status.text())

                    with patch.object(LibraryAddDialog, "exec", confirm):
                        window.search()
                    self.assertEqual(store.count_tracks(playlist), 1)
                    pages = sorted(store.list_tracks(), key=lambda track: track.page_number)
                    self.assertEqual([(p.part_title, p.artist) for p in pages],
                                     [("One", "Artist A"), ("Two Words", "Artist B")])
                    self.assertEqual({p.video_title for p in pages}, {"精选"})
                    self.assertEqual({p.author for p in pages}, {"上传者"})
                    self.assertEqual(store.list_tracks("Artist B")[0].page_number, 2)
                    self.assertEqual(store.list_playlist_tracks(playlist, "Artist A")[0].page_number, 1)
                    self.assertEqual(window.library_items.item(0).data(Qt.ItemDataRole.UserRole).title, "One")
                    window.selected_library_playlist_id = None
                    window.refresh_library()
                    self.assertEqual([window.library_items.item(i).data(Qt.ItemDataRole.UserRole).title
                                      for i in range(window.library_items.count())], ["One", "Two Words"])
                    window.selected_library_playlist_id = playlist

                    standalone = replace(second, title=second.part_title, is_standalone=True)

                    def confirm_standalone(dialog):
                        self.assertEqual(dialog.title_input.text(), standalone.title)
                        dialog.title_input.selectAll()
                        QTest.keyClicks(dialog.title_input, "Standalone name")
                        QTest.keyClicks(dialog.artist_field, "Manual artist")
                        dialog.join_button.click()
                        return dialog.result()

                    with patch.object(LibraryAddDialog, "exec", confirm_standalone):
                        window.add_to_library(standalone)
                    standalone_saved = store.list_tracks("Manual artist")[0]
                    self.assertTrue(standalone_saved.is_standalone)
                    self.assertEqual(standalone_saved.title, "Standalone name")
                    self.assertEqual(store.count_tracks(playlist), 2)
                finally:
                    window.close()
