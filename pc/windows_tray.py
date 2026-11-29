"""Small native Windows tray host; no third-party runtime packages."""
import ctypes
from collections import deque
from ctypes import wintypes
import hashlib
import os


OPEN_MESSAGE = 0x8002
TRAY_MESSAGE = 0x8001


def instance_identity(config):
    value = f"{os.path.normcase(str(config.private_dir))}|{config.port}"
    return "UpscaleBridge." + hashlib.sha256(value.encode()).hexdigest()[:20]


class SingleInstance:
    def __init__(self, identity):
        self.identity, self.handle, self.already_running = identity, None, False
        if os.name != "nt":
            return
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        self.handle = self.kernel.CreateMutexW(None, False, "Local\\" + identity)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.already_running = ctypes.get_last_error() == 183

    def show_existing(self, settings=False):
        return self.request_existing(2 if settings else 1)

    def request_existing(self, action):
        if os.name != "nt":
            return False
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user.FindWindowW.restype = wintypes.HWND
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        user.PostMessageW.restype = wintypes.BOOL
        window = user.FindWindowW(self.identity, "Upscale Bridge tray")
        if not window:
            return False
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetWindowThreadProcessId.restype = wintypes.DWORD
        user.AllowSetForegroundWindow.argtypes, user.AllowSetForegroundWindow.restype = [wintypes.DWORD], wintypes.BOOL
        process = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(process))
        if process.value and action != 3:
            user.AllowSetForegroundWindow(process.value)
        return bool(user.PostMessageW(window, OPEN_MESSAGE, action, 0))

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class WindowsTray:
    """Hidden native window shares Tk's main-thread Windows message loop."""
    def __init__(self, root, identity, icon_path, show, settings, quit_app):
        if os.name != "nt":
            raise OSError("The notification-area icon requires Windows")
        self.root, self.identity = root, identity
        self.actions = {1: show, 2: settings, 3: quit_app}
        self.pending = deque()
        self.dispatch_timer = None
        self.closed = False
        self.menu_pending = False
        self.version4 = False
        self.hwnd, self.hicon, self.registered, self.added = None, None, False, False
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

        class WindowClass(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", self.WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

        class Guid(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class NotifyIcon(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                        ("dwInfoFlags", wintypes.DWORD), ("guidItem", Guid), ("hBalloonIcon", wintypes.HICON)]

        self.WindowClass, self.NotifyIcon = WindowClass, NotifyIcon
        self._bind_functions()
        self.callback = self.WNDPROC(self._window_proc)
        self.hinstance = self.kernel.GetModuleHandleW(None)
        self.taskbar_created = self.user.RegisterWindowMessageW("TaskbarCreated")
        try:
            self.hicon = self.user.LoadImageW(None, str(icon_path), 1, 32, 32, 0x0010)
            if not self.hicon:
                raise ctypes.WinError(ctypes.get_last_error())
            klass = WindowClass()
            klass.cbSize, klass.lpfnWndProc = ctypes.sizeof(WindowClass), self.callback
            klass.hInstance, klass.lpszClassName, klass.hIcon = self.hinstance, identity, self.hicon
            if not self.user.RegisterClassExW(ctypes.byref(klass)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.registered = True
            self.hwnd = self.user.CreateWindowExW(0, identity, "Upscale Bridge tray", 0, 0, 0, 0, 0, None, None, self.hinstance, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._add_icon()
            self.dispatch_timer = root.after(50, self._dispatch_pending)
        except Exception:
            self.destroy()
            raise

    def _bind_functions(self):
        u, s, k = self.user, self.shell, self.kernel
        k.GetModuleHandleW.argtypes, k.GetModuleHandleW.restype = [wintypes.LPCWSTR], wintypes.HMODULE
        u.RegisterWindowMessageW.argtypes, u.RegisterWindowMessageW.restype = [wintypes.LPCWSTR], wintypes.UINT
        u.LoadImageW.argtypes, u.LoadImageW.restype = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.HANDLE
        u.RegisterClassExW.argtypes, u.RegisterClassExW.restype = [ctypes.POINTER(self.WindowClass)], wintypes.ATOM
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                     wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        u.CreateWindowExW.restype = wintypes.HWND
        u.DefWindowProcW.argtypes, u.DefWindowProcW.restype = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t
        s.Shell_NotifyIconW.argtypes, s.Shell_NotifyIconW.restype = [wintypes.DWORD, ctypes.POINTER(self.NotifyIcon)], wintypes.BOOL
        u.CreatePopupMenu.argtypes, u.CreatePopupMenu.restype = [], wintypes.HMENU
        u.AppendMenuW.argtypes, u.AppendMenuW.restype = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR], wintypes.BOOL
        u.GetCursorPos.argtypes, u.GetCursorPos.restype = [ctypes.POINTER(wintypes.POINT)], wintypes.BOOL
        u.SetForegroundWindow.argtypes, u.SetForegroundWindow.restype = [wintypes.HWND], wintypes.BOOL
        u.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
        u.TrackPopupMenu.restype = wintypes.UINT
        u.PostMessageW.argtypes, u.PostMessageW.restype = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], wintypes.BOOL
        u.DestroyMenu.argtypes, u.DestroyMenu.restype = [wintypes.HMENU], wintypes.BOOL
        u.DestroyWindow.argtypes, u.DestroyWindow.restype = [wintypes.HWND], wintypes.BOOL
        u.DestroyIcon.argtypes, u.DestroyIcon.restype = [wintypes.HICON], wintypes.BOOL
        u.UnregisterClassW.argtypes, u.UnregisterClassW.restype = [wintypes.LPCWSTR, wintypes.HINSTANCE], wintypes.BOOL

    def _data(self):
        data = self.NotifyIcon()
        data.cbSize, data.hWnd, data.uID = ctypes.sizeof(data), self.hwnd, 1
        data.uFlags, data.uCallbackMessage, data.hIcon = 0x01 | 0x02 | 0x04, TRAY_MESSAGE, self.hicon
        data.szTip = "Upscale Bridge · PC processing engine"
        return data

    def _add_icon(self):
        data = self._data()
        if not self.shell.Shell_NotifyIconW(0, ctypes.byref(data)):
            raise OSError("Windows could not add the Upscale Bridge notification icon")
        self.added = True
        data.uVersion = 4
        self.version4 = bool(self.shell.Shell_NotifyIconW(4, ctypes.byref(data)))

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == self.taskbar_created:
            self.pending.append("restore-icon")
            return 0
        if message == OPEN_MESSAGE:
            self.pending.append(wparam if wparam in self.actions else 1)
            return 0
        if message == TRAY_MESSAGE:
            event = lparam & 0xFFFF
            # Use the negotiated notification protocol. Accepting both the
            # legacy right-button event and v4 context event can queue two
            # modal menus for one gesture, even while the first is open.
            menu_event = 0x007B if self.version4 else 0x0205
            if event == menu_event:
                if not self.menu_pending:
                    self.menu_pending = True
                    self.pending.append("menu")
            elif event in (0x0400, 0x0401, 0x0203):  # Click, keyboard selection, double click.
                self.pending.append(1)
            return 0
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _dispatch_pending(self):
        # Never re-enter Tcl/Tk from a ctypes WNDPROC. Windows dispatches it
        # inside Tcl's event loop, outside tkinter's normal callback boundary;
        # even root.after() there can abort pythonw in the C runtime.
        self.dispatch_timer = None
        while self.pending and not self.closed:
            action = self.pending.popleft()
            if action == "menu":
                try:
                    self._menu()
                finally:
                    self.menu_pending = False
            elif action == "restore-icon":
                try:
                    self._add_icon()
                except OSError:
                    self.actions[1]()
            else:
                self.actions.get(action, self.actions[1])()
        if not self.closed:
            self.dispatch_timer = self.root.after(50, self._dispatch_pending)

    def _menu(self):
        menu = self.user.CreatePopupMenu()
        try:
            self.user.AppendMenuW(menu, 0, 1, "Show Upscale Bridge")
            self.user.AppendMenuW(menu, 0, 2, "Settings")
            self.user.AppendMenuW(menu, 0x0800, 0, None)
            self.user.AppendMenuW(menu, 0, 3, "Exit")
            point = wintypes.POINT()
            self.user.GetCursorPos(ctypes.byref(point))
            self.user.SetForegroundWindow(self.hwnd)
            # TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON: one command path,
            # returned after the native modal loop, then dispatched by Tk.
            command = self.user.TrackPopupMenu(menu, 0x0100 | 0x0080 | 0x0002, point.x, point.y, 0, self.hwnd, None)
            self.user.PostMessageW(self.hwnd, 0, 0, 0)
            if command in self.actions:
                # A chosen action takes precedence over shell callbacks that
                # arrived inside TrackPopupMenu. Exit must not wait for another
                # popup or show/settings request before starting shutdown.
                self.pending.appendleft(command)
        finally:
            self.user.DestroyMenu(menu)

    def destroy(self):
        self.closed = True
        if self.dispatch_timer is not None:
            self.root.after_cancel(self.dispatch_timer)
            self.dispatch_timer = None
        self.pending.clear()
        if self.added and self.hwnd:
            data = self._data()
            self.shell.Shell_NotifyIconW(2, ctypes.byref(data))
            self.added = False
        if self.hwnd:
            self.user.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self.registered:
            self.user.UnregisterClassW(self.identity, self.hinstance)
            self.registered = False
        if self.hicon:
            self.user.DestroyIcon(self.hicon)
            self.hicon = None
