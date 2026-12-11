"""Client-drawn caption with Windows drag and resize hit testing."""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QToolButton, QVBoxLayout, QWidget

from echoplay.ui.icons import _make_control_icon
from echoplay.ui.widgets import text_input_surface


class WindowsTextInputCursor(QAbstractNativeEventFilter):
    """Set the native text cursor and release it when the pointer leaves the editor."""

    _SET_CURSOR = 0x0020
    _MOUSE_MOVE = 0x0200
    _LEFT_BUTTON_UP = 0x0202

    def __init__(self):
        super().__init__()
        user32 = ctypes.WinDLL("user32")
        load_cursor = user32.LoadCursorW
        load_cursor.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
        load_cursor.restype = wintypes.HANDLE
        self._ibeam = load_cursor(None, 32513)  # IDC_IBEAM
        self._pointer_cursors = {
            Qt.CursorShape.ArrowCursor: load_cursor(None, 32512),
            Qt.CursorShape.PointingHandCursor: load_cursor(None, 32649),
            Qt.CursorShape.SizeHorCursor: load_cursor(None, 32644),
            Qt.CursorShape.SizeVerCursor: load_cursor(None, 32645),
            Qt.CursorShape.IBeamCursor: self._ibeam,
        }
        self._text_cursor_active = False
        self._set_cursor = user32.SetCursor
        self._set_cursor.argtypes = (wintypes.HANDLE,)
        self._set_cursor.restype = wintypes.HANDLE

    def nativeEventFilter(self, event_type, address):
        if event_type != b"windows_generic_MSG":
            return False, 0
        message = wintypes.MSG.from_address(int(address))
        set_cursor_request = message.message == self._SET_CURSOR
        if set_cursor_request:
            if message.lParam & 0xffff != 1:  # HTCLIENT
                return False, 0
        elif not self._text_cursor_active or message.message not in (self._MOUSE_MOVE, self._LEFT_BUTTON_UP):
            return False, 0
        if not self._ibeam or QGuiApplication.overrideCursor() is not None:
            return False, 0

        window = QWidget.find(int(message.hWnd or 0))
        if window is None:
            return False, 0
        pos = window.mapFromGlobal(QCursor.pos())
        if not window.rect().contains(pos):
            return False, 0
        widget = window.childAt(pos) or window
        editor, surface = text_input_surface(widget)
        if editor is not None and widget is surface and editor.isEnabled() and not editor.isReadOnly():
            if set_cursor_request:
                self._set_cursor(self._ibeam)
                self._text_cursor_active = True
                return True, 1
        elif self._text_cursor_active:
            self._text_cursor_active = False
            shape = Qt.CursorShape.ArrowCursor if editor is not None and widget is surface else widget.cursor().shape()
            cursor = self._pointer_cursors.get(shape)
            if cursor:
                self._set_cursor(cursor)
                if set_cursor_request:
                    return True, 1
        return False, 0


