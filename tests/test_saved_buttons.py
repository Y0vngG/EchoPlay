import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from dataclasses import replace
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import Qt, QSettings, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from echoplay.models import Track
from echoplay.storage import LibraryStore
from echoplay.ui.main_window import MainWindow
from echoplay.ui.library_add_dialog import LibraryNameSelection
from echoplay.ui.widgets import AddToLibraryButton


class SavedButtonTests(unittest.TestCase):
    def test_collection_button_requires_all_pages_and_merges_a_saved_part(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            store = LibraryStore(path / "library.db")
            playlist = store.create_playlist("Favorites")
            result = Track("BVcollection", "Collection", "Author", "03:00", "", "")
            first = replace(result, part_title="One", page_count=2)
            second = replace(first, page_number=2, part_title="Two")
            standalone = replace(first, is_standalone=True)
            settings = QSettings(str(path / "settings.ini"), QSettings.Format.IniFormat)
            with (
                patch("echoplay.ui.main_window.QSettings", return_value=settings),
                patch("echoplay.ui.main_window.load_session", return_value={}),
                patch.object(MainWindow, "_start_worker"),
                patch.object(MainWindow, "_select_library_names") as names,
            ):
                window = MainWindow(store)
                try:
                    names.return_value = LibraryNameSelection("My first page", "My artist", False, True, False)
                    window.add_to_library(standalone)
                    saved = store.get_track(standalone)
                    store.add_track_to_playlist(playlist, saved)
                    window._append_search_results([result], 0)
                    item = window.results.item(0)
                    button = window.search_result_containers[id(item)].findChild(AddToLibraryButton)
                    self.assertEqual(button.text(), "+")
                    window._remember_video_pages([first, second])
                    self.assertEqual(button.text(), "+")

                    standalone_second = replace(second, is_standalone=True)
                    store.add(standalone_second)
                    window.refresh_library()
                    self.assertEqual(button.text(), "✔")
                    store.remove(*standalone_second.playlist_id)
                    window.refresh_library()
                    self.assertEqual(button.text(), "+")

                    names.return_value = LibraryNameSelection("Collection name", "", False, False, False)
                    button.click()
                    self.assertEqual(button.text(), "✔")
                    self.assertFalse(button.isEnabled())
                    self.assertEqual(set(store.saved_playlist_ids()), {first.playlist_id, second.playlist_id})
                    migrated = store.get_track(first)
                    self.assertEqual((migrated.part_title, migrated.artist), (saved.title, saved.artist))
                    self.assertEqual(store.list_playlist_tracks(playlist), [migrated])

                    destination = store.create_playlist("Another playlist")
                    with patch("echoplay.ui.main_window.choose_playlist_destination", return_value=(destination, True)):
                        window.add_to_library(standalone)
                    self.assertFalse(store.contains(standalone))
                    self.assertEqual(store.list_playlist_tracks(destination), [migrated])
                    store.remove_library_page(second.bvid, second.page_number)
                    window.refresh_library()
                    self.assertTrue(button.isEnabled())
                    self.assertEqual(button.text(), "+")
                    button.click()
                    self.assertEqual(button.text(), "✔")
                    self.assertEqual(set(store.saved_playlist_ids()), {first.playlist_id, second.playlist_id})
                finally:
                    window.close()

    def test_saved_state_add_remove_size_and_disabled_click_in_all_views(self):
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            QSettings.setDefaultFormat(QSettings.Format.IniFormat)
            QSettings.setPath(QSettings.Format.IniFormat,QSettings.Scope.UserScope,directory)
            app.setOrganizationName('SavedButtonTests');app.setApplicationName('SavedButtons')
            store=LibraryStore(Path(directory)/'library.db')
            track=Track('BV1234567890','Song','Author','03:00','','')
            saved=replace(track,bvid='BV9876543210')
            store.add(saved)
            for t in (saved,track): store.record_playback(t)
            with patch('echoplay.ui.main_window.load_session',return_value={}),patch.object(MainWindow,'_start_worker'):
                w=MainWindow(store)
                try:
                    w.page_stack.setCurrentWidget(w.search_tab);w.show()
                    for history in (False,True):
                        for skin in ('default','excel'):
                            for theme in ('light','dark'):
                                w._set_skin(skin);w._set_theme(theme)
                                if history: w.show_playback_history()
                                else:
                                    w._clear_search_results();w._append_search_results([track,saved],1)
                                for _ in range(3): app.processEvents()
                                listing = w.history_results if history else w.results
                                buttons={item.data(Qt.ItemDataRole.UserRole).bvid:
                                         w.search_result_containers[key].findChild(AddToLibraryButton)
                                         for key,item in w.search_result_row_items.items()
                                         if item.listWidget() is listing}
                                plus=buttons[track.bvid];check=buttons[saved.bvid]
                                self.assertEqual(plus.text(),'+');self.assertTrue(plus.isEnabled())
                                self.assertEqual(check.text(),'\u2714');self.assertFalse(check.isEnabled())
                                self.assertEqual(plus.size(),check.size())
                                self.assertEqual(check.toolTip(),'')
                                if skin == 'excel':
                                    normal = plus.grab().toImage()
                                    added = check.grab().toImage()
                                    for x, y in ((0, 10), (1, 1), (8, 8),
                                                 (normal.width()-2, 2)):
                                        self.assertEqual(added.pixelColor(x, y), normal.pixelColor(x, y))
                                else:
                                    plus.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                                    idle = plus.grab().toImage()
                                    x = round(7 * idle.devicePixelRatio())
                                    y = idle.height() // 2
                                    plus.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                                    hovered = plus.grab().toImage().pixelColor(x, y)
                                    plus.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                                    self.assertGreater(hovered.value(), 0)
                                    self.assertNotEqual(hovered, idle.pixelColor(x, y))
                                with patch.object(w,'add_to_library') as add:
                                    QTest.mouseClick(check,Qt.MouseButton.LeftButton)
                                    app.processEvents()
                                    add.assert_not_called()
                                self.assertFalse(w.search_result_click_timer.isActive())
                                original_size=plus.size()
                                result_id=next(key for key,item in w.search_result_row_items.items()
                                               if item.listWidget() is listing
                                               and item.data(Qt.ItemDataRole.UserRole).bvid == track.bvid)
                                w.search_result_pages[result_id]=[track]
                                QTimer.singleShot(0, lambda: app.activeModalWidget().join_button.click())
                                QTest.mouseClick(plus,Qt.MouseButton.LeftButton)
                                for _ in range(3): app.processEvents()
                                self.assertEqual(plus.text(),'\u2714');self.assertFalse(plus.isEnabled())
                                self.assertEqual(plus.size(),original_size)
                                store.remove(track.bvid);w.refresh_library()
                                for _ in range(3): app.processEvents()
                                self.assertEqual(plus.text(),'+');self.assertTrue(plus.isEnabled())
                                self.assertEqual(plus.size(),original_size)
                    # A saved standalone page counts as the same playable part,
                    # but another page of that video must remain addable.
                    store.add(replace(track,is_standalone=True))
                    self.assertIn(track.track_id,store.saved_track_ids())
                    self.assertNotIn((track.bvid,2),store.saved_track_ids())
                finally:w.close()
