from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from echoplay.models import Track
from echoplay.services.bilibili import BilibiliError
from echoplay.services.playlist_import import (
    BiliFavoriteFolder, BiliFavoritePreview, BiliFavoritePreviewCache, PlaylistPreview, fetch_bili_favorite_folders,
    prepare_bili_favorite_import, prepare_playlist_import,
)
from echoplay.storage import LibraryStore
from echoplay.ui.playlist_create_dialog import PlaylistCreateDialog
from echoplay.services.playlist_import_job import ImportOutcome, ImportProgress
from echoplay.ui.widgets import paint_selection_checkbox


TRACK = Track("BV1xx411c7mD", "Artist - Example", "UP", "3:10", "",
              "https://www.bilibili.com/video/BV1xx411c7mD")


class PlaylistImportTests(unittest.TestCase):
    def test_online_import_dialog_reports_progress_and_can_continue(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            dialog = PlaylistCreateDialog(None, {}, lambda worker: worker.run(), Path(tmp) / "progress.sqlite3")
            dialog.show()
            try:
                dialog.source.setCurrentIndex(2)
                dialog.link.setText("https://music.163.com/#/playlist?id=1")
                jobs = []

                def run(path, source, cookies, cancelled, progress):
                    jobs.append(source.key)
                    progress(ImportProgress(1, 2, "正在匹配…"))
                    if len(jobs) == 1:
                        return ImportOutcome(None, ImportProgress(1, 2, "已暂停"))
                    return ImportOutcome(PlaylistPreview("歌单", (("歌名", TRACK),)),
                                         ImportProgress(2, 2, "匹配完成"))

                with patch("echoplay.ui.playlist_create_dialog.run_import_job", run):
                    dialog.preview.click()
                    app.processEvents()
                    self.assertEqual((dialog.progress.value(), dialog.progress.maximum()), (1, 2))
                    self.assertEqual(dialog.preview.text(), "继续预览")
                    self.assertFalse(dialog.confirm.isEnabled())
                    dialog.preview.click()
                    app.processEvents()
                self.assertEqual(jobs, [jobs[0]] * 2)
                self.assertEqual(dialog.completed_job_id, jobs[0])
                self.assertEqual(dialog.progress.value(), 2)
                self.assertTrue(dialog.confirm.isEnabled())
            finally:
                dialog.close()

    def test_favorites_load_current_account_folders(self):
        session = {"SESSDATA": "session"}
        responses = [
            {"code": 0, "data": {"isLogin": True, "mid": 42}},
            {"code": 0, "data": {"list": [
                {"id": 22, "title": "默认收藏夹", "media_count": 2},
                {"id": 33, "title": "私人收藏夹", "media_count": 0},
            ]}},
        ]
        with patch("echoplay.services.playlist_import._read_json", side_effect=responses) as request:
            self.assertEqual(fetch_bili_favorite_folders(session, Event()), (
                BiliFavoriteFolder(22, "默认收藏夹", 2), BiliFavoriteFolder(33, "私人收藏夹", 0),
            ))
            self.assertEqual(request.call_args.args[1], {"up_mid": 42})
            self.assertTrue(all(call.args[3] == session for call in request.call_args_list))
            request.reset_mock()
            with self.assertRaisesRegex(BilibiliError, "登录"):
                fetch_bili_favorite_folders({}, Event())
            request.assert_not_called()

    def test_favorite_folder_pagination_and_video_parts(self):
        folder = {"title": "收藏"}
        responses = [
            {"code": 0, "data": {"info": folder, "medias": [{"bvid": TRACK.bvid, "page": 2}], "has_more": True}},
            {"code": 0, "data": {"info": folder, "medias": [{"title": "已失效"}]}},
        ]
        part = replace(TRACK, page_number=2)
        with patch("echoplay.services.playlist_import._read_json", side_effect=responses) as request, \
             patch("echoplay.services.playlist_import.fetch_video_pages", return_value=[TRACK, part]) as detail:
            preview, = prepare_bili_favorite_import(
                (BiliFavoriteFolder(22, "收藏"),), {"SESSDATA": "session"}, Event(),
            )
        self.assertEqual(preview.folder.title, "收藏")
        self.assertEqual([track for _, track in preview.matches], [TRACK, part, None])
        self.assertEqual(request.call_args.args[1]["pn"], 2)
        self.assertEqual(request.call_args.args[3], {"SESSDATA": "session"})
        detail.assert_called_once()

    def test_large_favorite_folder_uses_paginated_metadata_for_single_part_videos(self):
        folder = BiliFavoriteFolder(22, "大型收藏夹", 1000)

        def page(_, params, *_args):
            offset = (params["pn"] - 1) * 20
            medias = [{"bvid": f"BV{index:010d}", "title": f"曲目 {index}", "page": 1,
                       "duration": 192, "cover": "//i.example/cover.jpg",
                       "upper": {"mid": 42, "name": "作者"}, "pubtime": 1700000000}
                      for index in range(offset, offset + 20)]
            return {"code": 0, "data": {"medias": medias, "has_more": offset + 20 < folder.count}}

        cache = BiliFavoritePreviewCache()
        with patch("echoplay.services.playlist_import._read_json", side_effect=page) as request, \
             patch("echoplay.services.playlist_import.fetch_video_pages") as detail:
            preview, = prepare_bili_favorite_import((folder,), {}, Event(), cache)
            repeated, = prepare_bili_favorite_import((folder,), {}, Event(), cache)
        self.assertEqual(request.call_count, 50)
        detail.assert_not_called()
        self.assertEqual(repeated, preview)
        self.assertEqual(len(preview.matches), 1000)
        first = preview.matches[0][1]
        self.assertEqual((first.duration, first.author, first.uploader_id, first.published_at, first.cover_url),
                         ("3:12", "作者", 42, 1700000000, "https://i.example/cover.jpg"))

    def test_favorite_preview_resumes_after_rate_limit_and_retries_transient_errors(self):
        folder = BiliFavoriteFolder(22, "收藏夹")
        multi = {"bvid": TRACK.bvid, "title": "分 P", "page": 2}
        single = {"bvid": "BV1xx411c7mX", "title": "单 P", "page": 1}
        first = {"code": 0, "data": {"medias": [multi, single], "has_more": True}}
        second = {"code": 0, "data": {"medias": []}}
        cache = BiliFavoritePreviewCache()
        rate_limit = BilibiliError("暂时限流", code=-509)
        timeout = HTTPError("https://api.bilibili.com", 503, "", {}, None)
        part = replace(TRACK, page_number=2)

        with patch("echoplay.services.playlist_import._read_json", side_effect=[first, timeout, second]) as request, \
             patch("echoplay.services.playlist_import.fetch_video_pages",
                   side_effect=[rate_limit, [TRACK, part]]) as detail, \
             patch.object(Event, "wait", return_value=False):
            partial, = prepare_bili_favorite_import((folder,), {}, Event(), cache)
            self.assertTrue(partial.error)
            self.assertEqual([track.bvid for _, track in partial.matches if track is not None], [single["bvid"]])
            full, = prepare_bili_favorite_import((folder,), {}, Event(), cache)
            self.assertFalse(full.error)
            self.assertEqual([track.page_number for _, track in full.matches], [1, 2, 1])
        self.assertEqual(detail.call_count, 2)
        self.assertEqual([call.args[1]["pn"] for call in request.call_args_list], [1, 2, 2])

    def test_online_providers_match_song_metadata_without_sending_bilibili_cookies(self):
        netease = [
            {"code": 200, "playlist": {"name": "网易云", "trackIds": [{"id": 4}]}},
            {"code": 200, "songs": [{"id": 4, "name": "Example", "ar": [{"name": "Artist"}], "dt": 190000}]},
        ]
        qq = [{"code": 0, "cdlist": [{"dissname": "QQ", "total_song_num": 1,
                                     "songlist": [{"songname": "Example", "songmid": "4",
                                                   "singer": [{"name": "Artist"}], "interval": 190}]}]}]
        for url, responses, name in (
            ("https://music.163.com/#/playlist?id=1", netease, "网易云"),
            ("https://y.qq.com/n/ryqq/playlist/1", qq, "QQ"),
        ):
            with self.subTest(name=name), \
                 patch("echoplay.services.playlist_import._read_json", side_effect=responses) as request, \
                 patch("echoplay.services.playlist_import.search_videos",
                       return_value=[TRACK, replace(TRACK, title="Example")]) as search:
                preview = prepare_playlist_import("online", url, (), Event())
                self.assertEqual(preview.name, name)
                label, track = preview.matches[0]
                self.assertEqual(label, "Example · Artist")
                self.assertEqual((track.title, track.artist), ("Example", "Artist"))
                self.assertTrue(track.is_video_title_renamed)
                self.assertTrue(all(len(call.args) == 3 for call in request.call_args_list))
                search.assert_called_once_with("Example·Artist", page=1)

    def test_online_playlist_falls_back_only_without_parentheses(self):
        title = "Example (Live（Acoustic）) Version"
        artist = "Artist（Guest）"
        responses = [
            {"code": 200, "playlist": {"name": "网易云", "trackIds": [{"id": 4}]}},
            {"code": 200, "songs": [{"id": 4, "name": title, "ar": [{"name": artist}]}]},
        ]
        with patch("echoplay.services.playlist_import._read_json", side_effect=responses), \
             patch("echoplay.services.playlist_import.search_videos", side_effect=[[], [TRACK]]) as search:
            preview = prepare_playlist_import("online", "https://music.163.com/#/playlist?id=1", (), Event())
        self.assertEqual([call.args[0] for call in search.call_args_list],
                         [f"{title}·{artist}", "Example Version·Artist"])
        label, track = preview.matches[0]
        self.assertEqual((label, track.title, track.artist), (f"{title} · {artist}", title, artist))

    def test_online_playlist_retries_after_first_result_is_already_assigned(self):
        songs = [
            {"id": 4, "name": "First", "ar": [{"name": "Artist"}]},
            {"id": 5, "name": "Second (Remix)", "ar": [{"name": "Artist"}]},
        ]
        responses = [
            {"code": 200, "playlist": {"name": "网易云", "trackIds": [{"id": 4}, {"id": 5}]}},
            {"code": 200, "songs": songs},
        ]
        second = replace(TRACK, bvid="BV1xx411c7mX")
        with patch("echoplay.services.playlist_import._read_json", side_effect=responses), \
             patch("echoplay.services.playlist_import.search_videos",
                   side_effect=[[TRACK], [TRACK], [second]]) as search:
            preview = prepare_playlist_import("online", "https://music.163.com/#/playlist?id=1", (), Event())
        self.assertEqual([call.args[0] for call in search.call_args_list],
                         ["First·Artist", "Second (Remix)·Artist", "Second·Artist"])
        self.assertEqual([track.bvid for _, track in preview.matches], [TRACK.bvid, second.bvid])
        self.assertEqual(preview.matches[1][1].title, "Second (Remix)")

    def test_local_files_keep_their_own_paths_without_searching_bilibili(self):
        with TemporaryDirectory() as tmp:
            paths = [Path(tmp) / folder / "Artist - Example #1.wav" for folder in ("one", "two")]
            for path in paths:
                path.parent.mkdir()
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\x80" * 8000 * 3)
            with patch("echoplay.services.playlist_import.search_videos") as search:
                local = prepare_playlist_import("files", "", tuple(map(str, [*paths, paths[0]])), Event())
            search.assert_not_called()
            tracks = [track for _, track in local.matches]
            self.assertEqual([track.page_url for track in tracks], [path.resolve().as_uri() for path in paths])
            self.assertEqual(len({track.playlist_id for track in tracks}), 2)
            for track in tracks:
                self.assertTrue(track.is_local)
                self.assertEqual((track.title, track.display_artist, track.author, track.duration),
                                 ("Example #1", "Artist", "", "0:03"))

    def test_create_playlist_keeps_existing_song_metadata(self):
        with TemporaryDirectory() as tmp:
            store = LibraryStore(Path(tmp) / "library.sqlite3")
            user_track = replace(TRACK, title="本地名称", artist="本地歌手")
            store.add(user_track)
            new_track = replace(TRACK, bvid="BV1xx411c7mX")
            playlist = store.add_tracks([TRACK, new_track], new_playlist_name="导入")
            self.assertCountEqual(store.list_playlist_tracks(playlist), [user_track, new_track])

    def test_song_list_uses_first_result_and_applies_input_names_when_saved(self):
        first = replace(TRACK, bvid="BV1xx411c7mX", title="B 站原标题", page_count=2)
        text = "Example-Artist\n找不到 - 未知歌手"
        responses = [BilibiliError("Temporary failure"), [], [first, TRACK], [], []]
        with patch("echoplay.services.playlist_import.search_videos", side_effect=responses) as search:
            preview = prepare_playlist_import("text", text, (), Event())
        self.assertEqual([call.args[0] for call in search.call_args_list], [
            "Example - Artist", "Example-Artist", "EXAMPLE - ARTIST", "找不到 - 未知歌手", "找不到-未知歌手",
        ])
        self.assertTrue(all(call.kwargs == {"page": 1} for call in search.call_args_list))
        selected = preview.matches[0][1]
        self.assertEqual((selected.bvid, selected.title, selected.artist), (first.bvid, "Example", "Artist"))
        self.assertIsNone(preview.matches[1][1])

        with TemporaryDirectory() as tmp:
            store = LibraryStore(Path(tmp) / "library.sqlite3")
            store.add(replace(first, title="之前的歌名", artist="之前的歌手"))
            playlist = store.add_tracks([selected], new_playlist_name="歌单", rename_imported_tracks=True)
            saved, = store.list_playlist_tracks(playlist)
        self.assertEqual((saved.bvid, saved.title, saved.artist), (first.bvid, "Example", "Artist"))
        self.assertTrue(saved.is_part_title_renamed)

    def test_song_list_prefers_verified_single_part_hi_res_and_uses_distinct_videos(self):
        compilation = replace(TRACK, bvid="BV1xx411c7mX", title="Hi-Res 合集", page_count=1)
        multi_part = replace(TRACK, bvid="BV1xx411c7mY", title="Hi-Res 多分 P", page_count=None)
        preferred = replace(TRACK, bvid="BV1xx411c7mZ", title="【无损Hi-Res】", page_count=None)
        candidates = [TRACK, compilation, multi_part, preferred]
        with patch("echoplay.services.playlist_import.search_videos", return_value=candidates), \
             patch("echoplay.services.playlist_import.fetch_video_from_url",
                   side_effect=[replace(multi_part, page_count=2), replace(preferred, page_count=1)]) as detail:
            preview = prepare_playlist_import("text", "第一首 -歌手甲\n第二首-歌手乙", (), Event())
        first, second = (track for _, track in preview.matches)
        self.assertEqual((first.bvid, first.title, first.artist), (preferred.bvid, "第一首", "歌手甲"))
        self.assertEqual((second.bvid, second.title, second.artist), (TRACK.bvid, "第二首", "歌手乙"))
        self.assertEqual(detail.call_count, 2)

    def test_import_multiple_favorites_respects_memberships_and_reuses_same_name(self):
        with TemporaryDirectory() as tmp:
            store = LibraryStore(Path(tmp) / "library.sqlite3")
            user_track = replace(TRACK, title="本地名称")
            store.add(user_track)
            existing = store.create_playlist("第一份")
            store.add_track_to_playlist(existing, user_track)
            first, second, empty = store.import_favorite_playlists(
                [("第一份", [TRACK]), ("第二份", [TRACK]), ("空收藏夹", [])],
            )
            self.assertEqual(first, existing)
            self.assertEqual(store.list_playlist_tracks(first), [user_track])
            self.assertEqual(store.list_playlist_tracks(second), [user_track])
            self.assertEqual(store.list_playlist_tracks(empty), [])

    def test_dialog_reads_folders_automatically_and_preserves_multiselection(self):
        app = QApplication.instance() or QApplication([])
        dialog = PlaylistCreateDialog(None, {"SESSDATA": "session"}, lambda worker: worker.run())
        self.addCleanup(dialog.close)
        dialog.show()
        first = BiliFavoriteFolder(22, "第一份", 1)
        second = BiliFavoriteFolder(33, "第二份", 0)
        third = BiliFavoriteFolder(44, "未勾选", 2)
        requests = []

        def read_folders(cookies, _):
            requests.append(cookies)
            return first, second, third

        def read_selected(folders, *_):
            self.assertEqual(folders, (first, second))
            return BiliFavoritePreview(first, (("Example", TRACK),)), BiliFavoritePreview(second)

        with patch("echoplay.ui.playlist_create_dialog.fetch_bili_favorite_folders", read_folders):
            dialog.source.setCurrentIndex(1)
            app.processEvents()
        self.assertEqual(requests, [{"SESSDATA": "session"}])
        self.assertFalse(dialog.link.isVisible())
        self.assertEqual(dialog.favorite_folders.count(), 3)
        self.assertEqual(dialog.favorite_folders.item(0).toolTip(), "")
        self.assertFalse(dialog.preview.isEnabled())
        folders = dialog.favorite_folders
        first_row = folders.visualItemRect(folders.item(0))
        end_of_row = QPoint(first_row.right() - 6, first_row.center().y())
        QTest.mouseClick(folders.viewport(), Qt.MouseButton.LeftButton, pos=end_of_row)
        self.assertEqual(folders.item(0).checkState(), Qt.CheckState.Checked)
        self.assertFalse(folders.item(0).isSelected())
        QTest.mouseClick(folders.viewport(), Qt.MouseButton.LeftButton, pos=end_of_row)
        self.assertEqual(folders.item(0).checkState(), Qt.CheckState.Unchecked)
        QTest.keyClick(folders, Qt.Key.Key_Space)
        self.assertEqual(folders.item(0).checkState(), Qt.CheckState.Checked)
        second_row = folders.visualItemRect(folders.item(1))
        QTest.mouseClick(folders.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(second_row.left() + 13, second_row.center().y()))
        self.assertEqual(folders.item(1).checkState(), Qt.CheckState.Checked)
        app.processEvents()
        height_before_preview = dialog.height()
        with patch("echoplay.ui.playlist_create_dialog.prepare_bili_favorite_import", read_selected):
            dialog.preview.click()
            app.processEvents()
        self.assertGreater(dialog.height(), height_before_preview)
        self.assertTrue(dialog.confirm.isEnabled())
        self.assertEqual(dialog.favorite_playlists, [("第一份", [TRACK]), ("第二份", [])])
        self.assertEqual(dialog.results.item(1).toolTip(), "")
        dialog.results.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(dialog.favorite_playlists, [("第二份", [])])
        dialog.resize(dialog.width() + 100, dialog.height())
        width_after_resize = dialog.width()
        row = folders.visualItemRect(folders.item(1))
        QTest.mouseClick(folders.viewport(), Qt.MouseButton.LeftButton, pos=row.center())
        app.processEvents()
        self.assertFalse(dialog.results.isVisible())
        self.assertEqual(dialog.height(), height_before_preview)
        self.assertEqual(dialog.width(), width_after_resize)

    def test_dialog_options_preview_and_selection(self):
        app = QApplication.instance() or QApplication([])
        dialog = PlaylistCreateDialog(None, {}, lambda worker: worker.run())
        self.addCleanup(dialog.close)
        dialog.show()
        self.assertEqual([dialog.source.itemText(i) for i in range(dialog.source.count())],
                         ["空白歌单", "B站收藏夹", "在线歌单", "歌曲列表", "本地音乐文件"])
        dialog.source.setCurrentIndex(3)
        dialog.song_list.setPlainText("Example - Artist")
        def preview_import(*_):
            return PlaylistPreview("导入的歌单", (("Example", TRACK), ("无结果", None)))

        with patch("echoplay.ui.playlist_create_dialog.prepare_playlist_import", preview_import):
            dialog.preview.click()
            app.processEvents()
        self.assertEqual(dialog.name_input.text(), "导入的歌单")
        self.assertEqual(dialog.tracks, [TRACK])
        self.assertTrue(dialog.confirm.isEnabled())
        item = dialog.results.item(0)
        QTest.mouseClick(dialog.results.viewport(), Qt.MouseButton.RightButton,
                         pos=dialog.results.visualItemRect(item).center())
        self.assertFalse(item.isSelected())
        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
        checks = []
        indicator_centers = []

        def capture_check(painter, indicator, palette, checked):
            checks.append((palette.highlight().color().name(), checked))
            indicator_centers.append(indicator.center())
            paint_selection_checkbox(painter, indicator, palette, checked)

        with patch("echoplay.ui.playlist_create_dialog.paint_selection_checkbox", capture_check):
            dialog.results.viewport().grab()
        self.assertEqual(checks, [(dialog.results.palette().highlight().color().name(), True)])
        QTest.mouseClick(dialog.results.viewport(), Qt.MouseButton.LeftButton, pos=indicator_centers[0])
        self.assertFalse(dialog.confirm.isEnabled())

    def test_song_list_placeholder_clears_during_ime_composition(self):
        app = QApplication.instance() or QApplication([])
        dialog = PlaylistCreateDialog(None, {}, lambda worker: None)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.source.setCurrentIndex(3)
        dialog.activateWindow()
        editor = dialog.song_list
        editor.setFocus()
        app.processEvents()
        hint = editor.placeholderText()
        self.assertTrue(hint)

        app.sendEvent(editor, QInputMethodEvent("hao", []))
        self.assertEqual(editor.toPlainText(), "")
        self.assertEqual(editor.placeholderText(), "")
        app.sendEvent(editor, QInputMethodEvent("", []))
        self.assertEqual(editor.placeholderText(), hint)

        app.sendEvent(editor, QInputMethodEvent("hao", []))
        commit = QInputMethodEvent()
        commit.setCommitString("好")
        app.sendEvent(editor, commit)
        self.assertEqual(editor.toPlainText(), "好")
        editor.clear()
        self.assertEqual(editor.placeholderText(), hint)

        app.sendEvent(editor, QInputMethodEvent("hao", []))
        dialog.name_input.setFocus()
        self.assertEqual(editor.placeholderText(), hint)

    def test_partial_favorite_preview_remains_importable_and_retry_preserves_exclusions(self):
        app = QApplication.instance() or QApplication([])
        dialog = PlaylistCreateDialog(None, {"SESSDATA": "session"}, lambda worker: worker.run())
        self.addCleanup(dialog.close)
        dialog.show()
        folder = BiliFavoriteFolder(22, "收藏夹", 3)
        second = replace(TRACK, page_number=2)
        third = replace(TRACK, page_number=3)

        def read_folders(*_):
            return (folder,)

        previews = iter((
            BiliFavoritePreview(folder, (("第一首", TRACK), ("第二首", second)), "暂时失败"),
            BiliFavoritePreview(folder, (("第一首", TRACK), ("第二首", second), ("第三首", third))),
        ))

        def read_preview(*_):
            return (next(previews),)

        with patch("echoplay.ui.playlist_create_dialog.fetch_bili_favorite_folders", read_folders), \
             patch("echoplay.ui.playlist_create_dialog.prepare_bili_favorite_import", read_preview):
            dialog.source.setCurrentIndex(1)
            app.processEvents()
            dialog.favorite_folders.item(0).setCheckState(Qt.CheckState.Checked)
            dialog.preview.click()
            app.processEvents()
            self.assertEqual(dialog.preview.text(), "重试未读内容")
            self.assertEqual(dialog.favorite_playlists, [("收藏夹", [TRACK, second])])
            self.assertTrue(dialog.confirm.isEnabled())
            dialog.results.item(2).setCheckState(Qt.CheckState.Unchecked)
            dialog.preview.click()
            app.processEvents()
        self.assertEqual(dialog.favorite_playlists, [("收藏夹", [second, third])])