class WindowTitleBar(QFrame):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("windowTitleBar")
        self.setFixedHeight(36)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.brand_area = QFrame()
        self.brand_area.setObjectName("windowTitleBrand")
        self.brand_layout = QVBoxLayout(self.brand_area)
        self.brand_layout.setContentsMargins(10, 0, 10, 0)
        self.brand_layout.setSpacing(0)
        layout.addWidget(self.brand_area)
        layout.addStretch(1)

        self.minimize_button = self._add_button(layout, "最小化", window.showMinimized)
        self.maximize_button = self._add_button(layout, "最大化", self._toggle_maximized)
        self.close_button = self._add_button(layout, "关闭", window.close)
        self.close_button.setObjectName("windowCloseButton")
        self._foreground = QColor()
        self.close_button.installEventFilter(self)

    @staticmethod
    def _add_button(layout, text, action):
        button = QToolButton()
        button.setObjectName("windowTitleButton")
        button.setFixedSize(46, 36)
        button.setIconSize(QSize(20, 20))
        button.setAccessibleName(text)
        button.setToolTip(text)
        button.clicked.connect(action)
        layout.addWidget(button)
        return button

    def _toggle_maximized(self):
        window = self.window()
        if window.isFullScreen():
            window.showNormal()
        elif window.isMaximized():
            frame = getattr(window, "_windows_frame", None)
            if frame is not None and window.skin == "excel":
                frame.restore_maximized()
            else:
                window.showNormal()
        else:
            window.showMaximized()

    def set_ribbon_controls(self, ribbon=None):
        if ribbon is None:
            width, height, icon = 46, 36, 20
        else:
            band_width, scale = ribbon.title_band_metrics()
            width = height = max(1, round(72 * scale))
            icon = max(1, round(28 * scale))
        self.setFixedHeight(height)
        for button in (self.minimize_button, self.maximize_button, self.close_button):
            button.setFixedSize(width, height)
            button.setIconSize(QSize(icon, icon))
        if ribbon is not None:
            self.setGeometry(0, 0, min(ribbon.width(), band_width), height)
            self.raise_()

    def apply_theme(self, foreground):
        self._foreground = QColor(foreground)
        self.minimize_button.setIcon(_make_control_icon("window_minimize", self._foreground))
        self._refresh_close_icon()
        self.sync_window_state()

    def _refresh_close_icon(self):
        color = QColor(Qt.GlobalColor.white) if self.close_button.property("pointerHover") else self._foreground
        self.close_button.setIcon(_make_control_icon("window_close", color))

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.DynamicPropertyChange and watched is self.close_button
                and event.propertyName() == b"pointerHover"):
            self._refresh_close_icon()
        return super().eventFilter(watched, event)

    def sync_window_state(self):
        window = self.window()
        expanded = window.isMaximized() or window.isFullScreen()
        icon = "window_restore" if expanded else "window_maximize"
        label = "还原" if expanded else "最大化"
        self.maximize_button.setIcon(_make_control_icon(icon, self._foreground))
        self.maximize_button.setAccessibleName(label)
        self.maximize_button.setToolTip(label)

    def hit_target(self, window_position):
        point = self.mapFrom(self.window(), window_position)
        if not self.rect().contains(point):
            return None
        target = self.childAt(point)
        if isinstance(target, QToolButton):
            return target
        # The brand label keeps its existing click interaction.
        if target is not None and target.objectName() == "brandTitle":
            return target
        return self


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
    ]


