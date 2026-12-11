from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from echoplay.models import Track
from echoplay.services.bilibili import BilibiliError, SEARCH_RATE_LIMIT_MESSAGE, SEARCH_VERIFICATION_MESSAGE
from echoplay.services.playlist_import import BiliFavoriteFolder, ImportSong
from echoplay.services.playlist_import_job import ImportSource, finish_import_job, latest_import_source, run_import_job


class PlaylistImportJobTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "progress.sqlite3"
        self.now = 10_000.0
        self.enterContext(patch("echoplay.services.playlist_import_job.time", lambda: self.now))
        self.source = ImportSource("text", "第一首 - 歌手\n第二首 - 歌手")

    def cancellation(self):
        event = Event()

        def wait(seconds):
            self.now += seconds
            return event.is_set()

        self.enterContext(patch.object(event, "wait", wait))
        return event

    def test_paused_job_resumes_only_pending_rows(self):
        cancelled = self.cancellation()
        first = Track("BV1xx411c7mD", "视频1", "", "", "", "")
        second = Track("BV1xx411c7mX", "视频2", "", "", "", "")

        def pause_after_first(progress):
            if progress.completed == 1:
                cancelled.set()

        with patch("echoplay.services.playlist_import.search_videos", return_value=[first]) as search:
            outcome = run_import_job(self.path, self.source, {}, cancelled, pause_after_first)
        self.assertEqual(search.call_count, 1)
        self.assertIsNone(outcome.preview)
        self.assertEqual(outcome.progress.completed, 1)
        self.assertEqual(latest_import_source(self.path, "text"), self.source)

        with patch("echoplay.services.playlist_import.search_videos", return_value=[second]) as search:
            outcome = run_import_job(self.path, self.source, {}, self.cancellation(), lambda _: None)
        search.assert_called_once_with("第二首 - 歌手", page=1)
        self.assertEqual([track.title for _, track in outcome.preview.matches], ["第一首", "第二首"])
        finish_import_job(self.path, self.source.key)
        self.assertIsNone(latest_import_source(self.path, "text"))

    def test_requests_are_paced_and_retry_after_is_respected(self):
        requests = []
        rate = BilibiliError(SEARCH_RATE_LIMIT_MESSAGE)
        rate.__cause__ = HTTPError("https://api.bilibili.com", 429, "", {"Retry-After": "180"}, None)
        tracks = [Track("BV1xx411c7mD", "第一首", "", "", "", ""),
                  Track("BV1xx411c7mX", "第二首", "", "", "", "")]

        def search(*args, **kwargs):
            requests.append(self.now)
            if len(requests) == 2:
                raise rate
            return [tracks[0 if len(requests) == 1 else 1]]

        progress = []
        online_source = ImportSource("online", "https://music.163.com/#/playlist?id=1")
        with patch("echoplay.services.playlist_import.read_online_playlist",
                   return_value=("在线歌单", [ImportSong("第一首"), ImportSong("第二首")])) as read, \
             patch("echoplay.services.playlist_import.search_videos", side_effect=search):
            outcome = run_import_job(self.path, online_source, {}, self.cancellation(), progress.append)
        read.assert_called_once()
        self.assertEqual(requests[1] - requests[0], 1.5)
        self.assertGreaterEqual(requests[2] - requests[1], 180)
        self.assertTrue(any("暂时限制" in event.message for event in progress))
        self.assertEqual(outcome.progress.completed, 2)

    def test_keyword_fallback_keeps_three_second_spacing(self):
        requests = []
        track = Track("BV1xx411c7mD", "视频1", "", "", "", "")
        source = ImportSource("text", "Song - Artist")

        def search(*args, **kwargs):
            requests.append(self.now)
            return [track] if len(requests) > 1 else []

        with patch("echoplay.services.playlist_import.search_videos", side_effect=search):
            run_import_job(self.path, source, {}, self.cancellation(), lambda _: None)
        self.assertEqual(requests[1] - requests[0], 3)

    def test_resume_retries_only_legacy_unmatched_online_rows(self):
        source = ImportSource("online", "https://music.163.com/#/playlist?id=1")
        track = Track("BV1xx411c7mD", "视频1", "", "", "", "")
        fallback = Track("BV1xx411c7mX", "视频2", "", "", "", "")
        songs = [ImportSong("First"), ImportSong("Second (Remix)", "Artist")]
        with patch("echoplay.services.playlist_import.read_online_playlist", return_value=("在线歌单", songs)), \
             patch("echoplay.services.playlist_import.search_videos", side_effect=[[track], [], []]):
            run_import_job(self.path, source, {}, self.cancellation(), lambda _: None)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("UPDATE job_data SET value = ? WHERE job_id = ? AND key = ?",
                               ('["Second (Remix) · Artist", null]', source.key, "match:1"))
        with patch("echoplay.services.playlist_import.search_videos", return_value=[fallback]) as search:
            outcome = run_import_job(self.path, source, {}, self.cancellation(), lambda _: None)
        search.assert_called_once_with("Second·Artist", page=1)
        self.assertEqual([track.bvid for _, track in outcome.preview.matches], [track.bvid, fallback.bvid])

    def test_verification_waits_for_manual_resume(self):
        with patch("echoplay.services.playlist_import.search_videos",
                   side_effect=BilibiliError(SEARCH_VERIFICATION_MESSAGE)) as search:
            outcome = run_import_job(self.path, self.source, {}, self.cancellation(), lambda _: None)
        search.assert_called_once()
        self.assertIsNone(outcome.preview)
        self.assertIn("进度已保存", outcome.progress.message)

    def test_favorites_restores_completed_pages(self):
        source = ImportSource("favorites", folders=(BiliFavoriteFolder(42, "收藏", 2),))
        first = {"bvid": "BV1xx411c7mD", "title": "视频1", "page": 1}
        second = {"bvid": "BV1xx411c7mX", "title": "视频2", "page": 1}
        cancelled = self.cancellation()

        def pause_after_page(progress):
            if progress.completed == 1:
                cancelled.set()

        with patch("echoplay.services.playlist_import._read_json",
                   return_value={"code": 0, "data": {"medias": [first], "has_more": True}}) as request:
            outcome = run_import_job(self.path, source, {}, cancelled, pause_after_page)
        request.assert_called_once()
        self.assertIsNone(outcome.preview)

        with patch("echoplay.services.playlist_import._read_json",
                   return_value={"code": 0, "data": {"medias": [second], "has_more": False}}) as request:
            outcome = run_import_job(self.path, source, {}, self.cancellation(), lambda _: None)
        self.assertEqual([call.args[1]["pn"] for call in request.call_args_list], [2])
        self.assertEqual([track.title for _, track in outcome.preview[0].matches], ["视频1", "视频2"])
