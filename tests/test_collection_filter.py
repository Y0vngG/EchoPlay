import os
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.widgets import paint_selection_checkbox


class CollectionFilterTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        directory = self.enterContext(tempfile.TemporaryDirectory())
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, directory)
        self.app.setOrganizationName("CollectionFilterTests")
        self.app.setApplicationName("FilterTests")
        self.store = LibraryStore(Path(directory) / "library.db")
        self.pages = [
            Track("BVcollection", "Collection", "Artist", "03:00", "", "",
                  page_number=number, part_title=title, video_title="Collection")
            for number, title in enumerate(("Intro", "Blue Sky", "Skyline"), 1)
        ]
        self.store.add_tracks(self.pages)
        self.standalone = replace(self.pages[0], title="Other", is_standalone=True)
        self.store.add(self.standalone)
        self.playlist = self.store.create_playlist("Selected parts")
        for track in (self.pages[0], self.pages[2], self.standalone):
            self.store.add_track_to_playlist(self.playlist, track)
        self.enterContext(patch("echoplay.ui.main_window.load_session", return_value={}))
        self.enterContext(patch.object(MainWindow, "_start_worker"))
        self.window = MainWindow(self.store)
        self.addCleanup(self.window.close)
        self.window.page_stack.setCurrentWidget(self.window.library_tab)
        self.window.show()
        self.app.processEvents()

    def filter_tracks(self, query):
        self.window.library_filter.setText(query)
        self.window.refresh_library()
        self.app.processEvents()
        return [self.window.library_items.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(self.window.library_items.count())]

    def choose_menu_action(self, track, text):
        listing = self.window.library_items
        item = next(item for item in self.window.library_row_items.values()
                    if item.data(Qt.ItemDataRole.UserRole).playlist_id == track.playlist_id)
        position = listing.visualItemRect(item).center()
        viewport = listing.viewport()
        called = []

        def choose():
            menu = next((popup for popup in self.window.findChildren(QMenu) if popup.isVisible()), None)
            if menu is None:
                return
            called.append([action.text() for action in menu.actions()])
            action = next((action for action in menu.actions() if action.text() == text), None)
            if action is None:
                menu.close()
            else:
                menu.setActiveAction(action)
                QTest.keyClick(menu, Qt.Key.Key_Return)
                if menu.isVisible():
                    menu.close()

        QTimer.singleShot(0, choose)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, position, viewport.mapToGlobal(position))
        self.app.sendEvent(viewport, event)
        self.assertEqual(len(called), 1)
        return called[0]

    def test_filter_shows_each_matching_part_as_a_library_row(self):
        for skin in ("default", "excel"):
            self.window._set_skin(skin)
            for theme in ("light", "dark"):
                self.window._set_theme(theme)
                self.assertEqual([track.title for track in self.filter_tracks("")],
                                 ["Blue Sky", "Intro", "Other", "Skyline"])
                self.assertEqual([track.page_number for track in self.filter_tracks("sKy")], [2, 3])
                self.assertEqual([track.title for track in self.filter_tracks("Blue")], ["Blue Sky"])
                self.assertEqual(self.filter_tracks("absent keyword"), [])
                self.window.selected_library_playlist_id = self.playlist
                self.assertEqual([track.title for track in self.filter_tracks("Sky")], ["Skyline"])
                self.window.selected_library_playlist_id = None

    def test_remove_a_part_and_then_its_whole_collection_from_the_context_menu(self):
        self.window.selected_library_playlist_id = self.playlist
        self.filter_tracks("Sky")
        self.assertIn("从当前歌单移除", self.choose_menu_action(self.pages[2], "从当前歌单移除"))
        self.assertTrue(self.store.contains(self.pages[2]))
        self.assertEqual(set(self.store.list_playlist_tracks(self.playlist)), {self.pages[0], self.standalone})

        self.window.selected_library_playlist_id = None
        self.filter_tracks("Blue")
        self.assertIn("从曲库删除", self.choose_menu_action(self.pages[1], "从曲库删除"))
        self.assertFalse(self.store.contains(self.pages[1]))
        self.assertTrue(self.store.contains(self.pages[0]))
        self.assertEqual(self.store.list_removed_pages(self.pages[0].bvid), {2})

        self.window.current_track = self.pages[0]
        self.window.active_play_id = self.pages[0].playback_id
        self.filter_tracks("Skyline")
        self.assertIn("删除所在合集视频", self.choose_menu_action(self.pages[2], "删除所在合集视频"))
        self.assertEqual(self.store.list_tracks(), [self.standalone])
        self.assertEqual(self.store.list_playlist_tracks(self.playlist), [self.standalone])
        self.assertEqual(self.store.list_removed_pages(self.pages[0].bvid), set())
        self.assertIsNone(self.window.active_play_id)
        self.assertIsNone(self.window.current_track)

        self.filter_tracks("")
        self.assertNotIn("删除所在合集视频", self.choose_menu_action(self.standalone, None))

    def test_right_click_multi_select_and_batch_playlist_actions(self):
        target = self.store.create_playlist("批量添加目标")
        window = self.window
        listing = window.library_items

        def menu_with_choice(choose):
            def make_menu(parent):
                menu = QMenu(parent)

                def choose_at(position):
                    button_top = window.library_batch_actions.mapToGlobal(QPoint()).y()
                    self.assertEqual(position.y() + menu.sizeHint().height(), button_top)
                    return choose(menu)

                menu.exec = choose_at
                return menu
            return patch("echoplay.ui.main_window.QMenu", side_effect=make_menu)

        for skin in ("default", "excel"):
            window._set_skin(skin)
            self.filter_tracks("")
            self.assertIn("多选", self.choose_menu_action(self.pages[0], "多选"))
            self.app.processEvents()
            self.assertTrue(window.library_batch_bar.isVisible())
            self.assertEqual(window.library_selection_count.text(), "已选 1 项")
            with patch("echoplay.ui.widgets.paint_selection_checkbox", wraps=paint_selection_checkbox) as paint:
                listing.viewport().grab()
            self.assertTrue(paint.called)
            for call in paint.call_args_list:
                checkbox = call.args[1]
                self.assertGreaterEqual(checkbox.left(), 0)
                self.assertLess(checkbox.right(), listing.checkbox_width)

            second = window.library_row_items[self.pages[1].playlist_id]
            point = listing.visualItemRect(second).center()
            QTest.mouseClick(listing.viewport(), Qt.MouseButton.RightButton, pos=point)
            self.assertTrue(second.isSelected())
            self.assertEqual(window.library_selection_count.text(), "已选 2 项")
            QTest.mouseClick(listing.viewport(), Qt.MouseButton.RightButton, pos=point)
            self.assertFalse(second.isSelected())
            QTest.mouseClick(listing.viewport(), Qt.MouseButton.RightButton, pos=point)
            self.assertTrue(second.isSelected())

            with menu_with_choice(lambda menu: None):
                window.library_batch_actions.click()
            self.assertTrue(listing.multi_select)
            self.assertEqual(len(listing.selectedItems()), 2)

            def choose_destination(menu, *_):
                submenu = next(action.menu() for action in menu.actions() if action.text() == "添加到歌单")
                return next(action for action in submenu.actions() if action.text() == "批量添加目标")

            with menu_with_choice(choose_destination):
                window.library_batch_actions.click()
            self.assertCountEqual(self.store.list_playlist_tracks(target), self.pages[:2])
            self.assertFalse(listing.multi_select)
            self.assertFalse(window.library_batch_bar.isVisible())
            self.assertFalse(listing.selectedItems())

        self.choose_menu_action(self.pages[0], "多选")
        self.app.processEvents()
        second = window.library_row_items[self.pages[1].playlist_id]
        QTest.mouseClick(listing.viewport(), Qt.MouseButton.RightButton, pos=listing.visualItemRect(second).center())
        with menu_with_choice(lambda menu: next(
            action for action in menu.actions() if action.text() == "从曲库删除"
        )):
            window.library_batch_actions.click()
        self.assertCountEqual(self.store.list_tracks(), [self.standalone, self.pages[2]])
        self.assertFalse(listing.multi_select)
        self.assertFalse(window.library_batch_bar.isVisible())

    def test_drag_selects_crossed_rows_without_filling_gaps_between_drags(self):
        self.store.add_tracks([
            replace(self.standalone, bvid=f"BVdrag{index}", title=f"Drag {index}") for index in range(3)
        ])
        self.filter_tracks("")
        listing = self.window.library_items
        viewport = listing.viewport()

        def center(row):
            return listing.visualItemRect(listing.item(row)).center()

        def selected_rows():
            return sorted(listing.row(item) for item in listing.selectedItems())

        for skin in ("default", "excel"):
            self.window._set_skin(skin)
            self.choose_menu_action(listing.item(0).data(Qt.ItemDataRole.UserRole), "多选")
            self.app.processEvents()
            QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=center(0))
            QTest.mouseMove(viewport, center(2))
            self.assertEqual(selected_rows(), [0, 1, 2])
            QTest.mouseMove(viewport, center(1))
            QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=center(1))
            QTest.mouseMove(viewport, center(5))
            self.assertEqual(selected_rows(), [0, 1, 2])

            QTest.mousePress(viewport, Qt.MouseButton.RightButton, pos=center(5))
            QTest.mouseRelease(viewport, Qt.MouseButton.RightButton, pos=center(4))
            self.assertEqual(selected_rows(), [0, 1, 2, 4, 5])
            QTest.mouseClick(viewport, Qt.MouseButton.RightButton, pos=center(1))
            self.assertEqual(selected_rows(), [0, 2, 4, 5])
            self.window.library_exit_multi_select.click()

    def test_drag_extends_selection_when_the_library_scrolls(self):
        self.store.add_tracks([
            replace(self.standalone, bvid=f"BVscroll{index}", title=f"Track {index:02d}") for index in range(32)
        ])
        self.filter_tracks("")
        listing = self.window.library_items
        listing.verticalScrollBar().setValue(0)
        self.choose_menu_action(listing.item(0).data(Qt.ItemDataRole.UserRole), "多选")
        self.app.processEvents()
        viewport = listing.viewport()
        edge = QPoint(viewport.width() // 2, viewport.height() - 2)
        QTest.mousePress(viewport, Qt.MouseButton.RightButton, pos=listing.visualItemRect(listing.item(0)).center())
        QTest.mouseMove(viewport, edge)
        previous_count = len(listing.selectedItems())
        for _ in range(3):
            listing._scroll_selection_drag()
        self.assertGreater(listing.verticalScrollBar().value(), 0)
        self.assertGreater(len(listing.selectedItems()), previous_count)
        QTest.mouseRelease(viewport, Qt.MouseButton.RightButton, pos=edge)
        self.assertFalse(listing._selection_scroll.isActive())
