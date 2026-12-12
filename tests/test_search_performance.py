import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QEnterEvent, QHoverEvent, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox, QPushButton
from echoplay.models import CreatorSubscription, Track
from echoplay.services import bilibili as api
from echoplay.ui.main_window import MainWindow
from echoplay.ui.workers import Worker
from echoplay.storage import LibraryStore


class SearchServicePerformanceTests(unittest.TestCase):
    def test_qq_chart_expands_preview_and_rejects_stale_or_repeated_ranks(self):
        from echoplay.services.playlist_import import ImportSong, MusicChart, _complete_qq_chart

        chart = MusicChart(4, "流行指数榜", "", 0, 0, "", "巅峰榜", 100, "2026-12-12")
        preview = [ImportSong(str(i)) for i in range(1, 21)]
        ranks = [{"rank": i, "title": str(i)} for i in range(21, 101)]
        board = {"topId": 4, "period": chart.period, "song": ranks}
        for result in (board, dict(board, period="2026-12-11"), dict(board, song=ranks[1:]), OSError()):
            songs = preview.copy()
            response = {"detail": {"data": {"data": result}}} if isinstance(result, dict) else result
            with patch("echoplay.services.playlist_import._read_json", side_effect=[response]) as read:
                _complete_qq_chart(chart, songs, None)
                params = json.loads(read.call_args.args[1]["data"])["detail"]["param"]
                self.assertEqual((params["offset"], params["num"]), (20, 80))
            if result is board:
                self.assertEqual([song.title for song in songs], [str(i) for i in range(1, 101)])
            else:
                self.assertEqual(songs, preview)

    def test_qq_chart_uses_web_order_and_handles_missing_mv_details(self):
        from echoplay.services.playlist_import import ImportSong, _parse_qq_chart

        chart = {"topId": 4, "title": "流行指数榜", "updateTime": "2026-12-12", "totalNum": 100}
        data = {
            "topNavData": [{"groupName": "巅峰榜", "toplist": [chart]}],
            "currentToplistId": 4, "data": chart,
            "rankList": [{"songId": 2, "title": "Second"}, {"songId": 1, "title": "First"}],
            "songInfoList": [{"id": 1, "title": "First", "interval": 65, "title_hilight": None},
                             {"id": 2, "title": "Second", "singer": [{"name": "A"}, {"name": "B"}]}],
        }
        page = "window.__INITIAL_DATA__ =" + json.dumps(data).replace("null", "undefined") + "</script>"
        charts, songs = _parse_qq_chart(page, 4)
        self.assertEqual(charts[0].group, "巅峰榜")
        self.assertEqual(charts[0].total, 100)
        self.assertEqual(songs, [ImportSong("Second", "A / B"), ImportSong("First", "", 65)])
        with self.assertRaises(ValueError):
            _parse_qq_chart(page, 62)
        data.update(songInfoList=[], rankList=[{"title": "MV", "singerName": "Singer"}])
        _, songs = _parse_qq_chart("window.__INITIAL_DATA__=" + json.dumps(data), 4)
        self.assertEqual(songs, [ImportSong("MV", "Singer")])

    def test_netease_chart_fills_missing_songs_in_chart_order(self):
        from threading import Event
        from echoplay.services import playlist_import as playlists

        first = {"id": 1, "name": "First", "ar": [{"name": "Artist"}], "dt": 61000}
        second = {"id": 2, "name": "Second"}
        catalog = {"code": 200, "list": [{"id": 8, "name": "飙升榜"}]}
        detail = {"code": 200, "playlist": {"tracks": [second], "trackIds": [{"id": 1}, {"id": 2}]}}
        with patch.object(playlists, "_read_json", side_effect=[
            catalog, detail, {"code": 200, "songs": [first]}
        ]) as read:
            chart, = playlists.fetch_netease_charts()
            songs = playlists.fetch_netease_chart_songs(chart.id, Event())
            self.assertEqual(read.call_args.args[1]["c"], '[{"id":1}]')
            self.assertEqual(songs, [playlists.ImportSong("First", "Artist", 61), playlists.ImportSong("Second")])

    def test_music_chart_resolves_latest_published_period_across_years(self):
        periods = {"list": {
            "2027": [{"ID": 93, "priod": 26, "publish_time": 300},
                     {"ID": 92, "priod": 25, "publish_time": 200}],
            "2026": [{"ID": 91, "priod": 24, "publish_time": 100}],
        }}
        songs = {"list": [
            {"rank": 2, "music_title": "Second", "creation_bvid": "BV2"},
            {"rank": 1, "music_title": "First", "creation_bvid": "BV1", "creation_duration": 125},
        ]}
        with patch.object(api.time, "time", return_value=250), patch.object(
            api, "_get_json", side_effect=[periods, songs]
        ) as fetch:
            period, entries = api.fetch_music_chart()
        self.assertEqual(period, 25)
        self.assertTrue(fetch.call_args.args[0].endswith("music_list?list_id=92"))
        self.assertEqual([entry.song for entry in entries], ["First", "Second"])
        self.assertEqual(entries[0].track.duration, "2:05")

    def setUp(self):
        api._SEARCH_SESSIONS.clear();api._COVER_CACHE.clear()

    def test_preparation_reused_for_pagination_and_separated_by_account(self):
        opener=Mock();opener.open.return_value.__enter__=Mock(return_value=Mock(headers={}))
        opener.open.return_value.__exit__=Mock(return_value=False)
        data={'result':[{'bvid':'BV1','title':'Song','pic':'//cover.test/image.jpg'}]}
        with patch.object(api,'build_opener',return_value=opener) as build, \
             patch.object(api,'_open_api_json',return_value=data) as get_api, \
             patch.object(api.time,'monotonic',return_value=100) as clock:
            first=api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(api.search_videos('music',cookies={'SESSDATA':'account-a'}),first)
            second=api.search_videos('music',cookies={'SESSDATA':'account-a'},page=2)
            self.assertEqual(first,second)
            self.assertEqual(build.call_count, 1)
            self.assertEqual(opener.open.call_count,1);self.assertEqual(get_api.call_count,2)
            clock.return_value=131
            api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(get_api.call_count,3)
            self.assertEqual(build.call_count, 1)
            api.search_videos('music',cookies={'SESSDATA':'account-b'})
            self.assertEqual(build.call_count, 2)
            clock.return_value=701
            api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(build.call_count, 2)
            get_api.side_effect=api.BilibiliError('failure')
            with self.assertRaises(api.BilibiliError):api.search_videos('other',cookies={'SESSDATA':'account-a'})
            get_api.side_effect=None
            api.search_videos('other',cookies={'SESSDATA':'account-a'})
            self.assertEqual(build.call_count, 2)

    def test_guest_search_reuses_homepage_cookie_and_sends_standard_query(self):
        requests = []

        class Website(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers))
                self.send_response(200)
                if self.path == "/":
                    self.send_header("Set-Cookie", "visitor=homepage; Path=/")
                    self.end_headers()
                    return
                self.end_headers()
                self.wfile.write(b'{"code":0,"data":{"result":[{"bvid":"BV1"}]}}')

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Website) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                with patch.object(api, "HOME_URL", f"{origin}/"), \
                        patch.object(api, "SEARCH_API_URL", f"{origin}/x/web-interface/search/type"):
                    api.search_videos("Taylor Swift")
                    api.search_videos("Taylor Swift", page=2)
            finally:
                server.shutdown()
                thread.join()

        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0][0], "/")
        self.assertEqual(requests[0][1]["Accept"], "text/html")
        for page, (target, headers) in enumerate(requests[1:], 1):
            url = urlsplit(target)
            self.assertEqual(url.path, "/x/web-interface/search/type")
            self.assertEqual(parse_qs(url.query), {
                "search_type": ["video"], "keyword": ["Taylor Swift"], "page": [str(page)], "pagesize": ["20"],
            })
            self.assertEqual(headers["Cookie"], "visitor=homepage")

    def test_search_challenge_and_connection_refusal_are_reported(self):
        body_marker = {"v_voucher": "test-marker"}
        header_marker = {"x-bili-gaia-vvoucher": "test-marker"}
        cases = (
            (200, {}, {"code": 0, "data": body_marker}),
            (200, {}, {"code": -352, "data": body_marker}),
            (200, header_marker, None),
            (412, header_marker, None),
        )
        for status, headers, payload in cases:
            with self.subTest(status=status, headers=headers, payload=payload):
                api._SEARCH_SESSIONS.clear()
                opener = Mock()
                response = Mock(headers=headers)
                response.read.return_value = json.dumps(payload).encode() if payload else b""
                search_response = (nullcontext(response) if status == 200 else
                                   HTTPError(api.SEARCH_API_URL, status, "blocked", headers, None))
                opener.open.side_effect = [
                    nullcontext(Mock(headers={})), search_response, URLError(ConnectionRefusedError()),
                ]
                with patch.object(api, "build_opener", return_value=opener) as build:
                    with self.assertRaisesRegex(api.BilibiliError, "要求验证"):
                        api.search_videos("taylor swift")
                    request = opener.open.call_args.args[0]
                    self.assertEqual(parse_qs(urlsplit(request.full_url).query)["keyword"], ["taylor swift"])
                    self.assertEqual(opener.open.call_count, 2)
                    with self.assertRaisesRegex(api.BilibiliError, "系统代理"):
                        api.search_videos("taylor swift")
                    build.assert_called_once()

    def test_homepage_verification_stops_before_search_api(self):
        opener = Mock()
        response = Mock(headers={"x-bili-gaia-vvoucher": "test-marker"})
        opener.open.return_value = nullcontext(response)
        with patch.object(api, "build_opener", return_value=opener):
            with self.assertRaisesRegex(api.BilibiliError, "要求验证"):
                api.search_videos("Taylor Swift")
        opener.open.assert_called_once()
        self.assertEqual(opener.open.call_args.args[0].full_url, api.HOME_URL)

    def test_search_preserves_pagination_metadata_for_short_pages(self):
        results = [{"bvid": "BV1", "title": "Song"}]
        with patch.object(api, "_request_search_page") as request_page:
            request_page.return_value = {"numPages": 3, "result": results}
            first = api.search_videos("music", page=1)
            self.assertEqual([track.bvid for track in first], ["BV1"])
            self.assertTrue(first.has_more)
            self.assertTrue(api.search_videos("music", page=1).has_more)
            request_page.assert_called_once()

            request_page.return_value = {"numResults": 21, "pagesize": 20, "result": results}
            self.assertFalse(api.search_videos("music", page=2).has_more)
            request_page.return_value = {"result": results}
            self.assertIsNone(api.search_videos("music", page=3).has_more)

    def test_exact_video_search_and_short_link_use_video_details(self):
        data = {"bvid": "BV1GJ411x7h7", "title": "Video", "duration": 180}
        with patch.object(api, "_get_json", return_value=data) as get, \
                patch.object(api, "_request_search_page") as search:
            first = api.search_videos("bv1GJ411x7h7")
            self.assertEqual([track.bvid for track in first], ["BV1GJ411x7h7"])
            self.assertFalse(first.has_more)
            self.assertEqual(first.total, 1)
            self.assertEqual(api.search_videos("bv1GJ411x7h7", page=2), [])
            self.assertEqual(parse_qs(urlsplit(get.call_args.args[0]).query), {"bvid": ["BV1GJ411x7h7"]})
            short_url = "https://b23.tv/example"
            redirect = HTTPError(short_url, 302, "Found", {"Location": "https://www.bilibili.com/video/av123"}, None)
            with patch.object(api, "build_opener") as opener:
                opener.return_value.open.side_effect = redirect
                self.assertEqual(api.fetch_video_from_url("b23.tv/example").bvid, data["bvid"])
                opener.return_value.open.assert_called_once()
            self.assertEqual(parse_qs(urlsplit(get.call_args.args[0]).query), {"aid": ["123"]})
            search.assert_not_called()

    def test_uploader_id_survives_search_details_and_library_storage(self):
        data = {"bvid": "BV1GJ411x7h7", "title": "Video", "owner": {"mid": 42},
                "pubdate": 1749661200,
                "pages": [{"page": 1, "part": "First"}]}
        with patch.object(api, "_request_search_page", return_value={"result": [
            {"bvid": data["bvid"], "title": "Video", "mid": "42", "pubdate": data["pubdate"]},
        ]}), patch.object(api, "_get_json", return_value=data):
            result = api.search_videos("keyword")[0]
            exact = api.search_videos(data["bvid"])[0]
            part = api.fetch_video_pages(exact)[0]
        self.assertEqual((result.uploader_id, exact.uploader_id, part.uploader_id), (42, 42, 42))
        self.assertEqual([track.published_at for track in (result, exact, part)], [data["pubdate"]] * 3)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "library.db"
            store = LibraryStore(path)
            store.add(part)
            store.add(replace(part, uploader_id=None))
            store.record_playback(part)
            reopened = LibraryStore(path)
            self.assertEqual(reopened.list_tracks()[0].uploader_id, 42)
            self.assertEqual(reopened.list_playback_history()[0].uploader_id, 42)

    def test_creator_search_uses_uploader_and_keyword_in_catalog_query(self):
        nav = {"wbi_img": {"img_url": f"https://test/{'a' * 32}.png",
                           "sub_url": f"https://test/{'b' * 32}.png"}}
        with patch.object(api, "_prepare_public_session"), patch.object(
            api, "_open_api_json", side_effect=[nav, {"list": {"vlist": [
                {"bvid": "BV1GJ411x7h7", "title": "Video", "created": 1749661200},
            ]}}],
        ) as request:
            results = api.fetch_creator_videos(42, 2, "click", "Author", keyword=" Taylor Swift ")
        self.assertEqual(results[0].published_at, 1749661200)
        query = parse_qs(urlsplit(request.call_args.args[1]).query)
        self.assertEqual(query["mid"], ["42"])
        self.assertEqual(query["keyword"], ["Taylor Swift"])
        self.assertEqual(query["pn"], ["2"])

    def test_public_creator_search_filters_uploader_and_title(self):
        track = Track("BV1", "Song by Taylor Swift", "Author", "03:00", "", "", uploader_id=42)
        results = api.SearchResults([
            track, replace(track, bvid="BV2", uploader_id=97),
            replace(track, bvid="BV3", title="Other song"),
        ], has_more=True)
        with patch.object(api, "search_videos", return_value=results) as search:
            matches = api.search_creator_public_videos(42, "Author", 2, keyword=" Taylor Swift ")
        search.assert_called_once_with("Author Taylor Swift", page=2)
        self.assertEqual(matches, [track])
        self.assertTrue(matches.has_more)

    def test_search_result_normalization_keeps_first_match_and_total(self):
        data = {"numResults": 21, "pagesize": 20, "result": [
            None, {"bvid": "BV1", "title": '<EM class="keyword">Song</EM> &amp; Band', "pic": "//img.test/a"},
            {"bvid": "BV1", "title": "Duplicate"}, {"bvid": "invalid", "title": "Invalid"},
            {"bvid": "BV2"},
        ]}
        with patch.object(api, "_request_search_page", return_value=data):
            results = api.search_videos("music")
        self.assertEqual([(track.bvid, track.title) for track in results], [
            ("BV1", "Song & Band"), ("BV2", "BV2"),
        ])
        self.assertEqual(results[0].cover_url, "https://img.test/a")
        self.assertTrue(results.has_more)
        self.assertEqual(results.total, 21)

    def test_suggestions_keep_unique_terms_and_ignore_network_errors(self):
        payload = {"code": 0, "result": {"tag": [
            {"value": " 第一首 "}, {"term": "第一首"}, {"term": "第二首"}, None,
        ]}}
        response = Mock(read=Mock(return_value=json.dumps(payload).encode()))
        with patch.object(api, "urlopen", return_value=nullcontext(response)) as request:
            self.assertEqual(api.fetch_search_suggestions("一"), ["第一首", "第二首"])
            self.assertEqual(parse_qs(urlsplit(request.call_args.args[0].full_url).query)["term"], ["一"])
            request.side_effect = URLError("offline")
            self.assertEqual(api.fetch_search_suggestions("一"), [])

    def test_search_retries_only_the_request_interrupted_by_tls_eof(self):
        successful_responses = [
            Mock(headers={}),
            Mock(headers={}, read=Mock(return_value=b'{"code":0,"data":{"result":[{"bvid":"BV1"}]}}')),
        ]
        for stage in range(len(successful_responses)):
            with self.subTest(stage=stage):
                api._SEARCH_SESSIONS.clear()
                responses = [nullcontext(response) for response in successful_responses]
                responses.insert(stage, URLError(ssl.SSLEOFError(8, "unexpected EOF")))
                opener = Mock()
                opener.open.side_effect = responses
                with patch.object(api, "build_opener", return_value=opener) as build, \
                        patch.object(api.time, "sleep") as delay:
                    tracks = api.search_videos("music", page=2)
                    self.assertEqual([track.bvid for track in tracks], ["BV1"])
                    self.assertEqual(api.search_videos("music", page=2), tracks)
                    build.assert_called_once()
                    delay.assert_called_once_with(api._SEARCH_TLS_RETRY_DELAY)
                requests = [call.args[0] for call in opener.open.call_args_list]
                self.assertEqual(len(requests), 3)
                self.assertIs(requests[stage], requests[stage + 1])
                self.assertEqual(parse_qs(urlsplit(requests[-1].full_url).query)["page"], ["2"])

    def test_search_reports_repeated_body_eof_and_does_not_retry_certificate_errors(self):
        opener = Mock()
        response = Mock(headers={}, read=Mock(side_effect=ssl.SSLEOFError(8, "unexpected EOF")))
        opener.open.side_effect = [nullcontext(response), nullcontext(response)]
        with patch.object(api.time, "sleep") as delay:
            with self.assertRaisesRegex(api.BilibiliError, "HTTPS 连接中途断开"):
                api._open_api_json(opener, api.SEARCH_API_URL)
            self.assertEqual(opener.open.call_count, 2)
            delay.assert_called_once()

            opener.open.reset_mock()
            delay.reset_mock()
            opener.open.side_effect = URLError(ssl.SSLCertVerificationError(1, "certificate error"))
            with self.assertRaises(URLError):
                api._open_api_json(opener, api.SEARCH_API_URL)
            opener.open.assert_called_once()
            delay.assert_not_called()

    def test_covers_are_cached_by_url_with_bounded_memory_and_failures_not_cached(self):
        track=Track('BV1','Song','Artist','03:00','https://cover.test/a.jpg','')
        response=Mock();response.read.return_value=b'123456'
        manager=Mock();manager.__enter__=Mock(return_value=response);manager.__exit__=Mock(return_value=False)
        with patch.object(api,'urlopen',return_value=manager) as download:
            self.assertEqual(api.fetch_cover(track),('BV1',b'123456'))
            self.assertEqual(api.fetch_cover(replace(track,bvid='BV2')),('BV2',b'123456'))
            download.assert_called_once()
            self.assertEqual(download.call_args.args[0].get_header('User-agent'),api.WEB_HEADERS['User-Agent'])
            response.read.return_value = b'new'
            self.assertEqual(api.fetch_cover(track, refresh=True), ('BV1', b'new'))
            self.assertEqual(api.cached_cover(track.cover_url), b'new')
            response.read.return_value = b'123456'
            with patch.object(api,'_COVER_CACHE_BYTES',8):
                api.fetch_cover(replace(track,cover_url='https://cover.test/b.jpg'))
                self.assertIsNone(api.cached_cover(track.cover_url))
        with patch.object(api,'urlopen',side_effect=TimeoutError):
            failed=replace(track,cover_url='https://cover.test/fail.jpg')
            self.assertEqual(api.fetch_cover(failed),('BV1',b''))
            self.assertIsNone(api.cached_cover(failed.cover_url))


    def test_subscription_poll_counts_distinct_new_uploads_and_respects_rate_limits(self):
        track = Track("BVnew", "One", "Author", "03:00", "", "", published_at=120)
        other = replace(track, bvid="BVother", published_at=101)
        old = replace(track, bvid="BVold", published_at=100)
        pages = [api.SearchResults([track, other], has_more=True),
                 api.SearchResults([other, old], has_more=True),
                 api.BilibiliError(api.SEARCH_RATE_LIMIT_MESSAGE)]
        report = Mock()
        cancelled = Mock()
        cancelled.is_set.return_value = False
        cancelled.wait.return_value = False
        with patch.object(api, "fetch_creator_videos", side_effect=pages) as fetch:
            api.check_creator_updates([(42, "First", 100), (97, "Second", 100), (99, "Third", 100)],
                                      {}, cancelled, report)
        report.assert_called_once_with((42, 100, 2))
        self.assertEqual([call.args[:3] for call in fetch.call_args_list], [(42, 1, "pubdate"), (42, 2, "pubdate"),
                                                                          (97, 1, "pubdate")])


class SearchQueuePerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat,QSettings.Scope.UserScope,self.directory.name)
        self.app.setOrganizationName('SearchPerformanceTests');self.app.setApplicationName('Performance')
        with patch('echoplay.ui.main_window.load_session',return_value={}):
            self.window=MainWindow(LibraryStore(Path(self.directory.name)/'library.db'))

    def tearDown(self):
        self.window.close();self.app.processEvents();self.directory.cleanup()

    def test_discovery_cards_open_music_chart_without_playlist_import(self):
        from echoplay.ui.main_window import PlaylistCreateDialog, _LibraryMode

        window = self.window
        window._set_library_browse_mode(_LibraryMode.FAVORITES)
        window.page_stack.setCurrentWidget(window.search_tab)
        window.show()
        for skin in ("default", "excel"):
            window._set_skin(skin)
            self.app.processEvents()
            cards = window.discovery_cards
            heading = window.discovery_heading
            self.assertTrue(heading.isVisible())
            self.assertEqual(heading.text(), "榜单")
            self.assertEqual(window.recommendation_heading.text(), "推荐")
            self.assertEqual(window.recommendation_cards[0].text(), "全部歌曲")
            self.assertGreater(window.recommendation_heading.y(), cards[0].geometry().bottom())
            self.assertEqual(heading.font().pixelSize(), 14 if skin == "excel" else 20)
            self.assertLess(heading.geometry().bottom(), cards[0].y())
            self.assertEqual([c.text() for c in cards], ["Bilibili", "QQ音乐", "网易云音乐"])
            self.assertTrue(all(c.isVisible() and c.height() > 0 for c in cards))
            with patch.object(window, "_start_worker") as start:
                cards[0].click()
                worker = start.call_args.args[0]
                self.assertIs(worker.function, api.fetch_music_chart)
                self.assertFalse(window.search_input.isVisible())
                self.assertFalse(window.discovery_row.isVisible())
                self.assertFalse(heading.isVisible())
                self.assertFalse(window.recommendation_heading.isVisible())
                track = Track("BV1", "Video", "Author", "3:20", "", "")
                worker.signals.succeeded.emit((28, [api.MusicChartEntry(1, "Song", 123, track)]))
                self.assertEqual(window.results.count(), 1)
                self.assertIn("第 28 期", window.search_status.text())
                self.app.processEvents()
                self.assertTrue(window.search_nav_button.isChecked())
                window.search_nav_button.click()
                self.assertTrue(window.discovery_row.isVisible())
                self.assertEqual(window.search_status.text(), window._initial_search_hint)
                self.assertTrue(window.search_input.isVisible())
                self.assertEqual(window.results.count(), 0)
                cards[0].click()
                pending = start.call_args.args[0]
                window.search_nav_button.click()
                pending.signals.succeeded.emit((29, [api.MusicChartEntry(1, "Song", 123, track)]))
                self.assertEqual(window.results.count(), 0)
                self.assertTrue(window.discovery_row.isVisible())
                cards[0].click()
                start.call_args.args[0].signals.failed.emit("network error")
                window.settings_nav_button.click()
                window.search_nav_button.click()
                self.assertTrue(window.discovery_row.isVisible())
                self.assertEqual(window.search_status.text(), window._initial_search_hint)
            window.search_input.setText("music")
            self.assertTrue(window.discovery_row.isHidden())
            window.search_input.clear()
            self.assertTrue(window.discovery_row.isVisible())
            with patch.object(PlaylistCreateDialog, "exec", return_value=0) as opened, patch.object(window, "_start_worker"):
                self.assertTrue(cards[1].isEnabled())
                cards[1].click()
                opened.assert_not_called()
                self.assertTrue(window._viewing_favorites)
                window.search_nav_button.click()

    def test_chart_back_restores_selection_scroll_and_ignores_late_search(self):
        from echoplay.services.playlist_import import ImportSong, MusicChart

        window = self.window
        window.show()
        charts = [MusicChart(i, f"榜单{i}", "", 0, 0, "", "排行榜") for i in range(1, 40)]
        songs = [ImportSong(f"Song {i}", "Artist", 120) for i in range(100)]
        view = window.music_charts
        with patch.object(window, "_start_worker") as start:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for platform in (1, 2):
                    window.search_nav_button.click()
                    self.assertFalse(window.chart_back.isVisible())
                    window.discovery_cards[platform].click()
                    if platform == 1:
                        start.call_args.args[0].signals.succeeded.emit((charts, songs))
                    else:
                        start.call_args.args[0].signals.succeeded.emit(charts)
                    view.boards.setCurrentRow(25)
                    start.call_args.args[0].signals.succeeded.emit((charts, songs) if platform == 1 else songs)
                    self.app.processEvents()
                    view.table.selectRow(63)
                    view.table.verticalScrollBar().setValue(60 * view.table.rowHeight(0))
                    view.boards.verticalScrollBar().setValue(17)
                    offsets = (view.boards.verticalScrollBar().value(), view.table.verticalScrollBar().value())
                    view.search.click()
                    self.app.processEvents()
                    pending = start.call_args.args[0]
                    self.assertTrue(window.chart_back.isVisible())
                    self.assertFalse(window.chart_back.icon().isNull())
                    title = window.search_tab.findChild(QLabel, "excelSearchTitleCell" if skin == "excel" else "pageTitle")
                    self.assertLess(window.chart_back.geometry().bottom(), title.y())
                    if skin == "default":
                        self.assertEqual(window.chart_back.width(), title.width())
                    window.chart_back.click()
                    pending.signals.succeeded.emit([Track("BV1", "Old", "Artist", "03:00", "", "")])
                    self.app.processEvents()
                    self.assertTrue(view.isVisible())
                    self.assertFalse(window.chart_back.isVisible())
                    self.assertEqual(window.results.count(), 0)
                    self.assertEqual((view.boards.currentRow(), view.table.currentIndex().row()), (25, 63))
                    self.assertEqual((view.boards.verticalScrollBar().value(),
                                      view.table.verticalScrollBar().value()), offsets)
                    self.assertIs(start.call_args.args[0], pending)
                    window.search_nav_button.click()
                    window.search_input.setText("ordinary")
                    window.search()
                    self.assertFalse(window.chart_back.isVisible())

    def test_excel_chart_group_dividers_and_song_header_grid(self):
        from echoplay.services.playlist_import import ImportSong, MusicChart

        window = self.window
        window._set_skin("excel")
        window.show()
        window.search_nav_button.click()
        charts = [MusicChart(i, str(i), "", 0, 0, "", group)
                  for i, group in ((4, "巅峰榜"), (5, "地区榜"))]
        with patch.object(window, "_start_worker") as start:
            window.discovery_cards[1].click()
            start.call_args.args[0].signals.succeeded.emit((charts, [ImportSong("Song")]))
        view = window.music_charts
        for theme in ("light", "dark"):
            window._set_theme(theme)
            self.app.processEvents()
            border = window._theme_colors()["border"]
            boards = view.boards.viewport().grab().toImage()
            scale = boards.devicePixelRatio()
            for row in range(4):
                rect = view.boards.visualItemRect(view.boards.item(row))
                self.assertEqual(boards.pixelColor(5, round((rect.bottom() + 1) * scale) - 1).name(), border)
            head = view.table.horizontalHeader()
            image = head.viewport().grab().toImage()
            for column in range(4):
                x = round((head.sectionViewportPosition(column) + head.sectionSize(column)) * scale) - 1
                self.assertEqual(image.pixelColor(x, image.height() // 2).name(), border)
                for y in (0, image.height() - 1):
                    self.assertEqual(image.pixelColor(x - 6, y).name(), border)

    def test_qq_chart_defaults_to_rising_and_discards_late_responses(self):
        from echoplay.services.playlist_import import ImportSong, MusicChart, fetch_qq_chart

        window = self.window
        window.show()
        charts = [MusicChart(key, name, "", 0, 0, "", group, 100) for key, name, group in (
            (62, "飙升榜", "巅峰榜"), (4, "流行指数榜", "巅峰榜"), (5, "内地榜", "地区榜"),
        )]
        with patch.object(window, "_start_worker") as start:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                window.search_nav_button.click()
                window.discovery_cards[1].click()
                view = window.music_charts
                worker = start.call_args.args[0]
                self.assertIs(worker.function, fetch_qq_chart)
                self.assertEqual(worker.args[0], 62)
                worker.signals.succeeded.emit((charts, [ImportSong("First", "Artist", 180)]))
                self.assertIs(start.call_args.args[0], worker)
                self.assertEqual(view.boards.currentItem().text(), "飙升榜")
                self.assertEqual(view.title.text(), "QQ音乐 · 飙升榜")
                self.assertEqual(view.table.model().index(0, 3).data(), "3:00")
                view.boards.setCurrentRow(2)
                stale = start.call_args.args[0]
                self.assertEqual(stale.args[0], 4)
                view.boards.setCurrentRow(4)
                latest = start.call_args.args[0]
                self.assertEqual(latest.args[0], 5)
                latest.signals.succeeded.emit((charts, [ImportSong("New", "Artist")]))
                stale.signals.succeeded.emit((charts, [ImportSong("Stale")]))
                self.assertEqual(view.table.model().index(0, 1).data(), "New")
                view.table.selectRow(0)
                view.search.click()
                self.assertEqual(window.search_input.text(), "New Artist")
                window.search_nav_button.click()
                self.assertTrue(window.discovery_row.isVisible())

    def test_netease_hover_spans_every_column_and_clears_on_leave(self):
        from PySide6.QtGui import QMouseEvent

        window = self.window
        window.show()
        window.search_nav_button.click()
        with patch.object(window, "_start_worker"):
            window.discovery_cards[2].click()
        table = window.music_charts.table
        table.model().replace([None] * 60)
        viewport = table.viewport()
        for skin, theme in (("default", "light"), ("excel", "dark")):
            window._set_skin(skin)
            window._set_theme(theme)
            table.verticalScrollBar().setValue(0)
            self.app.processEvents()

            def check_rows(hovered, selected=-1):
                self.app.processEvents()
                image = viewport.grab().toImage()
                scale = image.devicePixelRatio()
                first = table.rowAt(0)
                for row in range(first, first + 3):
                    color = window._theme_colors()["panel"]
                    if row == selected:
                        color = window._theme_colors()["badge"]
                    elif row == hovered:
                        color = "#edeff1" if theme == "light" else "#383e49"
                    for column in range(4):
                        point = table.visualRect(table.model().index(row, column)).center()
                        self.assertEqual(image.pixelColor(point * scale).name(), color,
                                         (skin, row, column, hovered, table._hover_row))

            for row, column in ((1, 1), (1, 3), (2, 0)):
                point = table.visualRect(table.model().index(row, column)).center()
                self.app.sendEvent(viewport, QMouseEvent(
                    QEvent.Type.MouseMove, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                    Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                ))
                check_rows(row)
            table.verticalScrollBar().setValue(table.rowHeight(0))
            check_rows(3)
            self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
            self.assertEqual(table._hover_row, -1)
            table.verticalScrollBar().setValue(0)
            check_rows(-1)
            self.assertEqual(table.currentIndex().row(), -1)
            self.app.sendEvent(viewport, QMouseEvent(
                QEvent.Type.MouseMove, QPointF(point), QPointF(viewport.mapToGlobal(point)),
                Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            ))
            QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point)
            check_rows(2, selected=2)
            self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
            check_rows(-1, selected=2)
            table.setCurrentIndex(table.model().index(-1, -1))

    def test_netease_discovery_switch_retry_search_and_return(self):
        from echoplay.services.playlist_import import ImportSong, MusicChart, fetch_netease_charts

        window = self.window
        window.show()
        charts = [MusicChart(i, name, "", 0, 0, "", "云音乐特色榜") for i, name in enumerate(("飙升榜", "新歌榜"), 1)]
        with patch.object(window, "_start_worker") as start:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                window.search_nav_button.click()
                window.discovery_cards[2].click()
                view = window.music_charts
                self.assertTrue(view.isVisible())
                self.assertFalse(window.search_input.isVisible())
                self.assertIs(start.call_args.args[0].function, fetch_netease_charts)
                start.call_args.args[0].signals.succeeded.emit(charts)
                old = start.call_args.args[0]
                view.boards.setCurrentRow(2)
                self.assertTrue(old.args[1].is_set())
                start.call_args.args[0].signals.failed.emit("offline")
                self.assertTrue(view.retry.isVisible())
                view.retry.click()
                start.call_args.args[0].signals.succeeded.emit([ImportSong("New", "Singer", 123)])
                old.signals.succeeded.emit([ImportSong("Old")])
                self.assertEqual(view.table.model().index(0, 1).data(), "New")
                self.assertEqual(view.table.model().index(0, 3).data(), "2:03")
                view.table.selectRow(0)
                view.search.click()
                self.assertFalse(view.isVisible())
                self.assertEqual(window.search_input.text(), "New Singer")
                self.assertIs(start.call_args.args[0].function, api.search_videos)
                window.search_nav_button.click()
                window.discovery_cards[2].click()
                pending = start.call_args.args[0]
                window.search_nav_button.click()
                pending.signals.succeeded.emit(charts)
                self.assertEqual(view.boards.count(), 0)
                self.assertTrue(window.discovery_row.isVisible())

    def test_clearing_keyword_restores_home_and_ignores_pending_page(self):
        window = self.window
        window.show()
        track = Track("BV1", "Song", "Artist", "03:00", "", "")
        with patch.object(window, "_start_worker") as start:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                window.search_nav_button.click()
                window.search_input.setText("陈奕迅")
                window.search()
                start.call_args.args[0].signals.succeeded.emit(api.SearchResults([track], has_more=True))
                window._load_next_search_page()
                pending = start.call_args.args[0]
                window.search_input.setFocus()
                window.search_input.selectAll()
                QTest.keyClick(window.search_input, Qt.Key.Key_Backspace)
                self.assertTrue(window.search_button.isEnabled())
                self.assertTrue(window.discovery_row.isVisible())
                self.assertTrue(window.search_status.isVisible())
                self.assertEqual(window.results.count(), 0)
                self.assertFalse(window.search_has_more)
                pending.signals.succeeded.emit([replace(track, bvid="BV2")])
                self.assertEqual(window.results.count(), 0)
                self.assertEqual(window.search_status.text(), window._initial_search_hint)
                self.assertIn("陈奕迅", window.store.list_search_history())
                window.search_input.setText("second")
                window.search()
                pending = start.call_args.args[0]
                window.search_input.clear()
                pending.signals.failed.emit("network error")
                self.assertEqual(window.search_status.text(), window._initial_search_hint)
                self.assertTrue(window.discovery_row.isVisible())

    def test_discovery_click_resets_completed_and_pending_search(self):
        window = self.window
        window.show()
        track = Track("BV1", "Song", "Artist", "03:00", "", "")
        with patch.object(window, "_start_worker") as start:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                window.search_nav_button.click()
                window.search_input.setText("music")
                window.search()
                start.call_args.args[0].signals.succeeded.emit(api.SearchResults([track], has_more=True))
                self.assertGreater(window.results.count(), 0)
                window.search_nav_button.click()
                self.assertTrue(window.discovery_row.isVisible())
                self.assertEqual(window.search_input.text(), "")
                self.assertEqual(window.results.count(), 0)
                self.assertFalse(window.search_has_more)
                self.assertIn("music", window.store.list_search_history())
                window.search_input.setText("pending")
                window.search()
                pending = start.call_args.args[0]
                window.search_nav_button.click()
                self.assertTrue(window.search_button.isEnabled())
                pending.signals.succeeded.emit([track])
                self.assertEqual(window.results.count(), 0)
                self.assertEqual(window.search_status.text(), window._initial_search_hint)

    def test_signed_in_window_searches_public_videos_on_each_page(self):
        window = self.window
        window.bilibili_cookies = {"SESSDATA": "signed-in-account"}
        window.search_input.setText("music")
        with patch.object(window, "_start_worker") as start:
            window.search()
            first = start.call_args.args[0]
            self.assertIs(first.function, api.search_videos)
            self.assertEqual((first.args, first.kwargs), (("music",), {"page": 1}))

            track = Track("BV1", "Song", "Artist", "03:00", "", "")
            first.signals.succeeded.emit(api.SearchResults([track], has_more=True))
            window.results.verticalScrollBar().setRange(0, 10)
            window._maybe_load_next_search_page(10)
            second = start.call_args.args[0]
            self.assertIs(second.function, api.search_videos)
            self.assertEqual((second.args, second.kwargs), (("music",), {"page": 2}))
            self.assertFalse(window.search_button.isEnabled())
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            self.assertEqual(start.call_count, 2)
            second.signals.failed.emit("network error")
            self.assertTrue(window.search_button.isEnabled())

    def test_uploader_controls_open_profiles_from_search_history_and_library(self):
        window = self.window
        track = Track("BV1", "Song", "Author", "03:00", "", "", uploader_id=42)
        window.store.add(track)
        window.store.record_playback(track)
        window.show()
        window.page_stack.setCurrentWidget(window.search_tab)
        window._append_search_results([track], 0)
        window.show_playback_history()
        with patch.object(window, "_start_worker"), \
                patch("echoplay.ui.main_window.QDesktopServices.openUrl") as open_url:
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for page, listing in ((window.search_tab, window.results), (window.history_tab, window.history_results)):
                    window.page_stack.setCurrentWidget(page)
                    self.app.processEvents()
                    button = listing.itemWidget(listing.item(0)).findChild(QPushButton, "videoUploaderLink")
                    self.assertTrue(button.isVisible())
                    row = button.parentWidget()
                    self.assertLess(row.title.y(), button.y())
                    self.assertAlmostEqual(button.x(), row.title.x(), delta=4)
                    if skin == "default":
                        self.assertLess(button.x(), row.metadata.x())
                    self.assertEqual(button.palette().buttonText().color(),
                                     QColor(window._theme_colors()["muted"]))
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.assertIs(window.page_stack.currentWidget(), window.creator_tab)
                    self.assertEqual(window.creator_name.text(), "Author")
                    self.assertFalse(window.search_result_click_timer.isActive())
                window.page_stack.setCurrentWidget(window.library_tab)
                window.refresh_library()
                self.app.processEvents()
                row = window.library_items.visualItemRect(window.library_items.item(0))
                point = next(QPoint(x, row.bottom() - 2) for x in range(row.left(), row.right())
                             if window.library_items.uploader_at(QPoint(x, row.bottom() - 2)) is not None)
                QTest.mouseClick(window.library_viewport, Qt.MouseButton.LeftButton, pos=point)
                self.assertIs(window.page_stack.currentWidget(), window.creator_tab)
            open_url.assert_not_called()

    def test_legacy_track_resolves_uploader_using_coalesced_video_details(self):
        window = self.window
        window.show()
        track = Track("BV1", "Song", "Author", "03:00", "", "")
        with patch.object(window, "_start_worker") as start, \
                patch.object(window, "_show_uploader_homepage") as open_profile:
            window._open_video_uploader(track)
            window._open_video_uploader(track)
            start.assert_called_once()
            worker = start.call_args.args[0]
            self.assertIs(worker.function, api.fetch_video_pages)
            worker.signals.succeeded.emit([replace(track, uploader_id=42)])
            window._open_video_uploader(track)
            start.assert_called_once()
            self.assertEqual(open_profile.call_count, 2)
            self.assertEqual(open_profile.call_args.args[0].uploader_id, 42)

    def test_creator_page_reuses_result_rows_for_uploads_and_public_fallback(self):
        window = self.window
        first = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        second = replace(first, bvid="BV2", title="Second")
        window.bilibili_cookies = {"SESSDATA": "test-session"}
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(first)
            catalog, profile = [call.args[0] for call in start.call_args_list]
            self.assertIs(catalog.function, api.fetch_creator_videos)
            self.assertEqual(catalog.args[:3], (42, 1, "pubdate"))
            profile.signals.succeeded.emit(("Creator name", "", 2400))
            self.assertEqual(window.creator_name.text(), "Creator name")
            self.assertIn("2,400", window.creator_followers.text())
            first_page = [first, *(replace(first, bvid=f"BV{index}") for index in range(3, 32))]
            catalog.signals.succeeded.emit(api.SearchResults(first_page, has_more=True, total=41))
            window.creator_results.doItemsLayout()
            self.app.processEvents()
            self.assertIn(id(window.creator_results.item(0)), window.search_result_containers)
            controls = [button.text() for button in window.creator_tab.findChildren(QPushButton)]
            self.assertNotIn("返回", controls)
            self.assertNotIn("刷新", controls)
            self.assertNotIn("加载更多", controls)
            scrollbar = window.creator_results.verticalScrollBar()
            self.assertGreater(scrollbar.maximum(), window.creator_results.viewport().height())
            start_count = start.call_count
            scrollbar.setValue(2)
            self.assertEqual(start.call_count, start_count)
            scrollbar.setValue(scrollbar.maximum() - window.creator_results.viewport().height() // 4)
            next_page = start.call_args.args[0]
            self.assertEqual(next_page.args[:3], (42, 2, "pubdate"))
            self.assertEqual(start.call_count, start_count + 1)
            window.creator_results.scrolled_beyond_bottom.emit()
            self.assertEqual(start.call_count, start_count + 1)
            next_page.signals.succeeded.emit(api.SearchResults([first, second], has_more=False))
            self.assertEqual(window.creator_results.count(), len(first_page) + 1)
            window.creator_results.scrolled_beyond_bottom.emit()
            self.assertEqual(start.call_count, start_count + 1)

            window._set_creator_order("click")
            most_played = start.call_args.args[0]
            self.assertEqual(most_played.args[:3], (42, 1, "click"))
            most_played.signals.failed.emit(api.SEARCH_BLOCKED_MESSAGE)
            self.assertTrue(window._creator_retry_timer.isActive())
            window._creator_retry_timer.setInterval(1)
            QTest.qWait(25)
            restricted_retry = start.call_args.args[0]
            self.assertIsNot(restricted_retry, most_played)
            self.assertEqual(restricted_retry.args, most_played.args)
            restricted_retry.signals.failed.emit(api.SEARCH_BLOCKED_MESSAGE)
            self.assertFalse(window._creator_retry_timer.isActive())
            self.assertIn('href="retry"', window.creator_status.text())
            self.assertEqual(window.creator_results.item(0).data(Qt.ItemDataRole.UserRole), first)
            self.assertTrue(window.creator_public_search.isVisible())
            window.creator_public_search.click()
            public_search = start.call_args.args[0]
            self.assertIs(public_search.function, api.search_creator_public_videos)
            public_search.signals.succeeded.emit(api.SearchResults([second], has_more=False))
            self.assertEqual(window.creator_results.item(0).data(Qt.ItemDataRole.UserRole), second)
            self.assertIn("公开视频搜索", window.creator_status.text())

    def test_creator_video_rows_show_publication_date_in_both_skins(self):
        window = self.window
        timestamp = int(datetime(2025, 6, 11, 17, tzinfo=timezone.utc).timestamp())
        dated = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42, published_at=timestamp)
        undated = replace(dated, bvid="BV2", published_at=None)
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(dated)
            start.call_args_list[0].args[0].signals.succeeded.emit(
                api.SearchResults([dated, undated], has_more=False)
            )
            row = window.creator_results.itemWidget(window.creator_results.item(0))
            date = row.findChild(QLabel, "videoPublishedDate")
            self.assertEqual(date.toolTip(), "发布于 2025-06-12")
            for skin in ("default", "excel"):
                window._set_skin(skin)
                self.app.processEvents()
                self.assertTrue(date.isVisible(), skin)
            row_without_date = window.creator_results.itemWidget(window.creator_results.item(1))
            self.assertIsNone(row_without_date.findChild(QLabel, "videoPublishedDate"))

    def test_guest_creator_page_starts_with_public_videos(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(track)
            public_search = start.call_args_list[0].args[0]
            self.assertIs(public_search.function, api.search_creator_public_videos)
            public_search.signals.succeeded.emit(api.SearchResults([track], has_more=True))
            self.assertEqual(window.creator_results.count(), 1)
            self.assertIn("公开视频搜索", window.creator_status.text())
            self.assertEqual(window.creator_public_search.text(), "查看全部投稿")

    def test_creator_subscription_is_persisted_listed_and_can_be_removed(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        window.show()
        with patch.object(window, "_start_worker"):
            for skin in ("default", "excel"):
                window._set_skin(skin)
                self.app.processEvents()
                nav = window.subscriptions_nav_button
                self.assertLess(window.search_nav_button.y(), nav.y())
                self.assertLess(nav.y(), window.sidebar_history_button.y())
                self.assertEqual(nav.icon().isNull(), skin == "excel")
                window._open_video_uploader(track)
                button = window.creator_subscribe_button
                self.assertEqual(button.text(), "订阅")
                self.app.processEvents()
                self.assertEqual(button.size(), window.creator_order.size())
                button.click()
                self.assertEqual(button.text(), "已订阅")
                self.app.processEvents()
                self.assertEqual(button.size(), window.creator_order.size())
                self.assertTrue(button.isChecked())
                self.assertFalse(button.icon().isNull())
                window._creator_profile_loaded(42, ("Updated Author", "", None))
                stored = [CreatorSubscription(42, "Updated Author")]
                self.assertEqual(LibraryStore(window.store.path).list_creator_subscriptions(), stored)
                other = CreatorSubscription(97, "Another Author")
                window.store.set_creator_subscription(other, True)

                nav.click()
                self.assertIs(window.page_stack.currentWidget(), window.subscriptions_tab)
                self.assertEqual(window.subscription_list.count(), 2)
                item = window._subscription_rows[42]
                row = window.subscription_list.itemWidget(item)
                self.assertEqual(row.findChild(QLabel, "subscriptionName").text(), "Updated Author")
                window.subscription_list.itemClicked.emit(item)
                self.assertIs(window.page_stack.currentWidget(), window.creator_tab)
                self.assertEqual(window.creator_name.text(), "Updated Author")
                self.assertTrue(button.isChecked())
                button.click()
                self.assertFalse(button.isChecked())
                self.assertEqual(button.text(), "订阅")
                nav.click()
                self.assertEqual(window.subscription_list.count(), 1)
                self.assertEqual(LibraryStore(window.store.path).list_creator_subscriptions(), [other])
                window.store.set_creator_subscription(other, False)
                nav.click()
                self.assertEqual(window.subscription_list.count(), 0)
                self.assertTrue(window.subscriptions_empty.isVisible())
                self.assertEqual(LibraryStore(window.store.path).list_creator_subscriptions(), [])

    def test_subscription_rows_complete_existing_author_metadata(self):
        window = self.window
        publisher = CreatorSubscription(42, "Saved Author")
        window.store.set_creator_subscription(publisher, True)
        window.show()
        with patch.object(window, "_start_worker") as start:
            window.subscriptions_nav_button.click()
            profile_job = start.call_args.args[0]
            self.assertIs(profile_job.function, api.fetch_creator_profile)
            url = "https://i.example.test/avatar.png"
            profile_job.signals.succeeded.emit(("Author name", url, 1234))
            profile_job.signals.finished.emit(profile_job)
            avatar_job = start.call_args.args[0]
            self.assertIs(avatar_job.function, api.fetch_account_avatar)
            image = QPixmap(40, 40)
            image.fill(QColor("red"))
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            avatar_job.signals.succeeded.emit(bytes(buffer.data()))
            avatar_job.signals.finished.emit(avatar_job)
            item = window.subscription_list.item(0)
            row = window.subscription_list.itemWidget(item)
            self.assertEqual(row.findChild(QLabel, "subscriptionName").text(), "Author name")
            self.assertEqual(row.findChild(QLabel, "mutedText").text(), "1,234 粉丝")
            self.assertFalse(row.findChild(QLabel, "subscriptionAvatar").pixmap().isNull())
            self.assertEqual(LibraryStore(window.store.path).list_creator_subscriptions(), [
                CreatorSubscription(42, "Author name", url, 1234),
            ])
            attempts = start.call_count
            window._refresh_subscriptions()
            self.assertEqual(start.call_count, attempts)
            self.app.processEvents()
            item = window.subscription_list.item(0)
            QTest.mouseClick(window.subscription_list.viewport(), Qt.MouseButton.LeftButton,
                             pos=window.subscription_list.visualItemRect(item).center())
            self.assertIs(window.page_stack.currentWidget(), window.creator_tab)

    def test_subscription_badges_update_and_clear_individually_after_viewing(self):
        window = self.window
        creators = (CreatorSubscription(42, "First"), CreatorSubscription(97, "Second"))
        for creator in creators:
            window.store.set_creator_subscription(creator, True)
        since = {uploader_id: cutoff for uploader_id, _, cutoff in window.store.subscription_update_targets()}
        video = Track("BVnew", "New video", "First", "03:00", "", "", published_at=since[42] + 1)

        def badge_for(uploader_id):
            row = window.subscription_list.itemWidget(window._subscription_rows[uploader_id])
            return row.findChild(QLabel, "subscriptionUpdateBadge")

        with patch.object(window, "_start_worker") as start:
            window.show()
            window._check_subscription_updates()
            worker = start.call_args.args[0]
            self.assertIs(worker.function, api.check_creator_updates)
            with patch.object(api, "fetch_creator_videos", side_effect=[
                api.SearchResults([video, replace(video, bvid="BVsecond")], has_more=False),
                api.SearchResults([replace(video, published_at=since[97] + 1)], has_more=False),
            ]):
                worker.run()
            self.app.processEvents()
            self.assertEqual(window.subscriptions_nav_badge.text(), "3")
            self.assertEqual(LibraryStore(window.store.path).subscription_update_counts(), {42: 2, 97: 1})
            window.subscriptions_nav_button.click()
            self.assertEqual(badge_for(42).text(), "2")
            self.assertEqual(badge_for(97).text(), "1")
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for theme, fill in (("light", "#dc333e"), ("dark", "#c75514")):
                    window._set_theme(theme)
                    self.app.processEvents()
                    badge = badge_for(42)
                    for widget in (badge, window.subscriptions_nav_badge):
                        self.assertTrue(widget.isVisible())
                        self.assertEqual(widget.width(), widget.height())
                        image = widget.grab().toImage()
                        self.assertEqual(image.pixelColor(image.width() // 2, 4).name(), fill)

            with patch("echoplay.ui.main_window.time", return_value=since[42] + 60):
                window._open_subscribed_creator(window._subscription_rows[42])
            self.assertEqual(window.subscriptions_nav_badge.text(), "3")
            window._creator_videos_loaded(window._creator_generation, 1, api.SearchResults([video], has_more=False))
            self.assertFalse(window.store.set_subscription_update_count(42, since[42], 2))
            self.assertEqual(window.subscriptions_nav_badge.text(), "1")
            window.subscriptions_nav_button.click()
            self.assertTrue(badge_for(42).isHidden())
            self.assertEqual(badge_for(97).text(), "1")

    def test_subscription_rows_drop_native_focus_outline_and_keep_keyboard_navigation(self):
        window = self.window
        window.store.set_creator_subscription(CreatorSubscription(42, "First"), True)
        window.store.set_creator_subscription(CreatorSubscription(97, "Second"), True)
        window.show()
        window.activateWindow()
        with patch.object(window, "_start_worker"):
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    window.subscriptions_nav_button.click()
                    listing = window.subscription_list
                    QTest.mouseMove(window.subscriptions_nav_button)
                    listing.setFocus(Qt.FocusReason.TabFocusReason)
                    listing.setCurrentRow(0)
                    QTest.keyClick(listing, Qt.Key.Key_Down)
                    self.app.processEvents()
                    self.assertTrue(listing.hasFocus())
                    self.assertEqual(listing.currentRow(), 1)

                    rect = listing.visualItemRect(listing.currentItem())
                    focused = listing.viewport().grab().toImage()
                    ratio = focused.devicePixelRatio()
                    x = round(rect.width() * ratio * 0.7)
                    top = round(rect.top() * ratio)
                    bottom = round((rect.bottom() + 1) * ratio)
                    center = (top + bottom) // 2
                    self.assertTrue(all(
                        focused.pixelColor(x, y) == focused.pixelColor(x, center)
                        for y in range(top, bottom - 2)
                    ), (skin, theme))

                    window.subscriptions_nav_button.setFocus()
                    self.app.processEvents()
                    blurred = listing.viewport().grab().toImage()
                    self.assertNotEqual(focused.pixelColor(x, center), blurred.pixelColor(x, center))
                    listing.setFocus(Qt.FocusReason.TabFocusReason)
                    QTest.keyClick(listing, Qt.Key.Key_Return)
                    self.assertIs(window.page_stack.currentWidget(), window.creator_tab)

    def test_subscription_hover_clears_over_empty_space_and_outside_list(self):
        window = self.window
        window.store.set_creator_subscription(CreatorSubscription(42, "Author"), True)
        window.show()
        window.activateWindow()
        with patch.object(window, "_start_worker"):
            window.subscriptions_nav_button.click()
            listing = window.subscription_list
            viewport = listing.viewport()
            QTest.mouseMove(window.subscriptions_nav_button)
            listing.setFocus(Qt.FocusReason.MouseFocusReason)
            listing.setCurrentRow(0)
            self.app.processEvents()

            rect = listing.visualItemRect(listing.currentItem())
            point = QPoint(rect.x() + rect.width() * 7 // 10, rect.center().y())
            blank = QPoint(point.x(), rect.bottom() + 20)

            def row_color():
                self.app.processEvents()
                image = viewport.grab().toImage()
                ratio = image.devicePixelRatio()
                return image.pixelColor(round(point.x() * ratio), round(point.y() * ratio))

            resting = row_color()

            def hover_at(position, old_position):
                self.app.sendEvent(viewport, QHoverEvent(
                    QEvent.Type.HoverMove, QPointF(position), QPointF(viewport.mapToGlobal(position)),
                    QPointF(old_position),
                ))

            for leave_list in (False, True):
                global_point = QPointF(viewport.mapToGlobal(point))
                self.app.sendEvent(viewport, QEnterEvent(QPointF(point), QPointF(point), global_point))
                QTest.mouseMove(viewport, point)
                hover_at(point, QPoint(-1, -1))
                self.assertNotEqual(row_color(), resting)
                if leave_list:
                    QTest.mouseMove(window.subscriptions_nav_button)
                    self.app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
                else:
                    QTest.mouseMove(viewport, blank)
                    hover_at(blank, point)
                self.assertEqual(row_color(), resting)
                self.assertTrue(listing.hasFocus())
                self.assertEqual(listing.currentRow(), 0)
                self.assertTrue(listing.currentItem().isSelected())

    def test_subscription_context_menu_unsubscribes_only_the_clicked_creator(self):
        window = self.window
        target = CreatorSubscription(42, "Author")
        other = CreatorSubscription(97, "Other")
        window.store.set_creator_subscription(target, True)
        window.store.set_creator_subscription(other, True)
        window.show()
        with patch.object(window, "_start_worker"):
            window._open_creator_profile(target)
            self.assertTrue(window.creator_subscribe_button.isChecked())
            window.subscriptions_nav_button.click()
            self.app.processEvents()
            listing = window.subscription_list
            viewport = listing.viewport()
            listing.setCurrentItem(window._subscription_rows[other.uploader_id])
            point = listing.visualItemRect(window._subscription_rows[target.uploader_id]).center()

            def right_click_at(position):
                event = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse, position, viewport.mapToGlobal(position),
                )
                self.app.sendEvent(viewport, event)

            menus = []
            choose_unsubscribe = False

            class TestMenu(QMenu):
                def exec(self, position):
                    menus.append(([action.text() for action in self.actions()], position))
                    return self.actions()[0] if choose_unsubscribe else None

            with patch("echoplay.ui.main_window.QMenu", TestMenu):
                blank = QPoint(point.x(), listing.visualItemRect(listing.item(1)).bottom() + 20)
                right_click_at(blank)
                self.assertEqual(menus, [])
                right_click_at(point)
                self.assertEqual(menus, [(["取消订阅"], viewport.mapToGlobal(point))])
                self.assertEqual(listing.count(), 2)
                choose_unsubscribe = True
                right_click_at(point)
            self.assertIs(window.page_stack.currentWidget(), window.subscriptions_tab)
            self.assertEqual(listing.count(), 1)
            self.assertEqual(listing.item(0).data(Qt.ItemDataRole.UserRole), other)
            self.assertFalse(window.creator_subscribe_button.isChecked())
            self.assertEqual(LibraryStore(window.store.path).list_creator_subscriptions(), [other])

    def test_context_menus_keep_the_clicked_row_highlight_until_closed(self):
        window = self.window
        tracks = [
            Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42),
            Track("BV2", "Second", "Other", "04:00", "", "", uploader_id=97),
        ]
        for track in tracks:
            window.store.add(track)
            window.store.record_playback(track)
            window.store.set_creator_subscription(CreatorSubscription(track.uploader_id, track.author), True)
        window.show()
        window.activateWindow()
        app = self.app

        with patch.object(window, "_start_worker"):
            window._append_search_results(tracks, 0)
            window.show_playback_history()
            window.subscriptions_nav_button.click()
            window.refresh_library()
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    for page, listing in (
                        (window.search_tab, window.results),
                        (window.subscriptions_tab, window.subscription_list),
                        (window.history_tab, window.history_results),
                        (window.library_tab, window.library_items),
                    ):
                        with self.subTest(skin=skin, theme=theme, page=listing.objectName()):
                            window.page_stack.setCurrentWidget(page)
                            QTest.mouseMove(window.subscriptions_nav_button)
                            app.processEvents()
                            viewport = listing.viewport()
                            points = []
                            for index in (0, 1):
                                rect = listing.visualItemRect(listing.item(index))
                                points.append(QPoint(rect.width() * 7 // 10, rect.center().y()))

                            def row_colors():
                                app.processEvents()
                                image = viewport.grab().toImage()
                                scale = image.devicePixelRatio()
                                return tuple(image.pixelColor(round(p.x() * scale), round(p.y() * scale))
                                             for p in points)

                            resting = row_colors()
                            menu_open_colors = []

                            class TestMenu(QMenu):
                                def exec(self, _position):
                                    app.sendEvent(viewport, QEvent(QEvent.Type.Leave))
                                    menu_open_colors.append(row_colors())
                                    return None

                            sender = viewport.childAt(points[0]) or viewport
                            global_point = viewport.mapToGlobal(points[0])
                            event = QContextMenuEvent(
                                QContextMenuEvent.Reason.Mouse, sender.mapFromGlobal(global_point), global_point,
                            )
                            with patch("echoplay.ui.main_window.QMenu", TestMenu):
                                app.sendEvent(sender, event)
                            self.assertEqual(len(menu_open_colors), 1)
                            self.assertNotEqual(menu_open_colors[0][0], resting[0])
                            self.assertEqual(menu_open_colors[0][1], resting[1])
                            self.assertEqual(row_colors(), resting)

    def test_legacy_subscription_schema_keeps_existing_creators(self):
        path = Path(self.directory.name) / "legacy-subscriptions.db"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE creator_subscriptions (uploader_id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            connection.execute("INSERT INTO creator_subscriptions (uploader_id, name) VALUES (42, 'Saved')")
        store = LibraryStore(path)
        self.assertEqual(store.list_creator_subscriptions(), [CreatorSubscription(42, "Saved")])
        store.update_creator_subscription(CreatorSubscription(42, "Saved", "", 0))
        self.assertEqual(LibraryStore(path).list_creator_subscriptions(), [CreatorSubscription(42, "Saved", "", 0)])

    def test_search_boxes_draw_one_even_outline_in_default_skin(self):
        window = self.window
        window._set_skin("default")
        window.resize(1000, 680)
        window.show()
        window.activateWindow()
        for theme in ("light", "dark"):
            window._set_theme(theme)
            colors = window._theme_colors()
            for page, field in (
                (window.library_tab, window.library_filter), (window.search_tab, window.search_input),
                (window.history_tab, window.history_search_input), (window.creator_tab, window.creator_search_input),
            ):
                window.page_stack.setCurrentWidget(page)
                field.setFocus()
                self.app.processEvents()
                self.assertTrue(field.hasFocus(), field.objectName())
                for expected in (colors["accent"], colors["border"]):
                    image = field.grab().toImage()
                    x, y = image.width() // 2, image.height() // 2
                    stroke = max(1, round(image.devicePixelRatio()))
                    for px, py, dx, dy in ((x, 0, 0, 1), (x, image.height() - 1, 0, -1),
                                           (0, y, 1, 0), (image.width() - 1, y, -1, 0)):
                        edge = [image.pixelColor(px + i * dx, py + i * dy).name()
                                for i in range(stroke + 1)]
                        self.assertEqual(edge, [expected] * stroke + [colors["panel"]], field.objectName())
                    field.clearFocus()
                    self.app.processEvents()

    def test_creator_search_resets_pagination_and_restores_list_when_cleared(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        matched = replace(track, bvid="BV2", title="Taylor Swift")
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(track)
            initial = start.call_args_list[0].args[0]
            initial.signals.succeeded.emit(api.SearchResults([track], has_more=True))
            window.creator_results.scrolled_beyond_bottom.emit()
            stale = start.call_args.args[0]
            window.creator_search_input.setText("  Taylor Swift  ")
            QTest.keyClick(window.creator_search_input, Qt.Key.Key_Return)
            search = start.call_args.args[0]
            self.assertEqual(search.args, (42, "Author", 1))
            self.assertEqual(search.kwargs, {"keyword": "Taylor Swift"})
            stale.signals.succeeded.emit(api.SearchResults([track], has_more=False))
            self.assertEqual(window.creator_results.count(), 0)
            search.signals.succeeded.emit(api.SearchResults([matched], has_more=True))
            self.assertEqual(window.creator_results.item(0).data(Qt.ItemDataRole.UserRole), matched)
            window.creator_results.scrolled_beyond_bottom.emit()
            next_page = start.call_args.args[0]
            self.assertEqual(next_page.args, (42, "Author", 2))
            self.assertEqual(next_page.kwargs, search.kwargs)
            window.creator_search_input.clear()
            restored = start.call_args.args[0]
            self.assertEqual(restored.args, (42, "Author", 1))
            self.assertEqual(restored.kwargs, {})

    def test_creator_retries_failed_page_once_and_preserves_existing_results(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(track)
            first = start.call_args_list[0].args[0]
            first.signals.succeeded.emit(api.SearchResults([track], has_more=True))
            window.creator_results.scrolled_beyond_bottom.emit()
            second = start.call_args.args[0]
            self.assertEqual(second.args, (42, "Author", 2))
            second.signals.failed.emit("临时网络错误")
            self.assertTrue(window._creator_retry_timer.isActive())
            self.assertEqual(window._creator_retry_timer.interval(), 800)
            self.assertIn("自动重试", window.creator_status.text())
            self.assertEqual(window.creator_results.count(), 1)
            attempts = start.call_count
            window.creator_results.scrolled_beyond_bottom.emit()
            self.assertEqual(start.call_count, attempts)
            window._creator_retry_timer.setInterval(1)
            QTest.qWait(25)
            self.assertEqual(start.call_count, attempts + 1)
            retry = start.call_args.args[0]
            self.assertEqual(retry.args, second.args)
            retry.signals.failed.emit("网络仍未恢复")
            self.assertFalse(window._creator_retry_timer.isActive())
            self.assertIn('href="retry"', window.creator_status.text())
            self.assertEqual(window.creator_results.item(0).data(Qt.ItemDataRole.UserRole), track)

    def test_creator_does_not_retry_after_leaving_profile(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        window.show()
        with patch.object(window, "_start_worker") as start:
            window._open_video_uploader(track)
            first = start.call_args_list[0].args[0]
            first.signals.failed.emit("临时网络错误")
            window._creator_retry_timer.setInterval(1)
            window.page_stack.setCurrentWidget(window.search_tab)
            QTest.qWait(25)
            self.assertFalse(window._creator_retry_timer.isActive())
            self.assertEqual(start.call_count, 2)

    def test_creator_verification_and_rate_limit_wait_longer_before_retry(self):
        window = self.window
        track = Track("BV1", "First", "Author", "03:00", "", "", uploader_id=42)
        window.show()
        for message in (api.SEARCH_VERIFICATION_MESSAGE, api.SEARCH_RATE_LIMIT_MESSAGE):
            with self.subTest(message=message), patch.object(window, "_start_worker") as start:
                window.page_stack.setCurrentWidget(window.search_tab)
                window._open_video_uploader(track)
                first = start.call_args_list[0].args[0]
                first.signals.failed.emit(message)
                self.assertEqual(window._creator_retry_timer.interval(), 1000)
                self.assertIn("1 秒后自动重试", window.creator_status.text())
                QTest.qWait(25)
                self.assertEqual(start.call_count, 2)
                window._creator_retry_timer.setInterval(1)
                QTest.qWait(25)
                self.assertEqual(start.call_count, 3)
                retry = start.call_args.args[0]
                self.assertEqual(retry.args, first.args)
                retry.signals.failed.emit(message)
                self.assertFalse(window._creator_retry_timer.isActive())
                self.assertIn('href="retry"', window.creator_status.text())

    def test_suggestions_ignore_stale_response_and_submit_selected_text(self):
        window = self.window
        window.search_nav_button.click()
        window.show()
        window.search_input.setFocus()
        self.app.processEvents()
        with patch.object(window, "_start_worker") as start:
            window.search_input.setText("old")
            window._suggestion_timer.stop()
            window._request_search_suggestions()
            old = start.call_args.args[0]
            window.search_input.setText("new")
            window._suggestion_timer.stop()
            window._request_search_suggestions()
            start.assert_called_once()
            old.signals.succeeded.emit(["stale"])
            self.assertFalse(window._suggestion_popup.isVisible())
            old.signals.finished.emit(old)
            current = start.call_args.args[0]
            self.assertEqual(current.args, ("new",))
            current.signals.succeeded.emit(["new song"])
            self.assertTrue(window._suggestion_popup.isVisible())
            QTest.keyClick(window.search_input, Qt.Key.Key_Down)
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            submitted = start.call_args.args[0]
            self.assertIs(submitted.function, api.search_videos)
            self.assertEqual(submitted.args, ("new song",))
            self.assertFalse(window._suggestion_popup.isVisible())

    def test_empty_search_page_with_more_results_can_continue(self):
        window = self.window
        window.search_input.setText("music")
        with patch.object(window, "_start_worker") as start, patch.object(QMessageBox, "information") as info:
            window.search()
            start.call_args.args[0].signals.succeeded.emit(api.SearchResults([], has_more=True, total=31))
            self.assertIn("约 31 条", window.search_status.text())
            window._activate_search_status_link("load-search-page")
            self.assertEqual(start.call_args.args[0].kwargs, {"page": 2})
            info.assert_not_called()

    def test_pending_search_disables_button_and_return_in_each_theme(self):
        window = self.window
        window.page_stack.setCurrentWidget(window.search_tab)
        window.show()
        window.search_input.setText("音乐")
        with patch.object(window, "_start_worker") as start, patch.object(QMessageBox, "information"):
            for skin in ("default", "excel"):
                window._set_skin(skin)
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    self.app.processEvents()
                    start.reset_mock()
                    QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
                    start.assert_called_once()
                    self.assertFalse(window.search_button.isEnabled())
                    image = window.search_button.grab().toImage()
                    self.assertEqual(image.pixelColor(5, image.height() // 2),
                                     QColor(window._theme_colors()["border"]))
                    QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
                    QTest.keyClick(window.search_input, Qt.Key.Key_Return)
                    QTest.keyClick(window.search_input, Qt.Key.Key_Enter)
                    start.assert_called_once()
                    start.call_args.args[0].signals.succeeded.emit([])
                    self.assertTrue(window.search_button.isEnabled())

    def test_viewing_playback_history_keeps_search_locked_until_request_finishes(self):
        window = self.window
        window.search_input.setText("first query")
        with patch.object(window, "_start_worker") as start, \
                patch("echoplay.ui.main_window.QMessageBox.warning") as warning:
            window.search()
            first = start.call_args.args[0]
            first_generation = window.search_generation
            window.show_playback_history()
            window.search_input.setText("第二次搜索")
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            start.assert_called_once()
            self.assertFalse(window.search_button.isEnabled())

            first.signals.succeeded.emit([Track("BV1", "Song", "Artist", "03:00", "", "")])
            self.assertTrue(window.search_button.isEnabled())
            self.assertEqual(window.search_generation, first_generation)
            self.assertIn("1 条结果", window.search_status.text())
            self.assertIn("暂无浏览记录", window.history_status.text())
            self.assertIs(window.page_stack.currentWidget(), window.history_tab)
            window.search_nav_button.click()
            self.assertEqual(window.search_input.text(), "")
            window.search_input.setText("第二次搜索")
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            self.assertEqual(start.call_count, 2)
            window._search_page_succeeded([], 1, first_generation, "firstquery")
            self.assertFalse(window.search_button.isEnabled())
            start.call_args.args[0].signals.failed.emit("network error")
            self.assertTrue(window.search_button.isEnabled())
            warning.assert_not_called()
            self.assertIn("network error", window.search_status.text())

    def test_search_verification_on_first_page_allows_manual_retry(self):
        window = self.window
        window.search_input.setText("taylor swift")

        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "exec") as modal, \
                patch.object(QMessageBox, "information") as no_results, \
                patch("echoplay.ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url:
            window.search_button.click()
            start.call_args.args[0].signals.succeeded.emit([])
            window.search_input.setText("different input")
            start.call_args.args[0].signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            self.assertEqual(start.call_count, 2)
            no_results.assert_not_called()
            modal.assert_not_called()
            open_url.assert_not_called()
            window.search_status.linkActivated.emit("bilibili-search")
            open_url.assert_called_once()
            opened_url = urlsplit(open_url.call_args.args[0].toEncoded().data().decode("ascii"))
            self.assertEqual((opened_url.scheme, opened_url.netloc, opened_url.path),
                             ("https", "search.bilibili.com", "/all"))
            self.assertEqual(parse_qs(opened_url.query), {"keyword": ["taylor swift"]})
            self.assertFalse(window.search_status.isHidden())
            self.assertIn("重新尝试", window.search_status.text())
            self.assertTrue(window.search_button.isEnabled())
            self.assertEqual(window.search_history_model.stringList(), ["taylor swift"])

            window.search_input.setText("taylor swift")
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            retry = start.call_args.args[0]
            self.assertEqual((retry.args, retry.kwargs), (("taylorswift",), {"page": 1}))
            self.assertEqual(start.call_count, 3)
            retry.signals.succeeded.emit([])
            self.assertEqual(start.call_count, 4)
            self.assertEqual(start.call_args.args[0].args, ("TAYLOR SWIFT",))
            start.call_args.args[0].signals.succeeded.emit([])
            self.assertEqual(start.call_args.args[0].args, ("TAYLORSWIFT",))
            start.call_args.args[0].signals.succeeded.emit([])
            self.assertEqual(start.call_count, 5)
            self.assertIn("找到 0 条结果", window.search_status.text())
            no_results.assert_not_called()
            self.assertEqual(window.store.list_search_history(), ["taylor swift"])

    def test_keyword_normalization_order_and_original_search_history(self):
        window = self.window
        original = "taYlor\u3000Swift"
        window.search_input.setText(original)
        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "information") as no_results:
            window.search()
            for index, keyword in enumerate((original, "taYlorSwift", "TAYLOR\u3000SWIFT", "TAYLORSWIFT"), 1):
                self.assertEqual(start.call_count, index)
                worker = start.call_args.args[0]
                self.assertEqual((worker.args, worker.kwargs), ((keyword,), {"page": 1}))
                self.assertFalse(window.search_button.isEnabled())
                no_results.assert_not_called()
                worker.signals.succeeded.emit([])
            no_results.assert_not_called()
            self.assertIn("找到 0 条结果", window.search_status.text())
            self.assertEqual(start.call_count, 4)
            self.assertTrue(window.search_button.isEnabled())
            self.assertEqual(window.search_input.text(), original)
            self.assertEqual(window.search_history_model.stringList(), [original])
            self.assertEqual(window.store.list_search_history(), [original])

    def test_keyword_search_advances_on_interruption_and_displays_first_match(self):
        window = self.window
        window.search_input.setText("taylor swift")
        track = Track("BV1", "Song", "Artist", "03:00", "", "")
        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "information") as no_results, \
                patch.object(QMessageBox, "warning") as warning:
            window.search()
            first = start.call_args.args[0]
            self.assertEqual(first.args, ("taylor swift",))
            first.signals.failed.emit("HTTPS connection interrupted")
            self.assertFalse(window.search_button.isEnabled())
            second = start.call_args.args[0]
            self.assertEqual((second.args, second.kwargs), (("taylorswift",), {"page": 1}))
            second.signals.succeeded.emit([track])
            self.assertEqual(start.call_count, 2)
            self.assertTrue(window.search_button.isEnabled())
            self.assertEqual(window.search_result_bvids, {track.bvid})
            self.assertEqual(window.search_history_model.stringList(), ["taylor swift"])
            no_results.assert_not_called()
            warning.assert_not_called()

    def test_keyword_search_shows_one_failure_after_all_attempts_finish(self):
        window = self.window
        window.search_input.setText("taylor swift")
        for errors in (("network error",) * 4, (None, "network error", None, None)):
            with self.subTest(errors=errors), patch.object(window, "_start_worker") as start, \
                    patch.object(QMessageBox, "information") as no_results, \
                    patch.object(QMessageBox, "warning") as warning:
                window.search()
                for index, (keyword, error) in enumerate(zip(
                    ("taylor swift", "taylorswift", "TAYLOR SWIFT", "TAYLORSWIFT"), errors,
                ), 1):
                    self.assertEqual(start.call_count, index)
                    worker = start.call_args.args[0]
                    self.assertEqual((worker.args, worker.kwargs), ((keyword,), {"page": 1}))
                    warning.assert_not_called()
                    if error is None:
                        worker.signals.succeeded.emit([])
                    else:
                        worker.signals.failed.emit(error)
                self.assertEqual(start.call_count, 4)
                self.assertTrue(window.search_button.isEnabled())
                warning.assert_not_called()
                self.assertIn("network error", window.search_status.text())
                self.assertIn("重新尝试", window.search_status.text())
                no_results.assert_not_called()
                window.search_status.linkActivated.emit("retry-search-page")
                start.call_args.args[0].signals.succeeded.emit([Track("BV1", "Song", "Artist", "03:00", "", "")])

    def test_keyword_search_pauses_after_rate_limit(self):
        window = self.window
        window.search_input.setText("taylor swift")
        with patch.object(window, "_start_worker") as start, patch.object(QMessageBox, "warning") as warning:
            window.search()
            start.call_args.args[0].signals.failed.emit(api.SEARCH_RATE_LIMIT_MESSAGE)
            start.assert_called_once()
            warning.assert_not_called()
            self.assertIn(api.SEARCH_RATE_LIMIT_MESSAGE, window.search_status.text())
            self.assertTrue(window.search_button.isEnabled())

    def test_short_search_pages_can_load_more_at_the_bottom(self):
        window = self.window
        window.search_nav_button.click()
        window.show()
        window.search_input.setText("music")
        viewport = window.results.viewport()

        def scroll_down():
            point = viewport.rect().center()
            event = QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)), QPoint(), QPoint(0, -120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(viewport, event)

        scrollbar = window.results.verticalScrollBar()
        for count, skin in ((20, "default"), (1, "excel")):
            window._set_skin(skin)
            with self.subTest(skin=skin), patch.object(window, "_start_worker") as start:
                tracks = [Track(f"BV{index}", f"Song {index}", "Artist", "03:00", "", "")
                          for index in range(count)]
                window.search_button.click()
                start.call_args.args[0].signals.succeeded.emit([])
                first = start.call_args.args[0]
                self.assertEqual((first.args, first.kwargs), (("MUSIC",), {"page": 1}))
                first.signals.succeeded.emit(api.SearchResults([*tracks, tracks[0]], has_more=True))
                window.results.doItemsLayout()
                self.app.processEvents()
                self.assertEqual(window.results.count(), count + 1)

                if count == 1:
                    self.assertEqual(scrollbar.maximum(), 0)
                    scroll_down()
                else:
                    self.assertGreater(scrollbar.maximum(), 0)
                    scrollbar.setValue(scrollbar.maximum())
                second = start.call_args.args[0]
                self.assertEqual((second.args, second.kwargs), (("MUSIC",), {"page": 2}))
                worker_count = start.call_count
                scroll_down()
                self.assertEqual(start.call_count, worker_count)
                second.signals.succeeded.emit(api.SearchResults([tracks[0]], has_more=True))
                self.assertEqual(window.results.count(), count + 1)

                scroll_down()
                third = start.call_args.args[0]
                self.assertEqual((third.args, third.kwargs), (("MUSIC",), {"page": 3}))
                third.signals.succeeded.emit(api.SearchResults([replace(tracks[0], bvid="BVnew")], has_more=False))
                self.assertIn("BVnew", window.search_result_bvids)
                worker_count = start.call_count
                scrollbar.setValue(scrollbar.maximum())
                scroll_down()
                self.assertEqual(start.call_count, worker_count)

    def test_pagination_verification_waits_for_manual_retry_with_the_winning_keyword(self):
        window = self.window
        window._set_skin("excel")
        window.search_nav_button.click()
        window.show()
        window.search_input.setText("taylor swift")
        tracks = [Track(f"BV{index}", f"Song {index}", "Artist", "03:00", "", "")
                  for index in range(30)]
        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "exec") as modal:
            window.search_button.click()
            start.call_args.args[0].signals.succeeded.emit([])
            start.call_args.args[0].signals.succeeded.emit([])
            start.call_args.args[0].signals.succeeded.emit([])
            start.call_args.args[0].signals.succeeded.emit(tracks)
            window.results.doItemsLayout()
            self.app.processEvents()
            scrollbar = window.results.verticalScrollBar()
            self.assertGreater(scrollbar.maximum(), 0)
            scrollbar.setValue(scrollbar.maximum())
            page_two = start.call_args.args[0]
            self.assertEqual((page_two.args, page_two.kwargs), (("TAYLORSWIFT",), {"page": 2}))
            page_two.signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            existing_rows = window.results.count()
            worker_count = start.call_count
            scrollbar.setValue(0)
            scrollbar.setValue(scrollbar.maximum())
            self.assertEqual(start.call_count, worker_count)
            modal.assert_not_called()
            QTest.qWait(1600)
            self.assertEqual(start.call_count, worker_count)

            window._set_skin("default")
            window._set_skin("excel")
            self.assertTrue(window.search_status.isVisible())
            self.assertIn("重试本页", window.search_status.text())
            with patch("echoplay.ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url:
                window.search_status.linkActivated.emit("bilibili-search")
                opened_url = urlsplit(open_url.call_args.args[0].toEncoded().data().decode("ascii"))
                self.assertEqual(parse_qs(opened_url.query), {"keyword": ["TAYLORSWIFT"]})
            window.search_status.linkActivated.emit("retry-search-page")
            self.assertEqual(start.call_count, worker_count + 1)
            retry = start.call_args.args[0]
            self.assertEqual((retry.args, retry.kwargs), (("TAYLORSWIFT",), {"page": 2}))
            self.assertEqual(window.results.count(), existing_rows)
            retry.signals.succeeded.emit([replace(tracks[0], bvid="BVnew")])
            self.assertIn("BVnew", window.search_result_bvids)
            self.assertTrue(window.search_status.isHidden())
            self.assertEqual(window.store.list_search_history(), ["taylor swift"])
            window._load_next_search_page()
            third = start.call_args.args[0]
            self.assertEqual((third.args, third.kwargs), (("TAYLORSWIFT",), {"page": 3}))

    def test_new_keyword_replaces_the_paused_pagination(self):
        window = self.window
        track = Track("BV1", "Song", "Artist", "03:00", "", "")
        with patch.object(window, "_start_worker") as start:
            window.search_input.setText("first query")
            window.search()
            start.call_args.args[0].signals.succeeded.emit(api.SearchResults([track], has_more=True))
            window._load_next_search_page()
            start.call_args.args[0].signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            self.assertEqual(window._search_manual_retry_page, 2)

            window.search_input.setText("new query")
            window.search()
            self.assertIsNone(window._search_manual_retry_page)
            worker = start.call_args.args[0]
            self.assertEqual((worker.args, worker.kwargs), (("new query",), {"page": 1}))
            self.assertEqual(window.results.count(), 0)

    def test_background_page_prefetch_loads_only_visible_rows_with_bounded_concurrency(self):
        window = self.window
        window.show()
        window.settings_nav_button.click()
        tracks = [Track(f"BV{index}", f"Song {index}", "Artist", "03:00", "", "")
                  for index in range(30)]
        with patch.object(window, "_start_worker") as start:
            window._append_search_results(tracks, 0)
            window._prefetch_search_result_pages()
            start.assert_not_called()

            window.page_stack.setCurrentWidget(window.search_tab)
            window.results.doItemsLayout()
            self.app.processEvents()
            window._prefetch_search_result_pages()
            self.assertEqual(start.call_count, 2)
            first = start.call_args_list[0].args[0]
            self.assertIs(first.function, api.fetch_video_pages)
            self.assertEqual(first.args, (tracks[0],))
            self.assertEqual(start.call_args_list[1].args[0].args, (tracks[1],))
            window._prefetch_search_result_pages()
            self.assertEqual(start.call_count, 2)

            loaded = Mock()
            window._request_video_pages(tracks[0], loaded, Mock())
            self.assertEqual(start.call_count, 2)
            first.signals.succeeded.emit([tracks[0]])
            self.app.processEvents()
            loaded.assert_called_once_with([tracks[0]])
            item = window.results.item(len(tracks) - 1)
            window.results.scrollToBottom()
            self.app.processEvents()
            self.assertTrue(window.results.viewport().rect().intersects(window.results.visualItemRect(item)))
            window._prefetch_search_result_pages()
            self.assertEqual(start.call_count, 3)
            second = start.call_args.args[0]
            second_item = next(window.results.item(index) for index, track in enumerate(tracks)
                               if track == second.args[0])
            self.assertTrue(window.results.viewport().rect().intersects(
                window.results.visualItemRect(second_item)))

    def test_search_runs_while_cover_and_metadata_queues_are_busy_and_old_queued_covers_dropped(self):
        w=self.window;release=threading.Event();cover_busy=threading.Event();meta_busy=threading.Event();searched=threading.Event()
        def cover_job(*args):cover_busy.set();release.wait(3);return None
        def metadata_job(*args):meta_busy.set();release.wait(3);return None
        def search_job(*args):searched.set();return []
        w.cover_pool.setMaxThreadCount(1);w.metadata_pool.setMaxThreadCount(1)
        with patch('echoplay.ui.main_window.fetch_cover',cover_job), \
             patch('echoplay.ui.main_window.fetch_video_pages',metadata_job), \
             patch('echoplay.ui.main_window.search_videos',search_job):
            try:
                w._start_worker(Worker(cover_job));w._start_worker(Worker(metadata_job))
                self.assertTrue(cover_busy.wait(1));self.assertTrue(meta_busy.wait(1))
                queued=Worker(cover_job);w._start_worker(queued)
                w._start_worker(Worker(search_job))
                self.assertTrue(searched.wait(1),'Search was blocked by background downloads')
                w._clear_search_results()
                self.assertNotIn(queued,w._workers)
            finally:
                release.set()
                for pool in (w.search_pool,w.cover_pool,w.metadata_pool):self.assertTrue(pool.waitForDone(2000))
                self.app.processEvents()

    def test_result_covers_follow_viewport_without_downloading_skipped_rows(self):
        window = self.window
        tracks = [Track(f"BV{i}", "Title", "Author", "3:00", f"https://cover.test/{i}", "")
                  for i in range(100)]
        with patch.object(window, "_start_worker") as start, patch(
            "echoplay.ui.main_window.cached_cover", return_value=None
        ):
            window.show()
            window.search_nav_button.click()
            window._append_search_results(tracks, 1)
            self.app.processEvents()
            listing = window.results
            self.assertIn("BV0", listing.cover_requests)
            self.assertNotIn("BV50", listing.cover_requests)
            self.assertNotIn("BV99", listing.cover_requests)
            listing.scrollToBottom()
            window._prefetch_search_result_pages()
            window._prefetch_search_result_pages()
            self.assertIn("BV99", listing.cover_requests)
            self.assertNotIn("BV50", listing.cover_requests)
            downloads = [c.args[0].args[0].bvid for c in start.call_args_list if c.args[0].function is api.fetch_cover]
            self.assertCountEqual(downloads, listing.cover_requests)

    def test_saved_ids_use_requested_videos_across_batches(self):
        store = self.window.store
        first = Track("BV0", "Song", "Artist", "3:00", "", "")
        last = replace(first, bvid="BV999")
        part = replace(first, page_number=2)
        store.add_tracks([first, part, last, replace(first, bvid="other")])
        self.assertEqual(store.saved_playlist_ids([]), set())
        self.assertEqual(store.saved_playlist_ids(f"BV{i}" for i in range(1000)),
                         {first.playlist_id, part.playlist_id, last.playlist_id})

    def test_cover_download_coalescing_all_matching_rows_and_stale_results(self):
        w=self.window
        track=Track('BV1','Song','Artist','03:00','https://cover.test/unique.png','')
        with patch.object(w,'_start_worker') as start,patch('echoplay.ui.main_window.cached_cover',return_value=None):
            w._append_search_results([track,replace(track,page_number=2)],0)
            downloads=[call.args[0] for call in start.call_args_list if call.args[0].function is api.fetch_cover]
            self.assertEqual(len(downloads),1)
            self.assertEqual(len(w.results.cover_labels['BV1']),2)
            pixmap=QPixmap(1280,720);pixmap.fill(QColor('red'))
            buffer=QBuffer();buffer.open(QIODevice.OpenModeFlag.WriteOnly);pixmap.save(buffer,'PNG')
            raw=bytes(buffer.data())
            w._cover_loaded(('BV1',raw),w.results.cover_epoch,w.results)
            for label in w.results.cover_labels['BV1']:
                self.assertFalse(label.pixmap().isNull())
                self.assertLessEqual(label.source_pixmap.width(), 104)
                self.assertLessEqual(label.source_pixmap.height(), 58)
            old_epoch=w.results.cover_epoch
            w._clear_search_results();w._append_search_results([track],0)
            label=w.results.cover_labels['BV1'][0]
            w._cover_loaded(('BV1',raw),old_epoch,w.results)
            self.assertTrue(label.pixmap().isNull())
            w._cover_loaded(('BV1',b''),w.results.cover_epoch,w.results)
            self.assertIn('\u5931\u8d25',label.text())
        w._clear_search_results()
        with (
            patch('echoplay.ui.main_window.cached_cover', return_value=raw),
            patch.object(w, '_cover_loaded', wraps=w._cover_loaded) as paint_cover,
        ):
            w._append_search_results([track, replace(track, page_number=2)], 0)
            paint_cover.assert_called_once_with((track.bvid, raw), w.results.cover_epoch, w.results)
        self.assertTrue(all(not label.pixmap().isNull() for label in w.results.cover_labels[track.bvid]))
