"""Register EchoPlay shortcuts with the Windows message dispatcher."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from itertools import count

from PySide6.QtCore import QAbstractNativeEventFilter, Qt


_MODIFIERS = {
    Qt.KeyboardModifier.AltModifier: 0x0001,
    Qt.KeyboardModifier.ControlModifier: 0x0002,
    Qt.KeyboardModifier.ShiftModifier: 0x0004,
    Qt.KeyboardModifier.MetaModifier: 0x0008,
}
_VIRTUAL_KEYS = {
    Qt.Key.Key_Backspace: 0x08,
    Qt.Key.Key_Tab: 0x09,
    Qt.Key.Key_Return: 0x0D,
    Qt.Key.Key_Enter: 0x0D,
    Qt.Key.Key_Pause: 0x13,
    Qt.Key.Key_Escape: 0x1B,
    Qt.Key.Key_Space: 0x20,
    Qt.Key.Key_PageUp: 0x21,
    Qt.Key.Key_PageDown: 0x22,
    Qt.Key.Key_End: 0x23,
    Qt.Key.Key_Home: 0x24,
    Qt.Key.Key_Left: 0x25,
    Qt.Key.Key_Up: 0x26,
    Qt.Key.Key_Right: 0x27,
    Qt.Key.Key_Down: 0x28,
    Qt.Key.Key_Insert: 0x2D,
    Qt.Key.Key_Delete: 0x2E,
    Qt.Key.Key_MediaNext: 0xB0,
    Qt.Key.Key_MediaPrevious: 0xB1,
    Qt.Key.Key_MediaStop: 0xB2,
    Qt.Key.Key_MediaPlay: 0xB3,
    Qt.Key.Key_MediaPause: 0xB3,
    Qt.Key.Key_MediaTogglePlayPause: 0xB3,
}
_KEYPAD_KEYS = {
    Qt.Key.Key_Asterisk: 0x6A,
    Qt.Key.Key_Plus: 0x6B,
    Qt.Key.Key_Minus: 0x6D,
    Qt.Key.Key_Period: 0x6E,
    Qt.Key.Key_Slash: 0x6F,
}
_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_HOTKEY_IDS = count()
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# Some Windows defaults can still be registered, so report them separately from
# the result of RegisterHotKey.
_WINDOWS_DEFAULT_KEYS = {
    (0x00, Qt.Key.Key_Print),
    (0x01, Qt.Key.Key_Print),
    (0x01, Qt.Key.Key_Tab),
    (0x01, Qt.Key.Key_Escape),
    (0x01, Qt.Key.Key_F4),
    (0x05, Qt.Key.Key_Tab),
    (0x02, Qt.Key.Key_Escape),
    (0x03, Qt.Key.Key_Delete),
    (0x03, Qt.Key.Key_Tab),
    (0x06, Qt.Key.Key_Escape),
    *((0x02, key) for key in (Qt.Key.Key_A, Qt.Key.Key_C, Qt.Key.Key_V,
                             Qt.Key.Key_X, Qt.Key.Key_Y, Qt.Key.Key_Z)),
    (0x06, Qt.Key.Key_V),
}


@dataclass(frozen=True)
class ShortcutRegistration:
    registered: bool = False
    conflict: bool = False


class WindowsGlobalShortcuts(QAbstractNativeEventFilter):
    def __init__(self, app):
        super().__init__()
        self._app = app
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = (
            wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT,
        )
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
        self._user32.VkKeyScanW.restype = ctypes.c_short
        self._registrations = {}
        app.installNativeEventFilter(self)

    def _translate(self, key, modifiers, flags):
        if key == Qt.Key.Key_F12 or modifiers & Qt.KeyboardModifier.GroupSwitchModifier:
            return None
        if modifiers & Qt.KeyboardModifier.KeypadModifier:
            if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
                return flags, 0x60 + key - Qt.Key.Key_0
            if key in _KEYPAD_KEYS:
                return flags, _KEYPAD_KEYS[key]
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9 or Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            return flags, int(key)
        if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
            return flags, 0x70 + key - Qt.Key.Key_F1
        if key in _VIRTUAL_KEYS:
            return flags, _VIRTUAL_KEYS[key]
        if 0x21 <= key < 0xFFFF:
            scan = self._user32.VkKeyScanW(chr(key))
            shift_state = scan >> 8
            if 0 <= shift_state <= 7:
                flags |= sum(_MODIFIERS[modifier] for bit, modifier in (
                    (1, Qt.KeyboardModifier.ShiftModifier),
                    (2, Qt.KeyboardModifier.ControlModifier),
                    (4, Qt.KeyboardModifier.AltModifier),
                ) if shift_state & bit)
                return flags, scan & 0xFF
        return None

    def register(self, action, sequence, callback=None) -> ShortcutRegistration:
        if sequence.count() != 1:
            return ShortcutRegistration()
        combination = sequence[0]
        key, modifiers = combination.key(), combination.keyboardModifiers()
        flags = sum(value for modifier, value in _MODIFIERS.items() if modifiers & modifier)
        conflict = bool(modifiers & Qt.KeyboardModifier.MetaModifier) or (flags, key) in _WINDOWS_DEFAULT_KEYS
        keys = self._translate(key, modifiers, flags)
        if keys is None:
            return ShortcutRegistration(conflict=conflict)
        flags, key = keys
        hotkey_id = next(_HOTKEY_IDS) % 0xBFFF + 1
        if not self._user32.RegisterHotKey(None, hotkey_id, flags | _MOD_NOREPEAT, key):
            conflict = conflict or ctypes.get_last_error() == _ERROR_HOTKEY_ALREADY_REGISTERED
            return ShortcutRegistration(conflict=conflict)
        if callback is None:
            self._user32.UnregisterHotKey(None, hotkey_id)
        else:
            self._registrations[hotkey_id] = (action, callback)
        return ShortcutRegistration(registered=True, conflict=conflict)

    def unregister(self, action):
        for hotkey_id, (registered_action, _) in tuple(self._registrations.items()):
            if registered_action == action:
                self._user32.UnregisterHotKey(None, hotkey_id)
                del self._registrations[hotkey_id]

    def close(self):
        for hotkey_id in self._registrations:
            self._user32.UnregisterHotKey(None, hotkey_id)
        self._registrations.clear()
        self._app.removeNativeEventFilter(self)

    def nativeEventFilter(self, event_type, address):
        if event_type in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            message = wintypes.MSG.from_address(int(address))
            if message.message == _WM_HOTKEY and not message.hWnd and message.wParam in self._registrations:
                _, callback = self._registrations[message.wParam]
                callback()
                return True, 0
        return False, 0
