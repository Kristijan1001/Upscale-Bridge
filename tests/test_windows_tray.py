"""Tray popup requests must not postpone a chosen command behind another popup."""
from collections import deque
import os
from pathlib import Path
import unittest
from unittest.mock import Mock
import uuid

from pc.windows_tray import OPEN_MESSAGE, TRAY_MESSAGE, WindowsTray


def tray_host(version4=True):
    tray = WindowsTray.__new__(WindowsTray)
    tray.root = Mock()
    tray.user = Mock()
    tray.user.CreatePopupMenu.return_value = 123
    tray.user.TrackPopupMenu.return_value = 0
    tray.actions = {1: Mock(), 2: Mock(), 3: Mock()}
    tray.pending = deque()
    tray.dispatch_timer = None
    tray.closed = False
    tray.menu_pending = False
    tray.version4 = version4
    tray.taskbar_created = 0xC010
    tray.hwnd = 456
    return tray


def notify(tray, event):
    return tray._window_proc(tray.hwnd, TRAY_MESSAGE, 0, (1 << 16) | event)


class TrayCommandTests(unittest.TestCase):
    def test_version4_uses_one_context_menu_not_legacy_mouse_notification(self):
        tray = tray_host()
        notify(tray, 0x0205)  # Legacy right-button-up.
        notify(tray, 0x007B)  # Version 4 context menu.
        notify(tray, 0x007B)  # A duplicate while the request is queued.
        self.assertEqual(list(tray.pending), ["menu"])
        tray.root.after.assert_not_called()
        for action in tray.actions.values():
            action.assert_not_called()

    def test_legacy_fallback_uses_right_button_up(self):
        tray = tray_host(version4=False)
        notify(tray, 0x007B)
        notify(tray, 0x0205)
        self.assertEqual(list(tray.pending), ["menu"])

    def test_exit_runs_after_one_selection_even_with_nested_native_callbacks(self):
        tray = tray_host()
        calls = []

        def select_exit(*args):
            calls.append("popup")
            if calls.count("popup") > 1:
                self.fail("A duplicate popup blocked the first Exit selection")
            # TrackPopupMenu runs a native message loop; callbacks can arrive
            # before it returns. They must not requeue another modal popup.
            notify(tray, 0x0205)
            notify(tray, 0x007B)
            tray._window_proc(tray.hwnd, OPEN_MESSAGE, 1, 0)
            return 3

        tray.user.TrackPopupMenu.side_effect = select_exit
        tray.actions[3].side_effect = lambda: calls.append("exit")
        tray.actions[1].side_effect = lambda: calls.append("show")
        notify(tray, 0x007B)
        tray._dispatch_pending()
        self.assertEqual(calls, ["popup", "exit", "show"])
        tray.actions[3].assert_called_once()
        tray.user.DestroyMenu.assert_called_once_with(123)
        self.assertFalse(tray.menu_pending)
        tray.root.after.assert_called_once()

    def test_cancel_allows_a_later_popup_without_invoking_an_action(self):
        tray = tray_host()
        for _ in range(2):
            notify(tray, 0x007B)
            tray._dispatch_pending()
        self.assertEqual(tray.user.TrackPopupMenu.call_count, 2)
        self.assertEqual(tray.user.DestroyMenu.call_count, 2)
        for action in tray.actions.values():
            action.assert_not_called()
        self.assertFalse(tray.menu_pending)

    @unittest.skipUnless(os.name == "nt", "Native notification callbacks require Windows")
    def test_native_window_callbacks_still_dispatch_quit_through_tk(self):
        # An isolated withdrawn test window. No engine, real popup, input
        # automation, foreground activation or production window is involved.
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        calls = []
        tray = None
        try:
            tray = WindowsTray(root, "BridgeTrayTest." + uuid.uuid4().hex,
                               Path(__file__).resolve().parents[1] / "assets" / "upscale-bridge.ico",
                               lambda: calls.append("show"), lambda: calls.append("settings"),
                               lambda: calls.append("exit"))
            native_version4 = tray.version4

            def menu():
                calls.append("menu")
                # Synchronous delivery proves the ctypes callback only queues:
                # Tk and application actions stay outside this native stack.
                tray._window_proc(tray.hwnd, TRAY_MESSAGE, 0, (1 << 16) | 0x007B)
                self.assertEqual(calls, ["menu"])
                tray.pending.appendleft(3)

            tray._menu = menu
            for event in (0x0205, 0x007B, 0x007B):
                tray.user.PostMessageW(tray.hwnd, TRAY_MESSAGE, 0, (1 << 16) | event)
            root.after(300, root.quit)
            root.mainloop()
            self.assertTrue(native_version4, "The native shell must accept version 4 for this callback proof")
            self.assertEqual(calls, ["menu", "exit"])
        finally:
            if tray is not None:
                tray.destroy()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
