import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


class CollectionWidthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          cls.directory.name)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setOrganizationName("EchoPlayWidthTests")
        cls.app.setApplicationName("CollectionWidths")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def settle(self):
        for _ in range(3):
            self.app.processEvents()

    def test_selected_search_part_title_keeps_theme_foreground(self):
        self.enterContext(patch.object(MainWindow, "_start_worker"))
        self.enterContext(patch.object(MainWindow, "_prefetch_search_result_pages"))
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(Path(directory) / "library.db")
            pages = [Track("BV1234567890", "Collection", "Artist", "03:00", "",
                           "", page_number=i, part_title=f"Part title {i}") for i in (1, 2)]
            with patch("echoplay.ui.main_window.load_session", return_value={}):
                window = MainWindow(store)
            try:
                window._set_skin("default")
                window.search_nav_button.click()
                window._append_search_results([pages[0]], 1)
                item = next(iter(window.search_result_row_items.values()))
                window._search_result_pages_loaded(item, pages)
                window.show()
                listing = window.search_result_page_lists[id(item)]
                viewport = listing.viewport()
                for theme in ("light", "dark"):
                    window._set_theme(theme)
                    self.settle()
                    part = listing.item(1)
                    point = listing.visualItemRect(part).center()
                    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point)
                    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=point)
                    self.assertTrue(part.isSelected())
                    self.assertEqual(window.current_track.track_id, pages[1].track_id)
                    window.active_play_id = window.current_track.playback_id
                    with patch.object(window.media_player, "playbackState",
                                      return_value=QMediaPlayer.PlaybackState.PlayingState):
                        window._update_library_playing_indicator()
                    self.assertEqual(part.icon().cacheKey(), window.playing_page_icon.cacheKey())
                    foreground = window._theme_colors()["foreground"]
                    for hovered in (True, False):
                        with self.subTest(theme=theme, hovered=hovered):
                            target = viewport if hovered else window.search_nav_button
                            QTest.mouseMove(target, point if hovered else target.rect().center())
                            self.settle()
                            image = viewport.grab().toImage()
                            scale = image.devicePixelRatio()
                            row = listing.visualItemRect(part)
                            self.assertTrue(any(
                                image.pixelColor(x, y).name() == foreground
                                for y in range(round((row.top() + 3) * scale), round((row.bottom() - 3) * scale))
                                for x in range(round((row.left() + 24) * scale), round((row.left() + 150) * scale))
                            ))
                window._set_theme("light")
                self.assertIs(listing.item(1), part)
                self.assertTrue(part.isSelected())
                for skin, row_height in (("excel", 28), ("default", 32)):
                    window._set_skin(skin)
                    self.settle()
                    self.assertIs(listing.item(1), part)
                    self.assertEqual(part.sizeHint().height(), row_height)
            finally:
                window.close()

    def test_search_collection_width_is_stable(self):
        for skin in ("default", "excel"):
            for theme in ("light", "dark"):
                with self.subTest(skin=skin, theme=theme):
                    with tempfile.TemporaryDirectory() as directory:
                        pages = [Track("BV1234567890", "Collection with a long title " * 2,
                                       "Artist", "03:00", "", "", page_number=i,
                                       part_title=f"Part {i}", video_title="Collection")
                                 for i in range(1, 9)]
                        store = LibraryStore(Path(directory) / "library.db")
                        for track in pages:
                            store.add(track)
                        store.add(Track("BV9876543210", "Next song", "Artist", "03:00", "", ""))
                        with patch("echoplay.ui.main_window.load_session", return_value={}), \
                             patch.object(MainWindow, "_start_worker"), \
                             patch.object(MainWindow, "_prefetch_search_result_pages"):
                            window = MainWindow(store)
                            try:
                                window._set_skin(skin)
                                window._set_theme(theme)
                                window.resize(1200, 800)
                                window.page_stack.setCurrentWidget(window.search_tab)
                                window._append_search_results([pages[0]], 1)
                                item = next(iter(window.search_result_row_items.values()))
                                window._search_result_pages_loaded(item, pages)
                                listing = window.results
                                details = window.search_result_page_lists[id(item)]
                                toggle = window.toggle_search_result_pages
                                update_size = window._update_search_result_item_size
                                window.show()
                                self.settle()
                                container = listing.itemWidget(item)
                                panel = details.parentWidget()
                                self.assertLessEqual(panel.geometry().bottom(), container.height() - 1)
                                self.assertLessEqual(details.geometry().bottom(), panel.height() - 1)
                                self.assertLessEqual(container.height(), listing.visualItemRect(item).height())
                                if skin == "default":
                                    row = container.layout().itemAt(0).widget()
                                    margins = panel.layout().contentsMargins()
                                    row_height = (row.heightForWidth(row.width())
                                                  if row.hasHeightForWidth() else row.sizeHint().height())
                                    row_height = max(row.minimumSizeHint().height(), row_height)
                                    required_height = (row_height + details.height()
                                                       + margins.top() + margins.bottom()
                                                       + container.layout().spacing())
                                    self.assertGreaterEqual(listing.visualItemRect(item).height(), required_height)
                                    # An expansion can precede Qt's size-hint
                                    # invalidation for the formerly hidden panel.
                                    with patch.object(container, "sizeHint", return_value=QSize(0, 64)), \
                                         patch.object(container.layout(), "minimumSize", return_value=QSize(0, 64)):
                                        update_size(item)
                                    self.settle()
                                    self.assertGreaterEqual(listing.visualItemRect(item).height(), required_height)
                                # Force one normal list layout as a reference;
                                # subsequent toggles must retain that full width.
                                listing.doItemsLayout()
                                self.settle()
                                expected = container.width()
                                detail_width = details.width()
                                # Async page loads and theme changes may ask for
                                # the same height repeatedly, without a list relayout.
                                for _ in range(3):
                                    update_size(item)
                                    self.assertEqual(container.width(), expected)
                                for _ in range(8):
                                    toggle(item)
                                    self.settle()
                                    toggle(item)
                                    self.settle()
                                    self.assertEqual(container.width(), expected)
                                    self.assertEqual(details.width(), detail_width)
                                    self.assertLessEqual(container.height(), listing.visualItemRect(item).height())
                                window.resize(1400, 850)
                                self.settle()
                                self.assertGreater(container.width(), expected)
                                resized_width = container.width()
                                toggle(item)
                                toggle(item)
                                self.settle()
                                self.assertEqual(container.width(), resized_width)
                            finally:
                                window.close()
