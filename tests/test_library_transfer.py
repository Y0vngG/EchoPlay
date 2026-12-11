import gzip
import json
import lzma
import os
import ctypes
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLineEdit

from echoplay.models import CreatorSubscription, Track
from echoplay.services.bilibili import _cache_cover, clear_cover_cache
from echoplay.services.library_transfer import ARCHIVE_SUFFIX, export_library, restore_library
from echoplay.services.playlist_import import BiliFavoriteFolder, ImportSong, PlaylistPreview, prepare_playlist_import
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.playlist_create_dialog import PlaylistCreateDialog
from echoplay.ui.window_frame import WindowsTextInputCursor


class LibraryTransferTests(unittest.TestCase):
    def test_transfer_keeps_custom_order_of_new_playlists_and_folders(self):
        for favorites in (False, True):
            first = self.store.create_playlist("先创建", favorites=favorites)
            second = self.store.create_playlist("后创建", favorites=favorites)
            self.assertTrue(self.store.reorder_playlists([second, first], favorites=favorites))
            self.store.create_playlist("随后创建", favorites=favorites)
            self.destination.create_playlist("本机已有", favorites=favorites)
        export_library(self.store, self.path_to_archive)
        restore_library(self.destination, self.path_to_archive)
        for favorites in (False, True):
            self.assertEqual([name for _, name in self.destination.list_playlists(favorites=favorites)],
                             ["本机已有", "后创建", "先创建", "随后创建"])

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = LibraryStore(self.path / "source.sqlite3")
        self.destination = LibraryStore(self.path / "other" / "library.sqlite3")
        self.path_to_archive = self.path / f"transfer{ARCHIVE_SUFFIX}"
        self.track = Track("BVexample", "原名", "作者", "03:10", "https://cover.test/example",
                           "https://www.bilibili.com/video/BVexample/?p=2", page_number=2,
                           part_title="原分 P 名", artist="自定义歌手", uploader_id=42)

    def test_compressed_roundtrip_preserves_relationships_and_every_portable_row(self):
        first = replace(self.track, page_number=1)
        excluded = replace(self.track, page_number=3)
        self.store.add_tracks([first, self.track, excluded])
        self.store.rename_library_page(self.track.bvid, self.track.page_number, "自定义分 P 名")
        self.store.remove_library_page(excluded.bvid, excluded.page_number)
        playlist = self.store.create_playlist("音频歌单")
        self.store.add_track_to_playlist(playlist, self.track)
        second_playlist = self.store.create_playlist("另一个歌单")
        self.store.add_track_to_playlist(second_playlist, self.track)
        self.store.create_playlist("空歌单")
        folder = self.store.create_playlist("收藏夹", favorites=True)
        self.store.add_favorite(replace(self.track, page_count=3, published_at=1234), folder)
        self.store.rename_favorite(self.track, "自定义收藏名")
        self.store.set_creator_subscription(CreatorSubscription(42, "作者", "https://avatar.test/1", 15), True)
        self.store.record_search("搜索词")
        self.store.record_playback(self.track)
        export_library(self.store, self.path_to_archive)
        backup = restore_library(self.destination, self.path_to_archive)
        restored = self.path / f"restored{ARCHIVE_SUFFIX}"
        export_library(self.destination, restored)
        original_document = lzma.decompress(self.path_to_archive.read_bytes(), format=lzma.FORMAT_XZ)
        self.assertEqual(lzma.decompress(restored.read_bytes()), original_document)
        self.assertLess(self.path_to_archive.stat().st_size, len(original_document))
        self.assertEqual(self.destination.list_playlist_tracks(playlist)[0].title, "自定义分 P 名")
        self.assertEqual(self.destination.list_playlist_tracks(second_playlist)[0].title, "自定义分 P 名")
        self.assertEqual(self.destination.list_favorites(folder)[0].title, "自定义收藏名")
        self.assertEqual(self.destination.list_removed_pages(self.track.bvid), {3})
        self.assertTrue(backup.name.endswith(ARCHIVE_SUFFIX))
        original = json.loads(lzma.decompress(backup.read_bytes()))
        self.assertEqual(original["data"]["playlists"]["rows"], [])

    def test_merge_preserves_local_data_and_remaps_playlist_and_folder_ids(self):
        new_page = replace(self.track, page_number=3)
        local_track = replace(self.track, title="本地重命名")
        local_only = replace(self.track, bvid="BVlocal")
        self.store.add_tracks([self.track, new_page])
        self.store.remove_library_page(local_only.bvid, local_only.page_number)
        source_playlist = self.store.create_playlist("同名歌单")
        self.store.add_tracks_to_playlist(source_playlist, [self.track, new_page])
        extra_playlist = self.store.create_playlist("新歌单")
        self.store.add_track_to_playlist(extra_playlist, self.track)
        self.store.create_playlist("新空歌单")
        source_folder = self.store.create_playlist("同名收藏夹", favorites=True)
        self.store.add_favorite(self.track, source_folder)
        self.store.add_favorite(new_page, source_folder)
        self.store.record_playback(new_page)
        self.store.record_search("共同关键词")

        self.destination.add_tracks([local_track, local_only])
        self.destination.remove_library_page(new_page.bvid, new_page.page_number)
        local_playlist = self.destination.create_playlist("本地歌单")
        shared_playlist = self.destination.create_playlist("同名歌单")
        self.destination.add_track_to_playlist(local_playlist, local_only)
        self.destination.add_tracks_to_playlist(shared_playlist, [local_track, local_only])
        self.destination.create_playlist("本地收藏夹", favorites=True)
        shared_folder = self.destination.create_playlist("同名收藏夹", favorites=True)
        self.destination.add_favorite(local_track, shared_folder)
        self.destination.record_playback(local_track)
        self.destination.record_search("共同关键词")

        export_library(self.store, self.path_to_archive)
        backup = restore_library(self.destination, self.path_to_archive)
        combined = self.path / f"combined{ARCHIVE_SUFFIX}"
        export_library(self.destination, combined)
        before_retry = combined.read_bytes()
        restore_library(self.destination, self.path_to_archive)
        export_library(self.destination, combined)
        self.assertEqual(combined.read_bytes(), before_retry)

        playlists = {name: playlist_id for playlist_id, name in self.destination.list_playlists()}
        self.assertEqual(playlists["同名歌单"], shared_playlist)
        self.assertEqual(playlists["本地歌单"], local_playlist)
        self.assertEqual(set(playlists), {"同名歌单", "本地歌单", "新歌单", "新空歌单"})
        self.assertCountEqual(self.destination.list_playlist_tracks(shared_playlist), [local_track, local_only, new_page])
        self.assertEqual(self.destination.list_playlist_tracks(local_playlist), [local_only])
        self.assertEqual(self.destination.list_playlist_tracks(playlists["新歌单"]), [local_track])
        self.assertEqual(self.destination.list_playlist_tracks(playlists["新空歌单"]), [])
        self.assertCountEqual(self.destination.list_favorites(shared_folder), [local_track, new_page])
        self.assertCountEqual(self.destination.list_playback_history(), [local_track, new_page])
        self.assertEqual(self.destination.list_search_history(), ["共同关键词"])
        self.assertEqual(self.destination.list_removed_pages(new_page.bvid), set())
        self.assertEqual(self.destination.list_removed_pages(local_only.bvid), set())
        original = json.loads(lzma.decompress(backup.read_bytes()))
        self.assertEqual([row[1] for row in original["data"]["playlists"]["rows"]], ["本地歌单", "同名歌单"])

    def test_restores_legacy_gzip_file(self):
        self.store.add(self.track)
        export_library(self.store, self.path_to_archive)
        document = lzma.decompress(self.path_to_archive.read_bytes())
        legacy_path = self.path / "legacy.echoplay.gz"
        legacy_path.write_bytes(gzip.compress(document, compresslevel=9, mtime=0))
        restore_library(self.destination, legacy_path)
        self.assertEqual(self.destination.get_track(self.track), self.track)

    def test_broken_archive_rolls_back_the_restore(self):
        self.destination.add(self.track)
        new_track = replace(self.track, bvid="BVnew")
        self.store.add(new_track)
        self.store.create_playlist("导入失败的歌单")
        export_library(self.store, self.path_to_archive)
        document = json.loads(lzma.decompress(self.path_to_archive.read_bytes()))
        document["data"]["playlist_tracks"]["rows"].append([99, "BVmаssing", 1, 0])
        self.path_to_archive.write_bytes(lzma.compress(json.dumps(document).encode()))
        with self.assertRaises(sqlite3.IntegrityError):
            restore_library(self.destination, self.path_to_archive)
        self.assertEqual(self.destination.get_track(self.track), self.track)
        self.assertIsNone(self.destination.get_track(new_track))
        self.assertEqual(self.destination.list_playlists(), [])
        with self.assertRaises(ValueError):
            export_library(self.destination, self.destination.path)


class TransferSettingsTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = path
        self.settings = QSettings(str(path / "settings.ini"), QSettings.Format.IniFormat)
        self.store = LibraryStore(path / "library.sqlite3")
        self.enterContext(patch("echoplay.ui.main_window.QSettings", return_value=self.settings))
        self.enterContext(patch("echoplay.ui.main_window.load_session", return_value={}))
        self.workers = self.enterContext(patch.object(MainWindow, "_start_worker"))
        self.window = MainWindow(self.store)
        self.addCleanup(self.window.close)
        self.addCleanup(clear_cover_cache)
        self.window.show()
        self.window.settings_nav_button.click()
        self.app.processEvents()

    def test_creating_song_list_playlist_saves_input_title_and_artist(self):
        track = Track("BV1xx411c7mD", "B站原标题", "UP", "03:00", "", "", video_title="B站原标题", page_count=1)
        self.store.add(track)

        def confirm_playlist(dialog):
            dialog.source.setCurrentIndex(3)
            dialog.song_list.setPlainText("导入歌名-导入歌手")
            with patch("echoplay.services.playlist_import.search_videos", return_value=[track]):
                preview = prepare_playlist_import("text", dialog.song_list.toPlainText(), (), Event())
            dialog._show_preview(preview)
            dialog.accept()
            return dialog.result()

        with patch.object(PlaylistCreateDialog, "exec", confirm_playlist):
            self.window._create_library_playlist()
        playlist_id, _ = self.store.list_playlists()[0]
        saved, = self.store.list_playlist_tracks(playlist_id)
        self.assertEqual((saved.title, saved.video_title, saved.display_artist), ("导入歌名", "导入歌名", "导入歌手"))
        self.assertEqual(saved.author, "UP")

        def confirm_online_playlist(dialog):
            dialog.source.setCurrentIndex(2)
            link = "https://music.163.com/#/playlist?id=1"
            dialog.link.setText(link)
            result = replace(track, title="在线歌名 在线歌手 B站标题")
            with patch("echoplay.services.playlist_import._netease_songs",
                       return_value=("在线歌单", [ImportSong("在线歌名", "在线歌手")])), \
                 patch("echoplay.services.playlist_import.search_videos", return_value=[result]):
                preview = prepare_playlist_import("online", link, (), Event())
            dialog._show_preview(preview)
            dialog.accept()
            return dialog.result()

        with patch.object(PlaylistCreateDialog, "exec", confirm_online_playlist):
            self.window._create_library_playlist()
        online_id = next(playlist_id for playlist_id, name in self.store.list_playlists() if name == "在线歌单")
        saved, = self.store.list_playlist_tracks(online_id)
        self.assertEqual((saved.title, saved.video_title, saved.display_artist), ("在线歌名", "在线歌名", "在线歌手"))
        self.assertEqual(saved.author, "UP")

    def test_import_into_existing_playlist_or_all_songs(self):
        playlist_id = self.store.create_playlist("现有歌单")
        cases = [
            (1, "现有歌单", playlist_id, Track("BV1xx411c7mD", "加入歌单", "", "", "", "")),
            (0, "全部歌曲", None, Track("BV1xx411c7mX", "加入曲库", "", "", "", "")),
        ]
        for index, name, destination, track in cases:
            def confirm_import(dialog):
                self.assertEqual(dialog.name_input.placeholderText(), "输入歌单名称或选择歌单导入")
                dialog.name_input.setText("现有歌单")
                self.assertFalse(dialog.confirm.isEnabled())
                self.assertFalse(dialog.name_error.isHidden())
                dialog.destination.activated.emit(index)
                self.assertEqual(dialog.name_input.text(), name)
                self.assertEqual(dialog.destination_playlist_id, destination)
                self.assertEqual(dialog.source.findText("空白歌单"), -1)
                self.assertEqual(dialog.source.currentText(), "B站收藏夹")
                self.assertFalse(dialog.confirm.isEnabled())
                dialog.source.setCurrentIndex(dialog.source.findData("text"))
                dialog._show_preview(PlaylistPreview("来源歌单", ((track.title, track),)))
                self.assertEqual(dialog.name_input.text(), name)
                dialog.name_input.selectAll()
                QTest.keyClicks(dialog.name_input, "New playlist")
                self.assertFalse(dialog.destination_selected)
                self.assertGreaterEqual(dialog.source.findText("空白歌单"), 0)
                self.assertEqual(dialog.source.currentData(), "text")
                self.assertEqual(dialog.tracks, [track])
                dialog.destination.activated.emit(index)
                self.assertEqual(dialog.source.currentData(), "text")
                dialog.accept()
                return dialog.result()

            with patch.object(PlaylistCreateDialog, "exec", confirm_import):
                self.window._create_library_playlist()
            self.assertTrue(self.store.contains(track))

        self.assertEqual(self.store.list_playlists(), [(playlist_id, "现有歌单")])
        self.assertEqual(self.store.list_playlist_tracks(playlist_id), [cases[0][3]])

    def test_import_destination_menu_aligns_with_name_field(self):
        class PopupPositionOnShow(QObject):
            def __init__(self):
                super().__init__()
                self.positions = []

            def eventFilter(self, window, event):
                if event.type() == QEvent.Type.Show:
                    self.positions.append(window.position())
                return False

        for skin in ("default", "excel"):
            with self.subTest(skin=skin):
                self.window._set_skin(skin)
                dialog = PlaylistCreateDialog(self.window, {}, self.workers, playlists=[(42, "长歌单名称" * 50)])
                try:
                    dialog.show()
                    field = dialog.name_input
                    popup = dialog.destination.view().window()
                    popup.winId()
                    on_show = PopupPositionOnShow()
                    popup.windowHandle().installEventFilter(on_show)
                    for width in (500, 650):
                        dialog.resize(width, dialog.height())
                        self.app.processEvents()
                        expected_position = field.mapToGlobal(QPoint(0, field.height()))
                        on_show.positions.clear()
                        QTest.mouseClick(dialog.destination, Qt.MouseButton.LeftButton)
                        self.app.processEvents()
                        self.assertTrue(popup.isVisible())
                        self.assertEqual(popup.width(), field.width())
                        self.assertEqual(on_show.positions, [expected_position])
                        self.assertEqual(popup.pos(), expected_position)
                        dialog.destination.hidePopup()
                finally:
                    dialog.close()
                    dialog.deleteLater()

    def test_imported_audio_plays_original_files_from_playlist_and_queue(self):
        paths = [self.path / filename for filename in ("本地歌手 - A #1.wav", "本地歌手 - B.wav")]
        for path in paths:
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(b"\x80" * 8000 * 5)

        def confirm_import(dialog):
            dialog.source.setCurrentIndex(dialog.source.findData("files"))
            dialog._show_preview(prepare_playlist_import("files", "", tuple(map(str, paths)), Event()))
            dialog.accept()
            return dialog.result()

        window = self.window
        with patch.object(PlaylistCreateDialog, "exec", confirm_import):
            window._create_library_playlist()
        (playlist_id, _), = self.store.list_playlists()
        tracks = LibraryStore(self.store.path).list_playlist_tracks(playlist_id)
        self.assertTrue(all(track.is_local for track in tracks))
        first = window.library_items.item(0)
        self.workers.reset_mock()
        with patch("echoplay.ui.main_window.QMessageBox.warning") as warning:
            window.play_library_track(first)
            self.assertEqual(Path(window.media_player.source().toLocalFile()), paths[0])
            self.assertEqual(window.current_track.display_artist, "本地歌手")
            self.assertIn("本地音频", window.playback_status.text())
            window._set_playback_queue_contents()
            window._play_queued_track(window.playback_queue_popup.tracks.item(0))
            self.assertEqual(Path(window.media_player.source().toLocalFile()), paths[1])
            warning.assert_not_called()
            window.stop_playback()
            paths[0].unlink()
            window.play_library_track(first)
            self.assertIn("找不到本地音频文件", warning.call_args.args[2])
        self.workers.assert_not_called()

    def test_favorite_folder_dialog_imports_local_files_and_bili_videos_into_favorites(self):
        window = self.window
        window.library_browse_modes.button(2).click()
        playlist_id = self.store.create_playlist("本地音乐")
        path = self.path / "本地音频.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x80" * 8000)

        def import_local_files(dialog):
            self.assertEqual(dialog.windowTitle(), "新建收藏夹")
            self.assertEqual([dialog.source.itemText(i) for i in range(dialog.source.count())], ["B站收藏夹", "本地文件"])
            self.assertEqual(dialog.destination.itemText(0), "全部收藏")
            self.assertEqual(dialog.destination.findText("本地音乐"), -1)
            dialog.source.setCurrentIndex(dialog.source.findData("files"))
            dialog._show_preview(prepare_playlist_import("files", "", (str(path),), Event()))
            dialog.accept()
            return dialog.result()

        with patch.object(PlaylistCreateDialog, "exec", import_local_files):
            window.add_playlist_button.click()
        (folder_id, name), = self.store.list_playlists(favorites=True)
        self.assertEqual(name, "本地音乐")
        self.assertEqual(window.selected_favorite_folder_id, folder_id)
        local, = self.store.list_favorites(folder_id)
        self.assertTrue(local.is_local)
        self.assertEqual(self.store.list_playlist_tracks(playlist_id), [])

        video = Track("BV1xx411c7mD", "分P视频", "UP", "3:00", "", "", page_count=3)

        def import_bili_into_existing_folder(dialog):
            dialog.destination.activated.emit(dialog.destination.findText(name))
            self.assertEqual(dialog.source.currentData(), "favorites")
            dialog._show_folders((BiliFavoriteFolder(12, "B站收藏夹", 1),))
            dialog.favorite_folders.item(0).setCheckState(Qt.CheckState.Checked)
            dialog._load_preview()
            worker = self.workers.call_args.args[0]
            with patch("echoplay.services.playlist_import._favorite_page", return_value=(((video.title, video),), False)), \
                 patch("echoplay.services.playlist_import.fetch_video_pages") as expand:
                worker.run()
                self.app.processEvents()
            expand.assert_not_called()
            self.assertEqual(dialog.destination_tracks, [video])
            dialog.accept()
            return dialog.result()

        with patch.object(PlaylistCreateDialog, "exec", import_bili_into_existing_folder):
            window.add_playlist_button.click()
        self.assertCountEqual(self.store.list_favorites(folder_id), [local, video])
        self.assertEqual(self.store.list_playlists(favorites=True), [(folder_id, name)])
        self.assertEqual(self.store.list_tracks(), [])

    def test_text_input_cursors_follow_visible_and_editable_fields(self):
        window = self.window
        beam = Qt.CursorShape.IBeamCursor
        arrow = Qt.CursorShape.ArrowCursor
        for skin in ("default", "excel"):
            window._set_skin(skin)
            for page, field in (
                (window.search_tab, window.search_input),
                (window.history_tab, window.history_search_input),
                (window.creator_tab, window.creator_search_input),
                (window.library_tab, window.library_filter),
            ):
                window.page_stack.setCurrentWidget(window.settings_tab)
                field.setCursor(arrow)
                window.page_stack.setCurrentWidget(page)
                self.app.processEvents()
                self.assertEqual(field.cursor().shape(), beam)

            window.library_browse_modes.button(1).click()
            self.assertTrue(window.artist_search_input.isVisible())
            self.assertEqual(window.artist_search_input.cursor().shape(), beam)

            name_dialog = QInputDialog(window)
            name_dialog.setLabelText("收藏名称")
            name_dialog.show()
            self.assertEqual(name_dialog.findChild(QLineEdit).cursor().shape(), beam)
            name_dialog.close()

            playlist = PlaylistCreateDialog(window, {}, self.workers)
            playlist.show()
            self.assertEqual(playlist.name_input.cursor().shape(), beam)
            playlist.source.setCurrentIndex(2)
            self.assertEqual(playlist.link.cursor().shape(), beam)
            playlist.source.setCurrentIndex(3)
            playlist.activateWindow()
            self.app.processEvents()
            editor = playlist.song_list
            self.assertEqual(editor.viewport().cursor().shape(), beam)
            editor.setReadOnly(True)
            self.assertEqual(editor.viewport().cursor().shape(), arrow)
            editor.setReadOnly(False)
            self.assertEqual(editor.viewport().cursor().shape(), beam)
            for _ in range(2):
                QTest.mouseClick(playlist.name_input, Qt.MouseButton.LeftButton)
                self.assertTrue(playlist.name_input.hasFocus())
                editor.viewport().setCursor(arrow)
                QTest.mouseMove(editor.viewport(), editor.viewport().rect().center())
                self.assertEqual(editor.viewport().cursor().shape(), beam)
                QTest.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton)
                self.assertTrue(editor.hasFocus())
                self.assertEqual(editor.viewport().cursor().shape(), beam)
                playlist.name_input.setCursor(arrow)
                QTest.mouseMove(playlist.name_input, playlist.name_input.rect().center())
                self.assertEqual(playlist.name_input.cursor().shape(), beam)
            playlist.name_input.setEnabled(False)
            self.assertEqual(playlist.name_input.cursor().shape(), arrow)
            self.assertNotEqual(playlist.preview.cursor().shape(), beam)
            playlist.close()

    @unittest.skipUnless(os.name == "nt", "Windows native cursor messages")
    def test_native_cursor_restores_pointer_when_leaving_editable_text(self):
        dialog = PlaylistCreateDialog(self.window, {}, self.workers)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.source.setCurrentIndex(3)
        self.app.processEvents()
        message = wintypes.MSG()
        message.hWnd = int(dialog.winId())
        message.message = 0x0020
        message.lParam = 1
        native = WindowsTextInputCursor()
        editor = dialog.song_list
        with patch("echoplay.ui.window_frame.QCursor") as cursor, patch.object(native, "_set_cursor") as set_cursor:
            surface = editor.viewport()
            cursor.pos.return_value = surface.mapToGlobal(surface.rect().center())
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (True, 1))
            set_cursor.assert_called_once_with(native._ibeam)

            set_cursor.reset_mock()
            cursor.pos.return_value = dialog.confirm.mapToGlobal(dialog.confirm.rect().center())
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (True, 1))
            set_cursor.assert_called_once_with(native._pointer_cursors[Qt.CursorShape.ArrowCursor])

            cursor.pos.return_value = surface.mapToGlobal(surface.rect().center())
            native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))
            cursor.pos.return_value = dialog.destination.mapToGlobal(dialog.destination.rect().center())
            set_cursor.reset_mock()
            message.message = native._MOUSE_MOVE
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (False, 0))
            set_cursor.assert_called_once_with(native._pointer_cursors[Qt.CursorShape.PointingHandCursor])

            message.message = native._SET_CURSOR
            cursor.pos.return_value = surface.mapToGlobal(surface.rect().center())
            native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))
            message.message = native._LEFT_BUTTON_UP
            cursor.pos.return_value = dialog.confirm.mapToGlobal(dialog.confirm.rect().center())
            set_cursor.reset_mock()
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (False, 0))
            set_cursor.assert_called_once_with(native._pointer_cursors[Qt.CursorShape.ArrowCursor])

            set_cursor.reset_mock()
            message.message = native._SET_CURSOR
            editor.setReadOnly(True)
            cursor.pos.return_value = surface.mapToGlobal(surface.rect().center())
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (False, 0))
            cursor.pos.return_value = dialog.confirm.mapToGlobal(dialog.confirm.rect().center())
            self.assertEqual(native.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)), (False, 0))
            set_cursor.assert_not_called()

    def test_export_button_writes_portable_file_and_is_available_in_both_skins(self):
        window = self.window
        path = self.path / "my library"
        for skin in ("excel", "default"):
            window._set_skin(skin)
            self.app.processEvents()
            view = window.settings_views.currentWidget()
            for widget in (window.settings_export_button, window.settings_cache_clear, window.settings_cache_limit):
                self.assertTrue(view.isAncestorOf(widget))
            self.assertEqual(window.settings_cache_clear.size(), window.settings_export_button.size())
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            window.settings_export_button.click()
        worker = self.workers.call_args.args[0]
        self.assertIs(worker.function, export_library)
        self.assertFalse(window.settings_export_button.isEnabled())
        worker.run()
        self.app.processEvents()
        self.assertTrue(path.with_name(f"my library{ARCHIVE_SUFFIX}").is_file())
        self.assertTrue(window.settings_export_button.isEnabled())

    def test_manual_and_automatic_cleanup_keep_settings_library_and_resume_position(self):
        window = self.window
        track = Track("BVactive", "正在播放", "", "03:00", "", "")
        self.store.add(track)
        self.store.record_playback(track)
        window.current_track = track
        window.active_play_id = track.playback_id
        window._pending_seek_position = 62_000
        self.settings.setValue("resume/position", 62_000)
        window._set_skin("excel")
        window._set_theme("dark")
        before = {key: self.settings.value(key) for key in self.settings.allKeys()}
        _cache_cover("manual", b"x" * 2048)
        window._update_cache_status()
        self.assertIn("<0.01 MB", window.settings_cache_size.text())
        window.settings_cache_clear.click()
        self.assertIn("0.00 MB", window.settings_cache_size.text())
        self.assertEqual({key: self.settings.value(key) for key in before}, before)

        window.settings_cache_limit.setValue(1)
        self.assertEqual(window.settings_cache_limit.accessibleDescription(), "8 MB")
        self.assertEqual(window.settings_cache_limit_control.labels, ("关闭", "8 MB", "16 MB", "32 MB", "48 MB"))
        _cache_cover("below-limit", b"x" * 7_990_000)
        window._cache_monitor.timeout.emit()
        self.assertIn("7.99 MB", window.settings_cache_size.text())
        clear_cover_cache()
        _cache_cover("automatic", b"x" * 8_000_000)
        window._cache_monitor.timeout.emit()
        self.assertIn("0.00 MB", window.settings_cache_size.text())
        self.assertEqual(self.settings.value("cache/auto_clear_mib", type=int), 8)
        self.assertEqual(window.active_play_id, track.playback_id)
        self.assertEqual(window._pending_seek_position, 62_000)
        self.assertEqual(self.store.get_track(track), track)
        self.assertEqual(self.store.list_playback_history(), [track])

