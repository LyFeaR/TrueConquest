import ctypes
import unittest
from unittest.mock import patch

import win32_overlay


class FakeWindll:
    """Mock simples do ctypes.windll com registro de chamadas."""

    def __init__(self):
        self.user32 = FakeUser32()
        self.shell32 = FakeShell32()
        self.dwmapi = FakeDwmApi()
        self.user32._is_test_backend = True
        self.shell32._is_test_backend = True


class FakeUser32:
    def __init__(self):
        self.GetWindowLongW_calls = []
        self.SetWindowLongW_calls = []
        self.GetWindowLongPtrW_calls = []
        self.SetWindowLongPtrW_calls = []
        self.SetWindowPos_calls = []
        self.GetAncestor_calls = []
        self.GetForegroundWindow_calls = []
        self.ShowWindow_calls = []
        self.IsWindow_calls = []
        self.IsWindowVisible_calls = []
        self.IsIconic_calls = []
        self.GetWindow_calls = []
        self.GetWindowRect_calls = []
        self.GetClassNameW_calls = []
        self.GetWindowThreadProcessId_calls = []
        self.MonitorFromWindow_calls = []
        self.GetMonitorInfoW_calls = []

        self._get_window_long_result = 0
        self._set_window_long_result = 1
        self._set_window_pos_result = 1
        self._get_ancestor_result = 0
        self._ancestor_results = {}
        self._window_chain = []
        self._get_foreground_result = 0
        self._is_window_result = True
        self._is_window_visible_result = True
        self._is_iconic_result = False
        self._get_window_result = None  # GW_HWNDPREV chain (None = fim)
        self._get_window_rect_result = True
        self._rect = (0, 0, 100, 100)
        self._class_name = "OverlayClass"
        self._process_id = 1234
        self._monitor_result = 1
        self._monitor_info_result = True
        self._monitor_rect = (0, 0, 1920, 1080)
        self.raise_on_set_long = False
        self.raise_on_set_window_pos = False

    def GetWindowLongW(self, hwnd, index):
        self.GetWindowLongW_calls.append((hwnd, index))
        return self._get_window_long_result

    def SetWindowLongW(self, hwnd, index, value):
        self.SetWindowLongW_calls.append((hwnd, index, value))
        if self.raise_on_set_long:
            return 0
        return self._set_window_long_result

    def GetWindowLongPtrW(self, hwnd, index):
        self.GetWindowLongPtrW_calls.append((hwnd, index))
        return self._get_window_long_result

    def SetWindowLongPtrW(self, hwnd, index, value):
        self.SetWindowLongPtrW_calls.append((hwnd, index, value))
        if self.raise_on_set_long:
            return 0
        return self._set_window_long_result

    def SetWindowPos(self, hwnd, hwnd_insert_after, x, y, cx, cy, flags):
        self.SetWindowPos_calls.append(
            (hwnd, hwnd_insert_after, x, y, cx, cy, flags)
        )
        if self.raise_on_set_window_pos:
            return 0
        return self._set_window_pos_result

    def GetAncestor(self, hwnd, flags):
        self.GetAncestor_calls.append((hwnd, flags))
        return self._ancestor_results.get(hwnd, self._get_ancestor_result)

    def ShowWindow(self, hwnd, command):
        self.ShowWindow_calls.append((hwnd, command))
        return True

    def IsWindow(self, hwnd):
        self.IsWindow_calls.append(hwnd)
        return self._is_window_result

    def IsWindowVisible(self, hwnd):
        self.IsWindowVisible_calls.append(hwnd)
        return self._is_window_visible_result

    def IsIconic(self, hwnd):
        self.IsIconic_calls.append(hwnd)
        return self._is_iconic_result

    def GetWindow(self, hwnd, cmd):
        self.GetWindow_calls.append((hwnd, cmd))
        if self._window_chain:
            if hwnd in self._window_chain:
                index = self._window_chain.index(hwnd)
                return (
                    self._window_chain[index + 1]
                    if index + 1 < len(self._window_chain)
                    else None
                )
        return self._get_window_result

    def GetWindowRect(self, hwnd, rect_ptr):
        self.GetWindowRect_calls.append(hwnd)
        if self._get_window_rect_result and hasattr(rect_ptr, "_obj"):
            left, top, right, bottom = self._rect
            rect_ptr._obj.left = left
            rect_ptr._obj.top = top
            rect_ptr._obj.right = right
            rect_ptr._obj.bottom = bottom
        return self._get_window_rect_result

    def GetClassNameW(self, hwnd, buf, size):
        self.GetClassNameW_calls.append(hwnd)
        buf.value = self._class_name
        return len(self._class_name)

    def GetWindowThreadProcessId(self, hwnd, pid_ptr):
        self.GetWindowThreadProcessId_calls.append(hwnd)
        if hasattr(pid_ptr, "_obj"):
            pid_ptr._obj.value = self._process_id
        return self._process_id

    def MonitorFromWindow(self, hwnd, flags):
        self.MonitorFromWindow_calls.append((hwnd, flags))
        return self._monitor_result

    def GetMonitorInfoW(self, hmonitor, mi_ptr):
        self.GetMonitorInfoW_calls.append(hmonitor)
        if self._monitor_info_result and hasattr(mi_ptr, "_obj"):
            left, top, right, bottom = self._monitor_rect
            mi_ptr._obj.cbSize = ctypes.sizeof(ctypes.create_string_buffer(64))
            mi_ptr._obj.rcMonitor.left = left
            mi_ptr._obj.rcMonitor.top = top
            mi_ptr._obj.rcMonitor.right = right
            mi_ptr._obj.rcMonitor.bottom = bottom
        return self._monitor_info_result

    def GetForegroundWindow(self):
        self.GetForegroundWindow_calls.append(True)
        return self._get_foreground_result


