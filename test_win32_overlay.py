import ctypes
import os
import unittest
from unittest.mock import patch

import win32_overlay


class FakeWindll:
    """Mock simples do ctypes.windll com registro de chamadas."""

    def __init__(self):
        self.user32 = FakeUser32()
        self.shell32 = FakeShell32()


class FakeUser32:
    def __init__(self):
        self.GetWindowLongW_calls = []
        self.SetWindowLongW_calls = []
        self.SetWindowPos_calls = []
        self.GetAncestor_calls = []
        self.GetForegroundWindow_calls = []
        self._get_window_long_result = 0
        self._set_window_long_result = 1
        self._set_window_pos_result = 1
        self._get_ancestor_result = 0
        self._get_foreground_result = 0
        self.raise_on_set_long = False

    def GetWindowLongW(self, hwnd, index):
        self.GetWindowLongW_calls.append((hwnd, index))
        return self._get_window_long_result

    def SetWindowLongW(self, hwnd, index, value):
        self.SetWindowLongW_calls.append((hwnd, index, value))
        if self.raise_on_set_long:
            ctypes.set_last_error(5)
            return 0
        return self._set_window_long_result

    def SetWindowPos(self, hwnd, hwnd_insert_after, x, y, cx, cy, flags):
        self.SetWindowPos_calls.append(
            (hwnd, hwnd_insert_after, x, y, cx, cy, flags)
        )
        return self._set_window_pos_result

    def GetAncestor(self, hwnd, flags):
        self.GetAncestor_calls.append((hwnd, flags))
        return self._get_ancestor_result

    def GetForegroundWindow(self):
        self.GetForegroundWindow_calls.append(True)
        return self._get_foreground_result


class FakeShell32:
    def __init__(self):
        self.SHQueryUserNotificationState_calls = []
        self._result = True
        self._state_value = 0

    def SHQueryUserNotificationState(self, state_ptr):
        self.SHQueryUserNotificationState_calls.append(state_ptr)
        if self._result:
            # ctypes.byref() retorna um CArgObject com _obj apontando para o objeto original
            if hasattr(state_ptr, "_obj"):
                state_ptr._obj.value = self._state_value
            elif hasattr(state_ptr, "contents"):
                state_ptr.contents.value = self._state_value
            return True
        return False


def _patch_windll():
    fake = FakeWindll()
    if not hasattr(ctypes, "windll"):
        ctypes.windll = type("WindllNamespace", (), {})()
    windll_patch = patch.object(ctypes, "windll", fake)
    return windll_patch, fake


