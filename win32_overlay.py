import ctypes
import logging
import os
from ctypes import wintypes

logger = logging.getLogger("trueconquest.win32_overlay")


# ---------------------------------------------------------------------------
# Constantes do Windows
# ---------------------------------------------------------------------------
GWL_EXSTYLE = -20
GA_ROOT = 2

WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

HWND_TOPMOST = wintypes.HWND(-1)

SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

QUNS_RUNNING_D3D_FULL_SCREEN = 3


# ---------------------------------------------------------------------------
# Detecção de plataforma
# ---------------------------------------------------------------------------
def _is_windows() -> bool:
    return os.name == "nt"


# ---------------------------------------------------------------------------
# Tipagem explícica das funções Win32 (segura para Python 64-bit)
# ---------------------------------------------------------------------------
def _typed_user32_functions() -> None:
    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    )
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetAncestor.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND


def _typed_shell32_functions() -> None:
    shell32 = ctypes.windll.shell32
    shell32.SHQueryUserNotificationState.argtypes = (
        ctypes.POINTER(ctypes.c_ulong),
    )
    shell32.SHQueryUserNotificationState.restype = wintypes.BOOL


# Aplica tipagem apenas no Windows (ctypes.windll não existe em outras plataformas).
if _is_windows():
    _typed_user32_functions()
    _typed_shell32_functions()


# ---------------------------------------------------------------------------
# Funções auxiliares
# ---------------------------------------------------------------------------
def _get_overlay_hwnd(window) -> int | None:
    if not _is_windows():
        return None
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetAncestor(window.winfo_id(), GA_ROOT)
        if not hwnd:
            return None
        return int(hwnd)
    except Exception:
        logger.debug("Falha ao obter HWND do overlay", exc_info=True)
        return None


def apply_overlay_styles(hwnd: int, *, click_through: bool = False) -> None:
    if not _is_windows():
        return
    try:
        user32 = ctypes.windll.user32
        hwnd_typed = wintypes.HWND(hwnd)
        current = user32.GetWindowLongW(hwnd_typed, GWL_EXSTYLE)
        style = current
        style |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED
        style &= ~WS_EX_APPWINDOW
        if click_through:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        if style != current:
            if hasattr(ctypes, "set_last_error"):
                ctypes.set_last_error(0)
            previous = user32.SetWindowLongW(
                hwnd_typed, GWL_EXSTYLE, ctypes.c_long(style)
            )
            if (
                previous == 0
                and hasattr(ctypes, "get_last_error")
                and ctypes.get_last_error()
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        user32.SetWindowPos(
            hwnd_typed,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        logger.debug("Falha ao aplicar estilos do overlay", exc_info=True)


def set_click_through(hwnd: int, enabled: bool) -> None:
    apply_overlay_styles(hwnd, click_through=enabled)


def ensure_topmost(hwnd: int) -> None:
    if not _is_windows():
        return
    try:
        user32 = ctypes.windll.user32
        hwnd_typed = wintypes.HWND(hwnd)
        user32.SetWindowPos(
            hwnd_typed,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        logger.debug("Falha ao garantir topmost do overlay", exc_info=True)


def is_exclusive_fullscreen() -> bool:
    if not _is_windows():
        return False
    try:
        shell32 = ctypes.windll.shell32
        state = ctypes.c_ulong(0)
        if not shell32.SHQueryUserNotificationState(ctypes.byref(state)):
            return False
        return state.value == QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        logger.debug("Falha ao consultar estado de notificação do usuário", exc_info=True)
        return False


def get_foreground_window() -> int | None:
    if not _is_windows():
        return None
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return None
        return int(hwnd)
    except Exception:
        logger.debug("Falha ao obter janela em primeiro plano", exc_info=True)
        return None
