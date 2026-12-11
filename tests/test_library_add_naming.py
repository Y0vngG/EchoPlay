import os
import sqlite3
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QPushButton, QScrollArea

from echoplay.library_naming import TitleSuggestions, library_add_phrases, suggest_library_title
from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.library_add_dialog import LibraryAddDialog
from echoplay.ui.main_window import MainWindow
from echoplay.ui.widgets import AddToLibraryButton


class LibraryAddNamingTests(unittest.TestCase):
    def test_library_rename_reuses_name_and_artist_suggestions_for_selected_part(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            settings = QSettings(str(path / "settings.ini"), QSettings.Format.IniFormat)
            store = LibraryStore(path / "library.db")
            first = Track("BVcollection", "First", "Uploader", "03:00", "", "", part_title="First")
            second = replace(first, page_number=2, title="Saved name", part_title="Saved name", artist="Saved artist")
            store.add_tracks([first, second])
            playlist = store.create_playlist("Favorites")
            store.add_track_to_playlist(playlist, second)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
            ):
                window = MainWindow(store)
                try:
                    window.current_track = second
                    source = replace(second, video_title="《Original song》 | 原唱：Original artist",
                                     part_title="《Original song》")
                    window._remember_video_pages([first, source])

                    def confirm(dialog):
                        self.assertEqual(dialog.windowTitle(), "重命名曲目")
                        self.assertEqual(dialog.title_input.selectedText(), second.title)
                        self.assertEqual(dialog.artist_field.text(), second.artist)
                        self.assertEqual(dialog.join_button.text(), "保存")
                        name_row, artist_row = dialog.findChildren(QScrollArea)
                        for row, value in ((name_row, "Original song"), (artist_row, "Original artist")):
                            next(button for button in row.findChildren(QPushButton)
                                 if button.accessibleName() == value).click()
                        dialog.join_button.click()
                        return dialog.result()

                    with patch.object(LibraryAddDialog, "exec", confirm):
                        window.rename_track(second)
                    updated = store.get_track(second)
                    self.assertEqual((updated.part_title, updated.artist), ("Original song", "Original artist"))
                    self.assertEqual(store.get_track(first), first)
                    self.assertEqual(store.list_playlist_tracks(playlist), [updated])
                    self.assertEqual(window.playback_title.text(), updated.title)
                    self.assertEqual(window.playback_artist.text(), updated.artist)
                    with patch.object(LibraryAddDialog, "exec", return_value=QDialog.DialogCode.Rejected):
                        window.rename_track(updated)
                    self.assertEqual(store.get_track(second), updated)
                finally:
                    window.close()
                    app.processEvents()

    def test_suggestions_hide_standalone_symbols_but_keep_symbols_in_names(self):
        app = QApplication.instance() or QApplication([])
        phrases = library_add_phrases(["A & B", " & ", "!", "，", "♪", "歌", "7"])
        dialog = LibraryAddDialog(TitleSuggestions("Song", "", phrases), False, None)
        try:
            row = dialog.findChildren(QScrollArea)[0].widget()
            buttons = {button.accessibleName(): button for button in row.findChildren(QPushButton)}
            self.assertEqual(set(buttons), {"A & B", "A", "B", "歌", "7"})
            button = buttons["A & B"]
            self.assertEqual(button.text(), "A && B")
            button.click()
            self.assertEqual(dialog.title_input.text(), "A & B")
        finally:
            dialog.close()
            app.processEvents()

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

    def test_history_add_uses_the_displayed_part_and_can_join_the_collection(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            playlist = store.create_playlist("从浏览记录添加")
            first = Track("BVhistory", "Archive - P1 Artist A - Chapter One", "Uploader", "03:00", "", "",
                          part_title="Artist A - Chapter One", video_title="Archive", page_count=2)
            second = replace(first, title="Archive - P2 Artist B - Chapter Two", page_number=2,
                             part_title="Artist B - Chapter Two")
            store.record_playback(replace(second, video_title="", part_title="", page_count=None))

            def fetch_pages(_):
                return [first, second]

            def select_names(dialog, join_collection):
                self.assertEqual(dialog.title_input.text(), second.part_title)
                self.assertIsNotNone(dialog.join_collection_button)
                dialog.show()
                app.processEvents()
                box = dialog.findChild(QDialogButtonBox)
                cancel = next(button for button in box.buttons()
                              if box.buttonRole(button) == QDialogButtonBox.ButtonRole.RejectRole)
                collection, join = dialog.join_collection_button, dialog.join_button
                before_join = join.mapTo(dialog, QPoint()).x() - collection.mapTo(dialog, QPoint(collection.width(), 0)).x()
                before_cancel = cancel.mapTo(dialog, QPoint()).x() - join.mapTo(dialog, QPoint(join.width(), 0)).x()
                self.assertGreater(before_cancel, 0)
                self.assertEqual(before_join, before_cancel)
                title_row = dialog.findChildren(QScrollArea)[0].widget()
                phrases = {button.accessibleName(): button for button in title_row.findChildren(QPushButton)}
                self.assertIn("Archive", phrases)
                self.assertIn("Chapter Two", phrases)
                phrases["Chapter Two"].click()
                QTest.keyClicks(dialog.artist_field, "Shared Artist")
                if join_collection:
                    dialog.playlist_field.setCurrentIndex(dialog.playlist_field.findData(playlist))
                (dialog.join_collection_button if join_collection else dialog.join_button).click()
                return dialog.result()

            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch("echoplay.ui.main_window.fetch_video_pages", side_effect=fetch_pages) as fetch,
            ):
                # Run metadata workers synchronously without making any network requests.
                fetch.__name__ = "fetch_video_pages"
                with patch.object(MainWindow, "_start_worker",
                                  lambda _, worker: worker.run() if worker.function is fetch else None):
                    window = MainWindow(store)
                    try:
                        window.show()
                        window.show_playback_history()
                        item = window.history_results.item(0)
                        badge = window.search_result_collection_badges[id(item)]
                        self.assertTrue(badge.property("hasPages"))
                        add = window.search_result_containers[id(item)].findChild(AddToLibraryButton)
                        for join_collection in (False, True):
                            with patch.object(LibraryAddDialog, "exec",
                                              lambda dialog: select_names(dialog, join_collection)):
                                add.click()
                            if not join_collection:
                                fetch.assert_not_called()
                                self.assertEqual(store.list_collection_tracks(first.bvid), [])
                                self.assertEqual([(t.page_number, t.title, t.is_standalone)
                                                  for t in store.list_tracks()], [(2, "Chapter Two", True)])
                                self.assertEqual(store.count_tracks(playlist), 0)
                                self.assertTrue(add.isEnabled())
                        fetch.assert_called_once()
                        self.assertEqual([(t.part_title, t.artist) for t in store.list_collection_tracks(first.bvid)],
                                         [("Chapter One", "Shared Artist"), ("Chapter Two", "Shared Artist")])
                        self.assertEqual({track.page_number for track in store.list_playlist_tracks(playlist)}, {1, 2})
                        window._append_search_results([first], 0)
                        discover_item = window.results.item(0)
                        self.assertTrue(window.search_result_collection_badges[id(discover_item)].property("hasPages"))
                    finally:
                        window.close()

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
                return button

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
                dialog.show()
                button = choose(dialog, 1, "Artist A")
                app.processEvents()
                image = button.grab().toImage()
                width, height = image.width(), image.height()
                x, y = width // 2, height // 2
                accent = dialog.parentWidget()._theme_colors()["accent"]
                stroke = max(1, round(image.devicePixelRatio()))
                for px, py, dx, dy in (
                    (x, 0, 0, 1), (x, height - 1, 0, -1),
                    (0, y, 1, 0), (width - 1, y, -1, 0),
                ):
                    self.assertEqual(sum(
                        image.pixelColor(px + i * dx, py + i * dy).name() == accent
                        for i in range(stroke + 1)
                    ), stroke)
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
                    other_playlist = store.create_playlist("其他歌单")
                    window.selected_library_playlist_id = other_playlist
                    window.search_input.setText("https://www.bilibili.com/video/BVcollection")
                    with patch.object(LibraryAddDialog, "exec", return_value=0):
                        window.search()
                    self.assertEqual(store.list_tracks(), [])
                    self.assertTrue(window.search_button.isEnabled())
                    self.assertIn("取消", window.search_status.text())

                    def confirm_destination(dialog):
                        self.assertEqual(dialog.playlist_field.currentText(), "全部歌曲")
                        self.assertIsNone(dialog.playlist_field.currentData())
                        dialog.playlist_field.setCurrentIndex(dialog.playlist_field.findData(playlist))
                        return confirm(dialog)

                    with patch.object(LibraryAddDialog, "exec", confirm_destination):
                        window.search()
                    self.assertEqual(store.count_tracks(playlist), 2)
                    self.assertEqual(store.count_tracks(other_playlist), 0)
                    pages = sorted(store.list_tracks(), key=lambda track: track.page_number)
                    self.assertEqual([(p.part_title, p.artist) for p in pages],
                                     [("One", "Artist A"), ("Two Words", "Artist A")])
                    self.assertEqual({p.video_title for p in pages}, {"精选"})
                    self.assertEqual({p.author for p in pages}, {"上传者"})
                    self.assertEqual({p.page_number for p in store.list_tracks("Artist A")}, {1, 2})
                    self.assertEqual(store.list_playlist_tracks(playlist, "Artist A")[0].page_number, 1)
                    self.assertEqual(window.library_items.count(), 0)
                    window.selected_library_playlist_id = None
                    window.refresh_library()
                    self.assertEqual([window.library_items.item(i).data(Qt.ItemDataRole.UserRole).title
                                      for i in range(window.library_items.count())], ["One", "Two Words"])
                    window.selected_library_playlist_id = playlist

                    def confirm_manual_artist(dialog):
                        dialog.artist_field.selectAll()
                        QTest.keyClicks(dialog.artist_field, "Manual collection artist")
                        dialog.join_button.click()
                        return dialog.result()

                    manual_pages = [replace(page, bvid="BVmanual") for page in (first, second)]
                    with patch.object(LibraryAddDialog, "exec", confirm_manual_artist):
                        window._save_library_tracks(*window._prompt_library_names(manual_pages))
                    self.assertEqual({p.artist for p in store.list_collection_tracks("BVmanual")},
                                     {"Manual collection artist"})

                    standalone = replace(second, bvid="BVstandalone", title=second.part_title, is_standalone=True)

                    def confirm_standalone(dialog):
                        self.assertEqual(dialog.title_input.text(), standalone.title)
                        dialog.title_input.selectAll()
                        QTest.keyClicks(dialog.title_input, "Standalone name")
                        QTest.keyClicks(dialog.artist_field, "Manual artist")
                        dialog.playlist_field.setCurrentIndex(dialog.playlist_field.findData(playlist))
                        dialog.join_button.click()
                        return dialog.result()

                    with patch.object(LibraryAddDialog, "exec", confirm_standalone):
                        window.add_to_library(standalone)
                    standalone_saved = store.list_tracks("Manual artist")[0]
                    self.assertTrue(standalone_saved.is_standalone)
                    self.assertEqual(standalone_saved.title, "Standalone name")
                    self.assertEqual(store.count_tracks(playlist), 3)

                    store.delete_playlist(other_playlist)
                    with self.assertRaises(sqlite3.IntegrityError):
                        store.add_tracks([replace(standalone, bvid="BVdeleted")], playlist_id=other_playlist)
                    self.assertEqual(store.list_collection_tracks("BVdeleted"), [])
                finally:
                    window.close()

    def test_returning_to_all_songs_after_adding_collection_clears_old_filter(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
            app.setOrganizationName("EchoPlayTests")
            app.setApplicationName("LibraryCollectionSwitch")
            store = LibraryStore(Path(directory) / "library.db")
            store.create_playlist("收藏")

            def fetch_pages(track):
                return [replace(track, part_title="第一首"),
                        replace(track, page_number=2, part_title="第二首")]

            def start_worker(_window, worker):
                if worker.function is fetch_pages:
                    worker.run()

            with patch("echoplay.ui.main_window.load_session", return_value={}), \
                    patch("echoplay.ui.main_window.fetch_video_pages", new=fetch_pages), \
                    patch.object(MainWindow, "_start_worker", start_worker), \
                    patch.object(MainWindow, "_prompt_library_names", side_effect=lambda pages, **_: (pages, None)):
                window = MainWindow(store)
                try:
                    window.show()
                    sidebar = window.library_playlist_list

                    def click_playlist(index):
                        point = sidebar.visualItemRect(sidebar.item(index)).center()
                        QTest.mouseClick(sidebar.viewport(), Qt.MouseButton.LeftButton, pos=point)
                        app.processEvents()

                    for skin in ("default", "excel"):
                        window._set_skin(skin)
                        app.processEvents()
                        for index in (0, 1):
                            with self.subTest(skin=skin, started_in_playlist=index == 1):
                                click_playlist(index)
                                window.library_filter.setText("无匹配内容")
                                window.refresh_library(contents_changed=False)
                                self.assertEqual(window.library_items.count(), 0)
                                window.search_nav_button.click()
                                track = Track(f"BV{skin}{index}", "合集", "歌手", "03:00", "", "",
                                              video_title="合集")
                                window.add_to_library(track)
                                self.assertEqual(len(store.list_collection_tracks(track.bvid)), 2)
                                click_playlist(0)
                                self.assertIs(window.page_stack.currentWidget(), window.library_tab)
                                self.assertEqual(window.library_title.text(), "全部歌曲")
                                self.assertEqual(window.library_filter.text(), "")
                                self.assertEqual(set(window.library_row_items),
                                                 {track.playlist_id for track in store.list_tracks()})
                finally:
                    window.close()
