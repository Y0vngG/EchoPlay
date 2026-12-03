import os
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow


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