class FakeDwmApi:
    def __init__(self):
        self.DwmGetWindowAttribute_calls = []
        self._available = True
        self._hr = 0  # S_OK
        self._cloaked = 0

    def DwmGetWindowAttribute(self, hwnd, dwAttribute, pvAttribute, cbAttribute):
        self.DwmGetWindowAttribute_calls.append(
            (hwnd, dwAttribute, cbAttribute)
        )
        if not self._available:
            raise OSError("dwmapi nao disponivel")
        if self._hr == 0 and hasattr(pvAttribute, "_obj"):
            pvAttribute._obj.value = self._cloaked
        return self._hr


class FakeShell32:
    def __init__(self):
        self.SHQueryUserNotificationState_calls = []
        # HRESULT: 0 == S_OK (sucesso). Nunca bool(hr).
        self._result = 0
        self._state_value = 0

    def SHQueryUserNotificationState(self, state_ptr):
        self.SHQueryUserNotificationState_calls.append(state_ptr)
        if self._result == 0:  # S_OK
            if hasattr(state_ptr, "_obj"):
                state_ptr._obj.value = self._state_value
            elif hasattr(state_ptr, "contents"):
                state_ptr.contents.value = self._state_value
            return 0  # S_OK
        return self._result  # codigo de erro (HRESULT != 0)


def _patch_windll():
    fake = FakeWindll()
    # Injeção explícita; não depende de ctypes.windll nem do estado dos caches.
    backend_patch = patch.object(win32_overlay, "_backend_override", fake)
    return backend_patch, fake


