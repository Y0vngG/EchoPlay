import ctypes
from ctypes import wintypes
import unittest
from unittest.mock import Mock, patch

from PySide6.QtGui import QKeySequence

from echoplay.ui.global_shortcuts import ShortcutRegistration, WindowsGlobalShortcuts


class WindowsGlobalShortcutTests(unittest.TestCase):
    def test_conflict_is_reported_even_when_registration_succeeds(self):
        user32 = Mock()
        callback = Mock()
        with patch("echoplay.ui.global_shortcuts.ctypes.WinDLL", return_value=user32, create=True):
            shortcuts = WindowsGlobalShortcuts(Mock())
        try:
            sequence = QKeySequence("Ctrl+C")
            self.assertEqual(shortcuts.register("next", sequence),
                             ShortcutRegistration(registered=True, conflict=True))
            probe_id = user32.RegisterHotKey.call_args.args[1]
            user32.UnregisterHotKey.assert_called_once_with(None, probe_id)
            self.assertEqual(shortcuts.register("next", sequence, callback),
                             ShortcutRegistration(registered=True, conflict=True))

            user32.RegisterHotKey.return_value = False
            with patch("echoplay.ui.global_shortcuts.ctypes.get_last_error", return_value=1409, create=True):
                self.assertEqual(shortcuts.register("previous", QKeySequence("Ctrl+Alt+F10"), callback),
                                 ShortcutRegistration(conflict=True))
            with patch("echoplay.ui.global_shortcuts.ctypes.get_last_error", return_value=87, create=True):
                self.assertEqual(shortcuts.register("previous", QKeySequence("Ctrl+Alt+F10"), callback),
                                 ShortcutRegistration())
        finally:
            shortcuts.close()

    def test_registered_shortcut_dispatches_until_replaced_or_closed(self):
        app = Mock()
        user32 = Mock()
        callback = Mock()
        with patch("echoplay.ui.global_shortcuts.ctypes.WinDLL", return_value=user32, create=True):
            shortcuts = WindowsGlobalShortcuts(app)

        self.assertEqual(shortcuts.register("previous", QKeySequence("Ctrl+Alt+Left"), callback),
                         ShortcutRegistration(registered=True))
        _, old_id, modifiers, key = user32.RegisterHotKey.call_args.args
        self.assertEqual((modifiers, key), (0x4003, 0x25))
        message = wintypes.MSG()
        message.message = 0x0312
        message.wParam = old_id
        address = ctypes.addressof(message)
        self.assertEqual(shortcuts.nativeEventFilter(b"windows_generic_MSG", address), (True, 0))
        callback.assert_called_once_with()

        shortcuts.unregister("previous")
        user32.UnregisterHotKey.assert_called_once_with(None, old_id)
        self.assertTrue(shortcuts.register("previous", QKeySequence("Ctrl+Alt+Right"), callback).registered)
        self.assertEqual(shortcuts.nativeEventFilter(b"windows_dispatcher_MSG", address), (False, 0))
        message.wParam = user32.RegisterHotKey.call_args.args[1]
        self.assertEqual(shortcuts.nativeEventFilter(b"windows_dispatcher_MSG", address), (True, 0))
        self.assertEqual(callback.call_count, 2)

        shortcuts.close()
        user32.UnregisterHotKey.assert_called_with(None, message.wParam)
        self.assertEqual(shortcuts.nativeEventFilter(b"windows_generic_MSG", address), (False, 0))