class WindowsWindowFrame:
    WM_NCCALCSIZE = 0x0083
    WM_NCHITTEST = 0x0084
    WM_SIZING = 0x0214
    HTCLIENT = 1
    HTCAPTION = 2
    SW_RESTORE = 9
    _RESIZE_TARGETS = {
        (-1, 0): 10, (1, 0): 11,                        # Left, right
        (0, -1): 12, (-1, -1): 13, (1, -1): 14,        # Top and top corners
        (0, 1): 15, (-1, 1): 16, (1, 1): 17,           # Bottom and bottom corners
    }

    def __init__(self, window, title_bar):
        self.window = window
        self.title_bar = title_bar
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        for name, arguments in (
            ("SetWindowPos", (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT)),
            ("ScreenToClient", (wintypes.HWND, ctypes.POINTER(wintypes.POINT))),
            ("IsZoomed", (wintypes.HWND,)),
            ("ShowWindow", (wintypes.HWND, ctypes.c_int)),
            ("GetClientRect", (wintypes.HWND, ctypes.POINTER(wintypes.RECT))),
            ("GetMonitorInfoW", (wintypes.HANDLE, ctypes.POINTER(_MonitorInfo))),
        ):
            function = getattr(self.user32, name)
            function.argtypes = arguments
            function.restype = wintypes.BOOL
        self.user32.MonitorFromRect.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD)
        self.user32.MonitorFromRect.restype = wintypes.HANDLE

    def install(self):
        size = self.window.size()
        handle = int(self.window.winId())
        # SWP_FRAMECHANGED recalculates the client area without moving the window.
        flags = 0x0020 | 0x0010 | 0x0004 | 0x0002 | 0x0001
        self.user32.SetWindowPos(handle, None, 0, 0, 0, 0, flags)
        set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        set_attribute.restype = wintypes.LONG
        # Both skins use the same native frame. Windows handles rounding on restore.
        corners = wintypes.DWORD(2)  # DWMWCP_ROUND
        border = wintypes.DWORD(0xFFFFFFFF)  # DWMWA_COLOR_DEFAULT
        set_attribute(handle, 33, ctypes.byref(corners), ctypes.sizeof(corners))  # DWMWA_WINDOW_CORNER_PREFERENCE
        set_attribute(handle, 34, ctypes.byref(border), ctypes.sizeof(border))  # DWMWA_BORDER_COLOR
        self.window.resize(size)

    def restore_maximized(self):
        # Preserve Windows' saved restore bounds while Excel resizes its grid.
        self.user32.ShowWindow(int(self.window.winId()), self.SW_RESTORE)

    def handle_message(self, address):
        message = wintypes.MSG.from_address(int(address))
        if message.message == self.WM_NCCALCSIZE and message.wParam:
            if self.user32.IsZoomed(message.hWnd) and not self.window.isFullScreen():
                self._fit_work_area(wintypes.RECT.from_address(message.lParam))
            return 0
        if message.message == self.WM_NCHITTEST:
            return self._hit_test(message.hWnd, message.lParam)
        if message.message == self.WM_SIZING and self.window.skin == "excel":
            rect = wintypes.RECT.from_address(message.lParam)
            if self._snap_resize_rect(rect, message.wParam):
                return 1
        return None

    def _snap_resize_rect(self, rect, edge):
        if edge not in (3, 4, 5, 6, 7, 8):  # WMSZ_TOP through WMSZ_BOTTOMRIGHT.
            return False
        ratio = self.window.devicePixelRatioF()
        height = round((rect.bottom - rect.top) / ratio)
        snapped = round(self.window._snap_excel_window_height(height) * ratio)
        if edge in (3, 4, 5):
            rect.top = rect.bottom - snapped
        else:
            rect.bottom = rect.top + snapped
        return True

    def _fit_work_area(self, client):
        monitor = self.user32.MonitorFromRect(ctypes.byref(client), 2)
        info = _MonitorInfo()
        info.size = ctypes.sizeof(info)
        if self.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = info.work
            client.left = max(client.left, work.left)
            client.top = max(client.top, work.top)
            client.right = min(client.right, work.right)
            client.bottom = min(client.bottom, work.bottom)

    def _hit_test(self, handle, coordinates):
        if self.window.isFullScreen():
            return self.HTCLIENT
        point = wintypes.POINT(ctypes.c_short(coordinates & 0xffff).value,
                               ctypes.c_short((coordinates >> 16) & 0xffff).value)
        client = wintypes.RECT()
        if not (self.user32.ScreenToClient(handle, ctypes.byref(point)) and
                self.user32.GetClientRect(handle, ctypes.byref(client))):
            return None
        ratio = self.window.devicePixelRatioF()
        if not self.user32.IsZoomed(handle):
            margin = round(6 * ratio)
            horizontal = -1 if point.x < margin else int(point.x >= client.right - margin)
            vertical = -1 if point.y < margin else int(point.y >= client.bottom - margin)
            edge = self._RESIZE_TARGETS.get((horizontal, vertical))
            if edge is not None:
                return edge
        local = QPoint(int(point.x / ratio), int(point.y / ratio))
        if self.title_bar.hit_target(local) is self.title_bar:
            return self.HTCAPTION
        return self.HTCLIENT