class Win32OverlayTests(unittest.TestCase):
    def setUp(self):
        self._previous_backend_override = win32_overlay._backend_override
        self._previous_dll_cache = (
            win32_overlay._user32,
            win32_overlay._shell32,
            win32_overlay._dwmapi,
        )
        # Evita que um override deixado por outro consumidor interfira neste teste.
        win32_overlay._backend_override = None

    def tearDown(self):
        win32_overlay._backend_override = self._previous_backend_override
        (
            win32_overlay._user32,
            win32_overlay._shell32,
            win32_overlay._dwmapi,
        ) = self._previous_dll_cache

    def test_injected_backend_wins_over_preexisting_dll_cache_on_windows(self):
        windll_patch, fake = _patch_windll()
        cached_user32 = object()
        cached_shell32 = object()
        cached_dwmapi = object()
        win32_overlay._user32 = cached_user32
        win32_overlay._shell32 = cached_shell32
        win32_overlay._dwmapi = cached_dwmapi
        fake.user32._get_foreground_result = 4242
        fake.shell32._state_value = 1

        with windll_patch, patch.object(win32_overlay, "_is_windows", return_value=True), patch(
            "sys.platform", "win32"
        ):
            self.assertEqual(win32_overlay.get_foreground_window(), 4242)
            self.assertEqual(win32_overlay.get_notification_state(), 1)
            win32_overlay.ensure_topmost(9999)

        self.assertEqual(fake.user32.GetForegroundWindow_calls, [True])
        self.assertEqual(len(fake.shell32.SHQueryUserNotificationState_calls), 1)
        self.assertEqual(len(fake.user32.SetWindowPos_calls), 1)
        # Caches preexistem e não são usados nem sobrescritos pelo backend injetado.
        self.assertIs(win32_overlay._user32, cached_user32)
        self.assertIs(win32_overlay._shell32, cached_shell32)
        self.assertIs(win32_overlay._dwmapi, cached_dwmapi)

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
        self.assertTrue(len(fake.user32.GetWindowLongPtrW_calls) >= 1)
        self.assertTrue(len(fake.user32.SetWindowLongPtrW_calls) >= 1)
        written_style = fake.user32.SetWindowLongPtrW_calls[-1][2]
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
        written_style = fake.user32.SetWindowLongPtrW_calls[-1][2]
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
        written_style = fake.user32.SetWindowLongPtrW_calls[-1][2]
        written_style = written_style.value
        self.assertFalse(written_style & win32_overlay.WS_EX_TRANSPARENT)

    def test_apply_overlay_styles_handles_set_window_long_failure(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        fake.user32.raise_on_set_long = True
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ), patch.object(win32_overlay, "_get_last_error", return_value=5):
            win32_overlay.apply_overlay_styles(hwnd)
        self.assertEqual(len(fake.user32.SetWindowPos_calls), 0)

    def test_apply_overlay_styles_preserves_topmost_bit(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = win32_overlay.WS_EX_TOPMOST
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.apply_overlay_styles(9999)
        written = fake.user32.SetWindowLongPtrW_calls[-1][2].value
        self.assertTrue(written & win32_overlay.WS_EX_TOPMOST)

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
        self.assertEqual(len(fake.user32.SetWindowLongPtrW_calls), 0)
        self.assertEqual(len(fake.user32.SetWindowPos_calls), 0)

    def test_set_click_through_delegates_to_apply_overlay_styles(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.set_click_through(hwnd, True)
        written_style = fake.user32.SetWindowLongPtrW_calls[-1][2]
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
        fake.shell32._result = 0  # S_OK
        fake.shell32._state_value = win32_overlay.QUNS_RUNNING_D3D_FULL_SCREEN
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertTrue(result)
        self.assertTrue(len(fake.shell32.SHQueryUserNotificationState_calls) >= 1)

    def test_is_exclusive_fullscreen_false_when_state_differs(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = 0  # S_OK
        fake.shell32._state_value = 0
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_exclusive_fullscreen()
        self.assertFalse(result)

    def test_is_exclusive_fullscreen_false_when_api_fails(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = 1  # HRESULT de erro (nao S_OK)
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


    def test_hwnd_topmost_constants_64bit(self):
        self.assertEqual(
            win32_overlay.HWND_TOPMOST.value,
            (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1,
        )
        self.assertEqual(
            win32_overlay.HWND_NOTOPMOST.value,
            (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 2,
        )

    def test_ensure_topmost_passes_hwnd_topmost(self):
        windll_patch, fake = _patch_windll()
        hwnd = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            win32_overlay.ensure_topmost(hwnd)
        self.assertTrue(len(fake.user32.SetWindowPos_calls) >= 1)
        self.assertEqual(
            fake.user32.SetWindowPos_calls[-1][1], win32_overlay.HWND_TOPMOST
        )

    def test_is_window_above_true_when_target_is_above(self):
        windll_patch, fake = _patch_windll()
        fake.user32._is_window_result = True
        fake.user32._ancestor_results.update({1000: 1000, 2000: 2000})
        fake.user32._window_chain = [1000, 2000]
        overlay = 1000
        target = 2000
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_window_above(target, overlay)
        self.assertTrue(result)

    def test_is_window_above_false_when_target_is_below(self):
        windll_patch, fake = _patch_windll()
        fake.user32._is_window_result = True
        fake.user32._ancestor_results.update({1000: 1000, 2000: 2000})
        fake.user32._window_chain = [1000]
        overlay = 1000
        target = 2000
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_window_above(target, overlay)
        self.assertFalse(result)

    def test_is_window_above_none_on_cycle(self):
        windll_patch, fake = _patch_windll()
        fake.user32._is_window_result = True
        fake.user32._ancestor_results.update({1000: 1000, 9999: 9999})
        fake.user32._window_chain = [1000, 3000, 1000]
        overlay = 1000
        target = 9999
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_window_above(target, overlay)
        self.assertIsNone(result)

    def test_is_window_above_none_when_limit_reached(self):
        windll_patch, fake = _patch_windll()
        fake.user32._ancestor_results.update({1000: 1000, 2000: 2000})
        fake.user32._window_chain = [1000] + list(range(3000, 3500))
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_window_above(2000, 1000)
        self.assertIsNone(result)

    def test_is_window_above_none_when_invalid_hwnd(self):
        windll_patch, fake = _patch_windll()
        fake.user32._is_window_result = False
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.is_window_above(9999, 1000)
        self.assertIsNone(result)

    def test_has_topmost_style_true(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = win32_overlay.WS_EX_TOPMOST
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.has_topmost_style(9999)
        self.assertTrue(result)

    def test_has_topmost_style_none_on_api_failure(self):
        windll_patch, fake = _patch_windll()
        fake.user32.GetWindowLongPtrW = None
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.has_topmost_style(9999)
        self.assertIsNone(result)

    def test_has_topmost_style_false(self):
        windll_patch, fake = _patch_windll()
        fake.user32._get_window_long_result = 0
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.has_topmost_style(9999)
        self.assertFalse(result)


    def test_get_notification_state_returns_quns_values(self):
        windll_patch, fake = _patch_windll()
        for state in range(1, 8):
            fake.shell32._result = 0  # S_OK
            fake.shell32._state_value = state
            with windll_patch, patch.object(
                win32_overlay, "_is_windows", return_value=True
            ):
                result = win32_overlay.get_notification_state()
            self.assertEqual(result, state)

    def test_get_notification_state_none_on_hr_error(self):
        windll_patch, fake = _patch_windll()
        fake.shell32._result = 1  # HRESULT de erro (nao S_OK)
        fake.shell32._state_value = 3
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.get_notification_state()
        self.assertIsNone(result)

    def test_get_monitor_rect_for_window_negative_coordinates(self):
        windll_patch, fake = _patch_windll()
        fake.user32._monitor_result = 7
        fake.user32._monitor_rect = (-1920, 0, 0, 1080)  # monitor secundario esquerdo
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.get_monitor_rect_for_window(9999)
        self.assertEqual(result, (-1920, 0, 0, 1080))

    def test_get_monitor_rect_for_window_none_on_failure(self):
        windll_patch, fake = _patch_windll()
        fake.user32._monitor_result = 0  # sem monitor
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            result = win32_overlay.get_monitor_rect_for_window(9999)
        self.assertIsNone(result)

    def test_rate_limit_logs_same_api_hwnd_once(self):
        windll_patch, fake = _patch_windll()
        fake.user32.raise_on_set_window_pos = True  # falha sempre
        with windll_patch, patch.object(
            win32_overlay, "_is_windows", return_value=True
        ):
            with self.assertLogs(
                win32_overlay.logger, level="WARNING"
            ) as cm:
                win32_overlay.ensure_topmost(5555)
                win32_overlay.ensure_topmost(5555)  # mesma assinatura, nao duplica
        warnings = [r for r in cm.output if "SetWindowPos/HWND_TOPMOST" in r]
        self.assertEqual(len(warnings), 1)

    def test_rate_limit_logs_recovery_after_failure(self):
        win32_overlay._API_FAILED.clear()
        win32_overlay._API_LAST_LOG.clear()
        clock = [100.0]
        windll_patch, fake = _patch_windll()
        with patch.object(win32_overlay.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertLogs(win32_overlay.logger, level="WARNING") as cm:
                win32_overlay._note_api_result("MockApi", 77, False, 5)
            clock[0] += 11
            with self.assertLogs(win32_overlay.logger, level="INFO") as recovered:
                win32_overlay._note_api_result("MockApi", 77, True)
        self.assertTrue(any("MockApi falhou" in line for line in cm.output))
        self.assertTrue(any("MockApi recuperado" in line for line in recovered.output))

    def test_neutral_returns_on_non_windows(self):
        with patch.object(win32_overlay, "_is_windows", return_value=False):
            self.assertIsNone(win32_overlay.get_notification_state())
            self.assertFalse(win32_overlay.is_exclusive_fullscreen())
            self.assertIsNone(win32_overlay.get_foreground_window())
            self.assertIsNone(win32_overlay.has_topmost_style(1))
            self.assertIsNone(win32_overlay.is_window_above(1, 2))
            self.assertIsNone(win32_overlay.get_monitor_rect_for_window(1))
            self.assertIsNone(win32_overlay.get_window_debug_info(1))
            self.assertIsNone(win32_overlay.get_zorder_snapshot(1))
            # Nao deve levantar mesmo sem windll no Linux.
            win32_overlay.apply_overlay_styles(1)
            win32_overlay.ensure_topmost(1)
            win32_overlay.set_click_through(1, False)


if __name__ == "__main__":
    unittest.main()
