import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path
import ssl
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from PySide6.QtCore import QBuffer, QIODevice, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QPixmap, QColor, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from echoplay.models import Track
from echoplay.services import bilibili as api
from echoplay.ui.main_window import MainWindow
from echoplay.ui.workers import Worker
from echoplay.storage import LibraryStore


class SearchServicePerformanceTests(unittest.TestCase):
    def setUp(self):
        api._SEARCH_SESSIONS.clear();api._COVER_CACHE.clear()

    def test_preparation_reused_for_pagination_and_refreshed_for_account_and_expiry(self):
        opener=Mock();opener.open.return_value.__enter__=Mock(return_value=Mock())
        opener.open.return_value.__exit__=Mock(return_value=False)
        data={'result':[{'bvid':'BV1','title':'Song','pic':'//cover.test/image.jpg'}]}
        with patch.object(api,'build_opener',return_value=opener) as build, \
             patch.object(api,'_open_nav_data',return_value={}) as nav, \
             patch.object(api,'mixin_key',return_value='key'), \
             patch.object(api,'_open_api_json',return_value=data) as get_api, \
             patch.object(api.time,'monotonic',return_value=100) as clock:
            first=api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(api.search_videos('music',cookies={'SESSDATA':'account-a'}),first)
            second=api.search_videos('music',cookies={'SESSDATA':'account-a'},page=2)
            self.assertEqual(first,second)
            self.assertEqual(build.call_count,1);self.assertEqual(nav.call_count,1)
            self.assertEqual(opener.open.call_count,1);self.assertEqual(get_api.call_count,2)
            clock.return_value=131
            api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(get_api.call_count,3)
            self.assertEqual(nav.call_count,1)
            api.search_videos('music',cookies={'SESSDATA':'account-b'})
            self.assertEqual(nav.call_count,2)
            clock.return_value=701
            api.search_videos('music',cookies={'SESSDATA':'account-a'})
            self.assertEqual(nav.call_count,3)
            get_api.side_effect=api.BilibiliError('failure')
            with self.assertRaises(api.BilibiliError):api.search_videos('other',cookies={'SESSDATA':'account-a'})
            get_api.side_effect=None
            api.search_videos('other',cookies={'SESSDATA':'account-a'})
            self.assertEqual(nav.call_count,4)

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
                                   HTTPError(api.WBI_SEARCH_URL, status, "blocked", headers, None))
                opener.open.side_effect = [
                    nullcontext(Mock()), search_response, URLError(ConnectionRefusedError()),
                ]
                with patch.object(api, "build_opener", return_value=opener) as build, \
                        patch.object(api, "_open_nav_data", return_value={}), \
                        patch.object(api, "mixin_key", return_value="key"):
                    with self.assertRaisesRegex(api.BilibiliError, "要求验证"):
                        api.search_videos("taylor swift")
                    signed_request = opener.open.call_args.args[0]
                    self.assertEqual(parse_qs(urlsplit(signed_request.full_url).query)["keyword"], ["taylor swift"])
                    self.assertEqual(opener.open.call_count, 2)
                    with self.assertRaisesRegex(api.BilibiliError, "系统代理"):
                        api.search_videos("taylor swift")
                    build.assert_called_once()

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

    def test_search_retries_only_the_request_interrupted_by_tls_eof(self):
        successful_responses = [
            Mock(),
            Mock(headers={}, read=Mock(return_value=b'{"data":{"wbi_img":{"img_url":"key"}}}')),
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
                        patch.object(api, "mixin_key", return_value="key"), \
                        patch.object(api.time, "sleep") as delay:
                    tracks = api.search_videos("music", page=2)
                    self.assertEqual([track.bvid for track in tracks], ["BV1"])
                    self.assertEqual(api.search_videos("music", page=2), tracks)
                    build.assert_called_once()
                    delay.assert_called_once_with(api._SEARCH_TLS_RETRY_DELAY)
                requests = [call.args[0] for call in opener.open.call_args_list]
                self.assertEqual(len(requests), 4)
                self.assertIs(requests[stage], requests[stage + 1])
                self.assertEqual(parse_qs(urlsplit(requests[-1].full_url).query)["page"], ["2"])

    def test_search_reports_repeated_body_eof_and_does_not_retry_certificate_errors(self):
        opener = Mock()
        response = Mock(headers={}, read=Mock(side_effect=ssl.SSLEOFError(8, "unexpected EOF")))
        opener.open.side_effect = [nullcontext(response), nullcontext(response)]
        with patch.object(api.time, "sleep") as delay:
            with self.assertRaisesRegex(api.BilibiliError, "HTTPS 连接中途断开"):
                api._open_api_json(opener, api.WBI_SEARCH_URL)
            self.assertEqual(opener.open.call_count, 2)
            delay.assert_called_once()

            opener.open.reset_mock()
            delay.reset_mock()
            opener.open.side_effect = URLError(ssl.SSLCertVerificationError(1, "certificate error"))
            with self.assertRaises(URLError):
                api._open_api_json(opener, api.WBI_SEARCH_URL)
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
            self.assertIn("找到 1 条结果", window.search_status.text())
            self.assertIn("暂无浏览记录", window.history_status.text())
            self.assertIs(window.page_stack.currentWidget(), window.history_tab)
            window.search_nav_button.click()
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            self.assertEqual(start.call_count, 2)
            window._search_page_succeeded([], 1, first_generation, "firstquery")
            self.assertFalse(window.search_button.isEnabled())
            start.call_args.args[0].signals.failed.emit("network error")
            self.assertTrue(window.search_button.isEnabled())
            warning.assert_called_once()

    def test_search_verification_on_first_page_allows_manual_retry(self):
        window = self.window
        window.search_input.setText("taylor swift")

        def click_browser_button(dialog):
            button = next(button for button in dialog.buttons() if button.text() == "前往 B 站搜索")
            button.click()
            return 0

        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "exec", new=click_browser_button), \
                patch.object(QMessageBox, "information") as no_results, \
                patch("echoplay.ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url:
            window.search_button.click()
            start.call_args.args[0].signals.succeeded.emit([])
            window.search_input.setText("different input")
            start.call_args.args[0].signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            self.assertEqual(start.call_count, 2)
            no_results.assert_not_called()
            open_url.assert_called_once()
            opened_url = urlsplit(open_url.call_args.args[0].toEncoded().data().decode("ascii"))
            self.assertEqual((opened_url.scheme, opened_url.netloc, opened_url.path),
                             ("https", "search.bilibili.com", "/all"))
            self.assertEqual(parse_qs(opened_url.query), {"keyword": ["taylor swift"]})
            self.assertFalse(window.search_status.isHidden())
            self.assertIn("查找", window.search_status.text())
            self.assertTrue(window.search_button.isEnabled())
            self.assertEqual(window.search_history_model.stringList(), ["taylor swift"])

            window.search_input.setText("taylor swift")
            QTest.keyClick(window.search_input, Qt.Key.Key_Return)
            retry = start.call_args.args[0]
            self.assertEqual((retry.args, retry.kwargs), (("TAYLOR SWIFT",), {"page": 1}))
            self.assertEqual(start.call_count, 3)
            retry.signals.succeeded.emit([])
            self.assertEqual(start.call_count, 4)
            self.assertEqual(start.call_args.args[0].args, ("TAYLORSWIFT",))
            start.call_args.args[0].signals.succeeded.emit([])
            self.assertEqual(start.call_count, 4)
            self.assertIn("找到 0 条结果", window.search_status.text())
            no_results.assert_called_once()
            self.assertEqual(window.store.list_search_history(), ["taylor swift"])

    def test_keyword_normalization_order_and_original_search_history(self):
        window = self.window
        original = "taYlor\u3000Swift"
        window.search_input.setText(original)
        with patch.object(window, "_start_worker") as start, \
                patch.object(QMessageBox, "information") as no_results:
            window.search()
            for index, keyword in enumerate(("taYlorSwift", "TAYLOR\u3000SWIFT", "TAYLORSWIFT"), 1):
                self.assertEqual(start.call_count, index)
                worker = start.call_args.args[0]
                self.assertEqual((worker.args, worker.kwargs), ((keyword,), {"page": 1}))
                self.assertFalse(window.search_button.isEnabled())
                no_results.assert_not_called()
                worker.signals.succeeded.emit([])
            no_results.assert_called_once()
            self.assertEqual(start.call_count, 3)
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
            self.assertEqual(first.args, ("taylorswift",))
            first.signals.failed.emit("HTTPS connection interrupted")
            self.assertFalse(window.search_button.isEnabled())
            second = start.call_args.args[0]
            self.assertEqual((second.args, second.kwargs), (("TAYLOR SWIFT",), {"page": 1}))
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
        for errors in (("network error", "network error", "network error"), (None, "network error", None)):
            with self.subTest(errors=errors), patch.object(window, "_start_worker") as start, \
                    patch.object(QMessageBox, "information") as no_results, \
                    patch.object(QMessageBox, "warning") as warning:
                window.search()
                for index, (keyword, error) in enumerate(zip(
                    ("taylorswift", "TAYLOR SWIFT", "TAYLORSWIFT"), errors,
                ), 1):
                    self.assertEqual(start.call_count, index)
                    worker = start.call_args.args[0]
                    self.assertEqual((worker.args, worker.kwargs), ((keyword,), {"page": 1}))
                    warning.assert_not_called()
                    if error is None:
                        worker.signals.succeeded.emit([])
                    else:
                        worker.signals.failed.emit(error)
                self.assertEqual(start.call_count, 3)
                self.assertTrue(window.search_button.isEnabled())
                warning.assert_called_once()
                self.assertIn("network error", warning.call_args.args[2])
                no_results.assert_not_called()

    def test_keyword_search_pauses_after_rate_limit(self):
        window = self.window
        window.search_input.setText("taylor swift")
        with patch.object(window, "_start_worker") as start, patch.object(QMessageBox, "warning") as warning:
            window.search()
            start.call_args.args[0].signals.failed.emit(api.SEARCH_RATE_LIMIT_MESSAGE)
            start.assert_called_once()
            warning.assert_called_once()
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

    def test_pagination_verification_retries_the_interrupted_page_with_the_winning_keyword(self):
        window = self.window
        window._set_skin("excel")
        window.search_nav_button.click()
        window.show()
        window.search_input.setText("taylor swift")
        tracks = [Track(f"BV{index}", f"Song {index}", "Artist", "03:00", "", "")
                  for index in range(30)]
        with patch.object(window, "_start_worker") as start, \
                patch.object(window, "_show_search_verification_dialog") as verification_dialog:
            window.search_button.click()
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
            window._search_verification_retry_timer.setInterval(5)
            timeout = QSignalSpy(window._search_verification_retry_timer.timeout)
            page_two.signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            existing_rows = window.results.count()
            worker_count = start.call_count
            scrollbar.setValue(0)
            scrollbar.setValue(scrollbar.maximum())
            self.assertEqual(start.call_count, worker_count)
            verification_dialog.assert_not_called()
            window.search_input.setText("unsent edit")
            self.assertTrue(timeout.count() or timeout.wait(1000))
            self.assertEqual(start.call_count, worker_count + 1)
            retry = start.call_args.args[0]
            self.assertEqual((retry.args, retry.kwargs), (("TAYLORSWIFT",), {"page": 2}))
            self.assertEqual(window.results.count(), existing_rows)
            retry.signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            self.assertFalse(window._search_verification_retry_timer.isActive())

            window._set_skin("default")
            window._set_skin("excel")
            self.assertTrue(window.search_status.isVisible())
            with patch("echoplay.ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url:
                window.search_status.linkActivated.emit("bilibili-search")
                opened_url = urlsplit(open_url.call_args.args[0].toEncoded().data().decode("ascii"))
                self.assertEqual(parse_qs(opened_url.query), {"keyword": ["TAYLORSWIFT"]})
            window.search_status.linkActivated.emit("retry-search-page")
            self.assertEqual(start.call_count, worker_count + 2)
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

    def test_new_keyword_cancels_the_scheduled_pagination_retry(self):
        window = self.window
        track = Track("BV1", "Song", "Artist", "03:00", "", "")
        with patch.object(window, "_start_worker") as start:
            window.search_input.setText("first query")
            window.search()
            start.call_args.args[0].signals.succeeded.emit(api.SearchResults([track], has_more=True))
            window._load_next_search_page()
            start.call_args.args[0].signals.failed.emit(api.SEARCH_VERIFICATION_MESSAGE)
            self.assertTrue(window._search_verification_retry_timer.isActive())

            window.search_input.setText("new query")
            window.search()
            self.assertFalse(window._search_verification_retry_timer.isActive())
            worker = start.call_args.args[0]
            self.assertEqual((worker.args, worker.kwargs), (("newquery",), {"page": 1}))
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

            window.search_nav_button.click()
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

    def test_cover_download_coalescing_all_matching_rows_and_stale_results(self):
        w=self.window
        track=Track('BV1','Song','Artist','03:00','https://cover.test/unique.png','')
        with patch.object(w,'_start_worker') as start,patch('echoplay.ui.main_window.cached_cover',return_value=None):
            w._append_search_results([track,replace(track,page_number=2)],0)
            downloads=[call.args[0] for call in start.call_args_list if call.args[0].function is api.fetch_cover]
            self.assertEqual(len(downloads),1)
            self.assertEqual(len(w.cover_labels['BV1']),2)
            pixmap=QPixmap(8,8);pixmap.fill(QColor('red'))
            buffer=QBuffer();buffer.open(QIODevice.OpenModeFlag.WriteOnly);pixmap.save(buffer,'PNG')
            raw=bytes(buffer.data())
            w._cover_loaded(('BV1',raw),w._result_epoch)
            for label in w.cover_labels['BV1']:self.assertFalse(label.pixmap().isNull())
            old_epoch=w._result_epoch
            w._clear_search_results();w._append_search_results([track],0)
            label=w.cover_labels['BV1'][0]
            w._cover_loaded(('BV1',raw),old_epoch)
            self.assertTrue(label.pixmap().isNull())
            w._cover_loaded(('BV1',b''),w._result_epoch)
            self.assertIn('\u5931\u8d25',label.text())
        w._clear_search_results()
        with (
            patch('echoplay.ui.main_window.cached_cover', return_value=raw),
            patch.object(w, '_cover_loaded', wraps=w._cover_loaded) as paint_cover,
        ):
            w._append_search_results([track, replace(track, page_number=2)], 0)
            paint_cover.assert_called_once_with((track.bvid, raw), history=False)
        self.assertTrue(all(not label.pixmap().isNull() for label in w.cover_labels[track.bvid]))
