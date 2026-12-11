import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QSettings
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication, QMessageBox

from echoplay.models import Track, VideoChapter
from echoplay.services.playback import MAX_JSON_RESPONSE_BYTES, _get_json, fetch_video_chapters, resolve_audio_stream
from echoplay.services.stream_quality import has_active_vip, select_real_stream
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


class StreamSelectionTests(unittest.TestCase):
    def test_chapter_metadata_uses_the_resolved_part_and_skips_invalid_ranges(self):
        track = Track("BV1234567890", "Video", "", "03:00", "", "https://www.bilibili.com/video/BV1234567890/?p=2",
                      page_number=2)
        points = [
            {"type": 2, "from": 30.5, "to": 180, "content": "  第二章  "},
            {"from": 0, "to": 30.5, "content": "第一章"},
            {"from": 0, "to": 30.5, "content": "第一章"},
            {"from": 10, "to": 4, "content": "反向"},
            {"from": 0, "to": float("inf"), "content": "无穷"},
            {"from": 0, "to": 5, "content": "  "},
            {"type": 1, "from": 11, "to": 12, "content": "看点"},
            None,
        ]
        with patch("echoplay.services.playback._get_json", return_value={"view_points": points}) as request:
            chapters = fetch_video_chapters(track, 123, {})
        self.assertEqual(chapters, (VideoChapter(0, 30500, "第一章"), VideoChapter(30500, 180000, "第二章")))
        url = urlsplit(request.call_args.args[1])
        self.assertEqual(url.path, "/x/player/wbi/v2")
        self.assertEqual(parse_qs(url.query), {"bvid": [track.bvid], "cid": ["123"]})
        self.assertEqual(request.call_args.kwargs["referer"], track.page_url)
        with patch("echoplay.services.playback._get_json", return_value={}):
            self.assertEqual(fetch_video_chapters(track, 123, {}), ())

    def test_membership_requires_active_not_expired_status(self):
        self.assertFalse(has_active_vip({}))
        self.assertFalse(has_active_vip({"vipType": 2, "vipStatus": 0}))
        self.assertFalse(has_active_vip({"vipType": 2, "vipStatus": 1, "vipDueDate": 1}))
        self.assertFalse(has_active_vip({"vipType": 2, "vipStatus": 3}))
        self.assertTrue(has_active_vip({"vipType": 2, "vipStatus": 1}))
        self.assertTrue(has_active_vip({"vip": {"type": 1, "status": 1,
                                                "due_date": int(time.time() * 1000) + 10000}}))

    def test_hires_prefers_flac_and_falls_back_to_regular_audio(self):
        audio = {"id": 30251, "baseUrl": "https://hires.test", "bandwidth": 1500000}
        data = {"dash": {"audio": [{"id": 30280, "baseUrl": "https://normal.test"}],
                         "flac": {"audio": audio}}}
        selected = select_real_stream(data, "HiRes", {})
        self.assertEqual(selected.url, "https://hires.test")
        del data["dash"]["flac"]
        self.assertEqual(select_real_stream(data, "HiRes", {}).url, "https://normal.test")

    def test_hires_missing_url_falls_back_to_best_audio(self):
        data = {"dash": {"flac": {"audio": {"id": 30251}}, "audio": [
            {"id": 30216, "baseUrl": "https://low.test", "bandwidth": 64000},
            {"id": 30280, "base_url": "https://high.test", "bandwidth": 192000}]}}
        self.assertEqual(select_real_stream(data, "HiRes", {}).url, "https://high.test")
        data["dash"]["dolby"] = {"audio": [
            {"id": 30250, "baseUrl": "https://dolby.test", "bandwidth": 384000}]}
        self.assertEqual(select_real_stream(data, "HiRes", {}).url, "https://dolby.test")
        data["dash"]["audio"].append({"id": 30251, "baseUrl": "https://hires.test"})
        self.assertEqual(select_real_stream(data, "HiRes", {}).url, "https://hires.test")

    def test_hires_without_playable_stream_still_fails(self):
        for data in ({}, {"is_preview": True}):
            with self.assertRaises(RuntimeError):
                select_real_stream(data, "HiRes", {})

    def test_video_stream_requires_exact_quality_and_complete_mp4(self):
        data = {"quality": 16, "format": "mp4", "durl": [
            {"url": "https://360.test", "size": 1000000, "length": 10000}]}
        self.assertEqual(select_real_stream(data, "360P", {}).format_hint, "mp4")
        data["quality"] = 80
        with self.assertRaises(RuntimeError):
            select_real_stream(data, "360P", {})
        data["quality"] = 16
        data["is_preview"] = True
        with self.assertRaises(RuntimeError):
            select_real_stream(data, "360P", {})
        del data["is_preview"]
        data["durl"] *= 2
        with self.assertRaises(RuntimeError):
            select_real_stream(data, "360P", {})

    def test_1080_selects_best_non_hires_audio_including_dolby(self):
        audio = [
            {"id": 30216, "baseUrl": "https://low.test", "bandwidth": 64000},
            {"id": 30280, "baseUrl": "https://high.test", "bandwidth": 192000},
            {"id": 30251, "baseUrl": "https://hires.test", "bandwidth": 1500000},
        ]
        data = {"dash": {"audio": audio, "flac": {"audio": audio[-1]}}}
        self.assertEqual(select_real_stream(data, "1080P", {}).url, "https://high.test")
        data["dash"]["dolby"] = {"audio": [
            {"id": 30250, "baseUrl": "https://dolby.test", "bandwidth": 384000}]}
        self.assertEqual(select_real_stream(data, "1080P", {}).url, "https://dolby.test")
        data = {"dash": {"audio": [audio[-1]], "flac": {"audio": audio[-1]}}}
        with self.assertRaises(RuntimeError):
            select_real_stream(data, "1080P", {})

    def test_1080_can_use_lower_available_audio_without_hires(self):
        data = {"dash": {"audio": [
            {"id": 30216, "base_url": "https://low.test", "bandwidth": 64000},
            {"id": 30280},
            {"id": 99999, "baseUrl": "https://lossless.test", "codecs": "flac"},
        ]}}
        self.assertEqual(select_real_stream(data, "1080P", {}).url, "https://low.test")

    def test_resolver_passes_real_quality_parameters(self):
        for quality, qn in (("360P", 16), ("1080P", 80)):
            page_url = "https://www.bilibili.com/video/BV1234567890/?p=2" if quality == "360P" else ""
            track = Track("BV1234567890", "Track", "Artist", "03:00", "", page_url,
                          page_number=1 if page_url else 2)
            data = {"quality": qn, "format": "mp4", "durl": [{"url": "https://video.test"}]}
            if quality == "1080P":
                data = {"dash": {"audio": [{"id": 30280, "baseUrl": "https://audio.test"}]}}
            with patch("echoplay.services.playback._get_json", side_effect=[
                [{"page": 2, "cid": 123}, {"page": 1, "cid": 456}], {}, data,
            ]) as get_json, patch("echoplay.services.playback._wbi_mixin_key", return_value="key"):
                result = resolve_audio_stream(track, {}, quality)
                self.assertEqual(result.cid, 123)
                part_request = urlsplit(get_json.call_args_list[0].args[1])
                self.assertEqual(part_request.path, "/x/player/pagelist")
                self.assertEqual(parse_qs(part_request.query), {"bvid": [track.bvid]})
                query = parse_qs(urlsplit(get_json.call_args.args[1]).query)
                self.assertEqual(query["cid"], ["123"])
                self.assertEqual(query["qn"], [str(qn)])
                self.assertEqual(query["fnval"], ["1" if quality == "360P" else "4048"])
                self.assertEqual(result.url, "https://video.test" if quality == "360P" else "https://audio.test")

    def test_oversized_response_is_rejected_before_json_parsing(self):
        opener = Mock()
        opener.open.return_value = BytesIO(b'"' + b"a" * MAX_JSON_RESPONSE_BYTES + b'"')
        with self.assertRaisesRegex(RuntimeError, "接口响应超过 2 MiB"):
            _get_json(opener, "https://api.bilibili.com/x/player/pagelist")


class QualitySettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          cls.directory.name)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setOrganizationName("EchoPlayQualityTests")
        cls.app.setApplicationName("QualityTests")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_initial_width_fits_the_longest_playback_status(self):
        QSettings().setValue("appearance/skin", "default")
        with tempfile.TemporaryDirectory() as directory:
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(LibraryStore(Path(directory) / "library.db"))
            try:
                window.show()
                status = window.playback_status
                window._on_media_status_changed(QMediaPlayer.MediaStatus.StalledMedia)
                self.app.processEvents()
                self.assertTrue(status.text().endswith(" · 等待数据"))
                required_width = window._longest_playback_status_width()
                self.assertGreaterEqual(status.width(), required_width)
                window.elapsed_label.setText("1:34:23")
                window.duration_label.setText("2:01:53")
                self.app.processEvents()
                self.assertGreaterEqual(status.width(), required_width)
                window.elapsed_label.setText("00:00")
                window.duration_label.setText("00:00")
                if window.width() > window.minimumWidth():
                    window.resize(window.width() - 1, window.height())
                    self.app.processEvents()
                    self.assertLess(status.width(), required_width)

                window._set_skin("excel")
                window.resize(window.minimumWidth(), window.height())
                self.app.processEvents()
                self.assertTrue(status.isVisible())
                self.assertIs(status.parentWidget(), window.playback_info)
                self.assertEqual(window.excel_playback_row_header.height(), window.excel_transport.height())

                window.active_play_id = "buffering"
                with patch.object(QMediaPlayer, "mediaStatus", return_value=QMediaPlayer.MediaStatus.BufferingMedia):
                    window._on_media_buffer_progress(0.35)
                self.assertTrue(status.text().endswith(" · 缓冲中"))
                self.assertIn("缓冲进度 35%", status.toolTip())

                error = "测试错误详情" * 20
                with patch.object(QMessageBox, "warning") as warning:
                    window._playback_failed(error)
                self.assertTrue(status.text().endswith(" · 播放失败"))
                self.assertIn(error, status.toolTip())
                warning.assert_called_once_with(window, "播放失败", error)
            finally:
                window.close()

    def test_selection_persistence_vip_gating_and_cache_invalidation(self):
        QSettings().clear()
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                hires = window.quality_buttons["HiRes"]
                self.assertFalse(hires.isEnabled())
                window.quality_buttons["360P"].click()
                self.assertEqual(window.stream_quality, "360P")
                self.assertEqual(QSettings().value("playback/stream_quality"), "360P")
                window.bilibili_cookies = {"SESSDATA": "test"}
                window._account_profile_loaded(("VIP", "", True), dict(window.bilibili_cookies))
                self.assertTrue(hires.isEnabled())
                job = Mock()
                window._next_audio_prefetch = job
                window.quality_buttons["HiRes"].click()
                self.assertEqual(window.stream_quality, "HiRes")
                job.cancel.assert_called_once()
                self.assertIsNone(window._next_audio_prefetch)
                window._account_profile_loaded(("Expired", "", False), dict(window.bilibili_cookies))
                self.assertFalse(hires.isEnabled())
                self.assertEqual(window.stream_quality, "1080P")
                window._set_stream_quality("HiRes")
                self.assertTrue(window.quality_buttons["1080P"].isChecked())
                for skin in ("default", "excel"):
                    window._set_skin(skin)
                    for theme in ("light", "dark"):
                        window._set_theme(theme)
                        self.assertFalse(hires.isEnabled())
                window._set_stream_quality("360P")
            finally:
                window.close()
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                reopened = MainWindow(store)
            try:
                self.assertTrue(reopened.quality_buttons["360P"].isChecked())
                self.assertEqual(reopened.stream_quality, "360P")
            finally:
                reopened.close()