class Win32OverlayTests(unittest.TestCase):
    def test_get_overlay_hwnd_returns_none_on_non_windows(self):
        with patch.object(win32_overlay, "_is_windows", return_value=False):
            result = win32_overlay._get_overlay_hwnd(None)
        self.assertIsNone(result)

    def test_get_overlay_hwnd_uses_get_ancestor_ga_root(self):
        class FakeWindow:
            def update_idletasks(self):
                pass

            def winfo_id(self):
                return 1234

        windll_patch, fake = _patch_windll()
        fake.user32._get_ancestor_result = 5678
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay._get_overlay_hwnd(FakeWindow())
        self.assertEqual(result, 5678)
        self.assertEqual(fake.user32.GetAncestor_calls, [(1234, 2)])

    def test_get_overlay_hwnd_returns_none_when_get_ancestor_fails(self):
        class FakeWindow:
            def update_idletasks(self):
                pass

            def winfo_id(self):
                return 1234

        windll_patch, fake = _patch_windll()
        fake.user32._get_ancestor_result = 0
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay._get_overlay_hwnd(FakeWindow())
        self.assertIsNone(result)

    def test_apply_overlay_styles_preserves_and_modifies_exstyle(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0x00000100
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(hwnd)
        self.assertTrue(len(fake.user32.GetWindowLongW_calls) >= 1)
        self.assertTrue(len(fake.user32.SetWindowLongW_calls) >= 1)
        written_style = fake.user32.SetWindowLongW_calls[-1][2]
        written_style = written_style.value
        self.assertTrue(written_style & win32_overlay.WS_EX_NOACTIVATE)
        self.assertTrue(written_style & win32_overlay.WS_EX_TOOLWINDOW)
        self.assertTrue(written_style & win32_overlay.WS_EX_LAYERED)
        self.assertFalse(written_style & win32_overlay.WS_EX_APPWINDOW)
        self.assertFalse(written_style & win32_overlay.WS_EX_TRANSPARENT)
        self.assertTrue(len(fake.user32.SetWindowPos_calls) >= 1)
        last_pos = fake.user32.SetWindowPos_calls[-1]
        flags = last_pos[6]
        self.assertTrue(flags & win32_overlay.SWP_FRAMECHANGED)
        self.assertTrue(flags & win32_overlay.SWP_NOACTIVATE)
        self.assertTrue(flags & win32_overlay.SWP_NOMOVE)
        self.assertTrue(flags & win32_overlay.SWP_NOSIZE)
        self.assertTrue(flags & win32_overlay.SWP_NOZORDER)

    def test_apply_overlay_styles_click_through_adds_transparent(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(hwnd, click_through=True)
        written_style = fake.user32.SetWindowLongW_calls[-1][2]
        written_style = written_style.value
        self.assertTrue(written_style & win32_overlay.WS_EX_TRANSPARENT)

    def test_apply_overlay_styles_no_click_through_removes_transparent(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = win32_overlay.WS_EX_TRANSPARENT
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(hwnd, click_through=False)
        written_style = fake.user32.SetWindowLongW_calls[-1][2]
        written_style = written_style.value
        self.assertFalse(written_style & win32_overlay.WS_EX_TRANSPARENT)

    def test_apply_overlay_styles_handles_set_window_long_failure(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        fake.user32.raise_on_set_long = True
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(hwnd)

    def test_apply_overlay_styles_no_change_when_style_identical(self):
        windll_patch, fake = _patch_windll()
        desired = (
            win32_overlay.WS_EX_NOACTIVATE
            | win32_overlay.WS_EX_TOOLWINDOW
            | win32_overlay.WS_EX_LAYERED
        )
        fake.user32._get_window_long_result = desired
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(hwnd)
        self.assertEqual(len(fake.user32.SetWindowLongW_calls), 0)
        self.assertTrue(len(fake.user32.SetWindowPos_calls) >= 1)
        self.assertTrue(len(fake.user32.SetWindowPos_calls) >= 1)

    def test_set_click_through_delegates_to_apply_overlay_styles(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.set_click_through(hwnd, True)
        written_style = fake.user32.SetWindowLongW_calls[-1][2]
        written_style = written_style.value
        self.assertTrue(written_style & win32_overlay.WS_EX_TRANSPARENT)

    def test_ensure_topmost_uses_hwnd_topmost_and_noactivate(self):
        windll_patch, fake = _patch_windll()
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.ensure_topmost(hwnd)
        self.assertTrue(len(fake.user32.SetWindowPos_calls) >= 1)
        last_pos = fake.user32.SetWindowPos_calls[-1]
        self.assertEqual(last_pos[1], win32_overlay.HWND_TOPMOST)
        flags = last_pos[6]
        self.assertTrue(flags & win32_overlay.SWP_NOACTIVATE)
        self.assertTrue(flags & win32_overlay.SWP_NOMOVE)
        self.assertTrue(flags & win32_overlay.SWP_NOSIZE)

    def test_is_exclusive_fullscreen_true_when_state_matches(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = True
        fake.shell32._state_value = win32_overlay.QUNS_RUNNING_D3D_FULL_SCREEN
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertTrue(result)
        self.assertTrue(len(fake.shell32.SHQueryUserNotificationState_calls) >= 1)

    def test_is_exclusive_fullscreen_false_when_state_differs(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = True
        fake.shell32._state_value = 0
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertFalse(result)

    def test_is_exclusive_fullscreen_false_when_api_fails(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = False
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertFalse(result)

    def test_is_exclusive_fullscreen_false_on_non_windows(self):
        with patch.object(win32_overlay, "_is_windows", return_value=False):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertFalse(result)

    def test_get_foreground_window_returns_none_on_non_windows(self):
        with patch.object(win32_overlay, "_is_windows", return_value=False):
            result = win32_overlay.get_foreground_window()
        self.assertIsNone(result)

    def test_get_foreground_window_returns_hwnd(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_foreground_result = 4242
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.get_foreground_window()
        self.assertEqual(result, 4242)

    def test_get_foreground_window_returns_none_when_zero(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_foreground_result = 0
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.get_foreground_window()
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
