import ctypes
import logging
import os
import time
from ctypes import wintypes

logger = logging.getLogger("trueconquest.win32_overlay")


# ---------------------------------------------------------------------------
# Constantes do Windows
# ---------------------------------------------------------------------------
GWL_EXSTYLE = -20
GWL_STYLE = -16
GA_ROOT = 2
GW_HWNDPREV = 3

WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008

WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000

HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)

SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

QUNS_RUNNING_D3D_FULL_SCREEN = 3

DWMWA_CLOAKED = 14

MONITOR_DEFAULTTONULL = 0

# HRESULT (SUCCEEDED/FAILED). S_OK == 0.
HRESULT = ctypes.c_long
S_OK = 0

# Rate-limit de logs de falha Win32: mesma assinatura (api, hwnd, erro) no
# maximo 1 vez a cada 10 s, com registro de recuperacao ao voltar a funcionar.
_API_FAILED: dict[tuple[str, int, int | str | None], bool] = {}
_API_LAST_LOG: dict[tuple[str, int, int | str | None], float] = {}
_API_LOG_INTERVAL = 10.0


# ---------------------------------------------------------------------------
# Detecção de plataforma
# ---------------------------------------------------------------------------
def _is_windows() -> bool:
    return os.name == "nt"


# ---------------------------------------------------------------------------
# Carregamento lazy e tipagem explícica das funções Win32 (segura 64-bit)
# ---------------------------------------------------------------------------
_user32 = None
_shell32 = None
_dwmapi = None
# Backend explicito de injecao (principalmente testes). Tem prioridade sobre
# caches e carregamento nativo para nunca escapar para DLLs reais.
_backend_override = None


def _declare_function(function, argtypes, restype) -> None:
    """Declara assinatura ctypes sem exigir metadados em callables de teste."""
    try:
        function.argtypes = argtypes
        function.restype = restype
    except (AttributeError, TypeError):
        pass


def _load_user32():
    global _user32
    if _backend_override is not None:
        return _backend_override.user32
    windll = getattr(ctypes, "windll", None)
    test_user32 = getattr(windll, "user32", None) if windll is not None else None
    if getattr(_user32, "_is_test_backend", False) and _user32 is not test_user32:
        _user32 = None
    if _user32 is None:
        if not _is_windows() and windll is None:
            return None
        dll = None
        if _is_windows() and hasattr(ctypes, "WinDLL"):
            try:
                dll = ctypes.WinDLL("user32.dll", use_last_error=True)
            except OSError:
                dll = None
        if dll is None:
            dll = getattr(windll, "user32", None) if windll is not None else None
        if dll is None:
            return None
        _user32 = dll
        # O fallback de 32-bit usa a mesma largura de ponteiro que LONG_PTR.
        _declare_function(
            _user32.GetWindowLongW,
            (wintypes.HWND, ctypes.c_int),
            ctypes.c_ssize_t,
        )
        _declare_function(
            _user32.SetWindowLongW,
            (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t),
            ctypes.c_ssize_t,
        )
        if hasattr(_user32, "GetWindowLongPtrW"):
            # LONG_PTR usa tamanho de ponteiro tanto no Get quanto no Set.
            _declare_function(
                _user32.GetWindowLongPtrW,
                (wintypes.HWND, ctypes.c_int),
                ctypes.c_ssize_t,
            )
            _declare_function(
                _user32.SetWindowLongPtrW,
                (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t),
                ctypes.c_ssize_t,
            )
        _declare_function(
            _user32.SetWindowPos,
            (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
             ctypes.c_int, ctypes.c_int, ctypes.c_uint),
            wintypes.BOOL,
        )
        _declare_function(_user32.ShowWindow, (wintypes.HWND, ctypes.c_int), wintypes.BOOL)
        _declare_function(_user32.GetAncestor, (wintypes.HWND, ctypes.c_int), wintypes.HWND)
        _declare_function(_user32.GetForegroundWindow, (), wintypes.HWND)
        _declare_function(_user32.IsWindow, (wintypes.HWND,), wintypes.BOOL)
        _declare_function(_user32.IsWindowVisible, (wintypes.HWND,), wintypes.BOOL)
        _declare_function(_user32.IsIconic, (wintypes.HWND,), wintypes.BOOL)
        _declare_function(_user32.GetWindow, (wintypes.HWND, ctypes.c_int), wintypes.HWND)
        _declare_function(
            _user32.GetWindowRect,
            (wintypes.HWND, ctypes.POINTER(wintypes.RECT)),
            wintypes.BOOL,
        )
        _declare_function(
            _user32.GetClassNameW,
            (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int),
            ctypes.c_int,
        )
        _declare_function(
            _user32.GetWindowThreadProcessId,
            (wintypes.HWND, ctypes.POINTER(wintypes.DWORD)),
            wintypes.DWORD,
        )
        hmonitor_type = getattr(wintypes, "HMONITOR", ctypes.c_void_p)
        _declare_function(
            _user32.MonitorFromWindow,
            (wintypes.HWND, ctypes.c_uint),
            hmonitor_type,
        )
        _declare_function(
            _user32.GetMonitorInfoW,
            (hmonitor_type, ctypes.c_void_p),
            wintypes.BOOL,
        )
    return _user32


def _load_shell32():
    global _shell32
    if _backend_override is not None:
        return _backend_override.shell32
    windll = getattr(ctypes, "windll", None)
    test_shell32 = getattr(windll, "shell32", None) if windll is not None else None
    if getattr(_shell32, "_is_test_backend", False) and _shell32 is not test_shell32:
        _shell32 = None
    if _shell32 is None:
        if not _is_windows():
            return None
        dll = None
        if hasattr(ctypes, "WinDLL"):
            try:
                dll = ctypes.WinDLL("shell32.dll", use_last_error=True)
            except OSError:
                dll = None
        if dll is None:
            windll = getattr(ctypes, "windll", None)
            dll = getattr(windll, "shell32", None) if windll is not None else None
        if dll is None:
            return None
        _shell32 = dll
        # SHQueryUserNotificationState retorna HRESULT (c_long), nao BOOL.
        # Sucesso e hr == S_OK (0); nunca bool(hr).
        _declare_function(
            _shell32.SHQueryUserNotificationState,
            (ctypes.POINTER(ctypes.c_ulong),),
            HRESULT,
        )
    return _shell32


def _load_dwmapi():
    """Carrega dwmapi de forma lazy/segura (pode nao existir em Windows antigo)."""
    global _dwmapi
    if _backend_override is not None:
        return _backend_override.dwmapi
    if _dwmapi is None:
        if not _is_windows() or not hasattr(ctypes, "WinDLL"):
            return None
        try:
            _dwmapi = ctypes.WinDLL("dwmapi.dll", use_last_error=True)
            _dwmapi.DwmGetWindowAttribute.argtypes = (
                wintypes.HWND,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_uint,
            )
            _dwmapi.DwmGetWindowAttribute.restype = HRESULT
        except OSError:
            _dwmapi = False  # marca como indisponivel
    return _dwmapi or None


def _set_last_error(value: int) -> None:
    setter = getattr(ctypes, "set_last_error", None)
    if setter is not None:
        setter(value)


def _get_last_error() -> int | None:
    getter = getattr(ctypes, "get_last_error", None)
    if getter is not None:
        return getter()
    return None


def _note_api_result(api: str, hwnd: int, ok: bool, error_code: int | None = None) -> None:
    """Rate-limit + recuperacao: loga falha Win32 e quando ela se recupera."""
    signature = (api, hwnd, error_code)
    key = (api, hwnd)
    now = time.monotonic()
    last_log = _API_LAST_LOG.get(signature, 0.0)
    previously_failed = _API_FAILED.get(signature, False)

    if ok:
        failed_signatures = [
            item for item, failed in _API_FAILED.items()
            if failed and item[0] == api and item[1] == hwnd
        ]
        if failed_signatures:
            prior_signature = failed_signatures[0]
            _API_FAILED[prior_signature] = False
            _API_LAST_LOG[prior_signature] = now
            logger.info("%s recuperado para hwnd=%s", api, hwnd)
        return

    # Falhou.
    if previously_failed:
        if now - last_log >= _API_LOG_INTERVAL:
            _API_LAST_LOG[signature] = now
            logger.warning(
                "%s falhou para hwnd=%s (codigo de erro=%s)", api, hwnd, error_code
            )
    else:
        _API_FAILED[signature] = True
        _API_LAST_LOG[signature] = now
        logger.warning(
            "%s falhou para hwnd=%s (codigo de erro=%s)", api, hwnd, error_code
        )


# ---------------------------------------------------------------------------
# Funções auxiliares
# ---------------------------------------------------------------------------
def _get_overlay_hwnd(window) -> int | None:
    if not _is_windows():
        return None
    try:
        window.update_idletasks()
        user32 = _load_user32()
        hwnd = user32.GetAncestor(window.winfo_id(), GA_ROOT)
        if not hwnd:
            return None
        return int(hwnd)
    except Exception as error:
        _note_api_result("GetAncestor/GA_ROOT", 0, False, type(error).__name__)
        logger.debug("Falha ao obter HWND do overlay", exc_info=True)
        return None


def apply_overlay_styles(hwnd: int, *, click_through: bool = False) -> None:
    """Aplica estilos estendidos ao overlay de forma idempotente.

    Preserva bits nao relacionados (incluindo WS_EX_TOPMOST), chama
    SetWindowLongPtrW so se houver diferenca e envia SWP_FRAMECHANGED so
    quando bits de estilo de janela mudarem. Desacoplado de ensure_topmost.
    """
    if not _is_windows():
        return
    try:
        user32 = _load_user32()
        hwnd_typed = wintypes.HWND(hwnd)
        if hasattr(user32, "GetWindowLongPtrW"):
            get_ex = user32.GetWindowLongPtrW
            set_ex = user32.SetWindowLongPtrW
        else:
            get_ex = user32.GetWindowLongW
            set_ex = user32.SetWindowLongW

        _set_last_error(0)
        current = get_ex(hwnd_typed, GWL_EXSTYLE)
        error = _get_last_error()
        if current == 0 and error:
            _note_api_result("GetWindowLongPtrW/GWL_EXSTYLE", hwnd, False, error)
            return

        style = current
        style |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED
        style &= ~WS_EX_APPWINDOW
        if click_through:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT

        if style != current:
            _set_last_error(0)
            previous = set_ex(hwnd_typed, GWL_EXSTYLE, ctypes.c_ssize_t(style))
            error = _get_last_error()
            if previous == 0 and error:
                _note_api_result(
                    "SetWindowLongPtrW/GWL_EXSTYLE", hwnd, False, error
                )
                return
            _set_last_error(0)
            pos_ok = user32.SetWindowPos(
                hwnd_typed,
                0,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
            if not pos_ok:
                _note_api_result(
                    "SetWindowPos/SWP_FRAMECHANGED", hwnd, False, _get_last_error()
                )
                return
        _note_api_result("apply_overlay_styles", hwnd, True)
    except Exception as error:
        _note_api_result("apply_overlay_styles", hwnd, False, type(error).__name__)
        logger.debug("Falha ao aplicar estilos do overlay", exc_info=True)


def set_click_through(hwnd: int, enabled: bool) -> None:
    apply_overlay_styles(hwnd, click_through=enabled)


def ensure_topmost(hwnd: int) -> None:
    """Garante HWND_TOPMOST sem mover/tamanho/ativar. Retorno verificado."""
    if not _is_windows():
        return
    try:
        user32 = _load_user32()
        hwnd_typed = wintypes.HWND(hwnd)
        ok = user32.SetWindowPos(
            hwnd_typed,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
        if not ok:
            _note_api_result(
                "SetWindowPos/HWND_TOPMOST", hwnd, False, _get_last_error()
            )
            return
        _note_api_result("SetWindowPos/HWND_TOPMOST", hwnd, True)
    except Exception as error:
        _note_api_result("SetWindowPos/HWND_TOPMOST", hwnd, False, type(error).__name__)
        logger.debug("Falha ao garantir topmost do overlay", exc_info=True)


def get_notification_state() -> int | None:
    """Estado de notificacao do usuario (QUNS 0-7) ou None em falha de API.

    SHQueryUserNotificationState retorna HRESULT: sucesso apenas quando
    hr == S_OK (0).
    """
    if not _is_windows():
        return None
    try:
        shell32 = _load_shell32()
        state = ctypes.c_ulong(0)
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr != S_OK:
            _note_api_result(
                "SHQueryUserNotificationState", 0, False, int(hr)
            )
            return None
        if state.value < 1 or state.value > 7:
            _note_api_result(
                "SHQueryUserNotificationState", 0, False, int(state.value)
            )
            return None
        _note_api_result("SHQueryUserNotificationState", 0, True)
        return int(state.value)
    except Exception as error:
        _note_api_result(
            "SHQueryUserNotificationState", 0, False, type(error).__name__
        )
        logger.debug(
            "Falha ao consultar estado de notificacao do usuario", exc_info=True
        )
        return None


def is_exclusive_fullscreen() -> bool:
    """True apenas para QUNS_RUNNING_D3D_FULL_SCREEN (3)."""
    state = get_notification_state()
    if state is None:
        return False
    return state == QUNS_RUNNING_D3D_FULL_SCREEN


def get_foreground_window() -> int | None:
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        return int(hwnd)
    except Exception as error:
        _note_api_result("GetForegroundWindow", 0, False, type(error).__name__)
        logger.debug("Falha ao obter janela em primeiro plano", exc_info=True)
        return None


def has_topmost_style(hwnd: int) -> bool | None:
    """Retorna True/False sobre WS_EX_TOPMOST ou None em falha de API."""
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        hwnd_typed = wintypes.HWND(hwnd)
        if hasattr(user32, "GetWindowLongPtrW"):
            get_ex = user32.GetWindowLongPtrW
        else:
            get_ex = user32.GetWindowLongW
        _set_last_error(0)
        ex = get_ex(hwnd_typed, GWL_EXSTYLE)
        error = _get_last_error()
        if ex == 0 and error:
            _note_api_result(
                "GetWindowLongPtrW/GWL_EXSTYLE", hwnd, False, error
            )
            return None
        _note_api_result("GetWindowLongPtrW/GWL_EXSTYLE", hwnd, True)
        return bool(ex & WS_EX_TOPMOST)
    except Exception as error:
        _note_api_result("GetWindowLongPtrW/GWL_EXSTYLE", hwnd, False, type(error).__name__)
        logger.debug("Falha ao ler estilo topmost", exc_info=True)
        return None


def is_window_above(target_hwnd: int, overlay_hwnd: int) -> bool | None:
    """Indica se target_hwnd esta acima de overlay_hwnd na ordem Z.

    Retorna None se inconclusivo/falha (HWND invalido, raizes diferentes,
    ciclo detectado ou limite de 500 iteracoes).
    """
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        if not user32.IsWindow(target_hwnd) or not user32.IsWindow(overlay_hwnd):
            return None
        root_target = user32.GetAncestor(target_hwnd, GA_ROOT)
        root_overlay = user32.GetAncestor(overlay_hwnd, GA_ROOT)
        if not root_target or not root_overlay:
            return None
        if root_target == root_overlay:
            return False
        visited = {root_overlay}
        curr = root_overlay
        for _ in range(500):
            curr = user32.GetWindow(curr, GW_HWNDPREV)
            if not curr:
                return False  # chegou ao topo da ordem Z sem encontrar o alvo
            if curr in visited:
                return None  # ciclo
            visited.add(curr)
            if curr == root_target:
                return True
        return None  # limite de 500 atingido: inconclusivo
    except Exception as error:
        _note_api_result("GetWindow/GW_HWNDPREV", overlay_hwnd, False, type(error).__name__)
        logger.debug("Falha ao comparar ordem Z", exc_info=True)
        return None


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", ctypes.c_uint),
    ]


def get_monitor_rect_for_window(hwnd: int) -> tuple[int, int, int, int] | None:
    """Retangulo do monitor que contem hwnd (MonitorFromWindow + GetMonitorInfoW).

    Preserva coordenadas negativas (monitores secundarios). Nao usa
    GetSystemMetrics como fallback: retorna None em falha.
    """
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        hmonitor = user32.MonitorFromWindow(
            wintypes.HWND(hwnd), MONITOR_DEFAULTTONULL
        )
        if not hmonitor:
            return None
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(mi)):
            _note_api_result("GetMonitorInfoW", hwnd, False, _get_last_error())
            return None
        _note_api_result("GetMonitorInfoW", hwnd, True)
        rm = mi.rcMonitor
        return (int(rm.left), int(rm.top), int(rm.right), int(rm.bottom))
    except Exception:
        logger.debug("Falha ao obter retangulo do monitor", exc_info=True)
        return None


def get_window_debug_info(hwnd: int) -> dict | None:
    """Snapshot de diagnostico de uma janela (somente leitura)."""
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        hwnd_typed = wintypes.HWND(hwnd)
        if not user32.IsWindow(hwnd_typed):
            return None

        rect = wintypes.RECT()
        get_rect = user32.GetWindowRect(hwnd_typed, ctypes.byref(rect))

        ex_style = None
        style = None
        if hasattr(user32, "GetWindowLongPtrW"):
            _set_last_error(0)
            ex_style = user32.GetWindowLongPtrW(hwnd_typed, GWL_EXSTYLE)
            style = user32.GetWindowLongPtrW(hwnd_typed, GWL_STYLE)
        else:
            _set_last_error(0)
            ex_style = user32.GetWindowLongW(hwnd_typed, GWL_EXSTYLE)
            style = user32.GetWindowLongW(hwnd_typed, GWL_STYLE)

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd_typed, cls_buf, 256)

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd_typed, ctypes.byref(pid))

        cloaked = None
        dwmapi = _load_dwmapi()
        if dwmapi is not None:
            val = ctypes.c_uint(0)
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd_typed, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val)
            )
            if hr == S_OK:
                cloaked = bool(val.value)

        monitor = None
        hmonitor = user32.MonitorFromWindow(hwnd_typed, MONITOR_DEFAULTTONULL)
        if hmonitor:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(mi)):
                rm = mi.rcMonitor
                monitor = (int(rm.left), int(rm.top), int(rm.right), int(rm.bottom))

        root_hwnd = user32.GetAncestor(hwnd_typed, GA_ROOT)
        return {
            "hwnd": int(hwnd),
            "root_hwnd": int(root_hwnd) if root_hwnd else None,
            "valid": True,
            "rect": (
                int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            )
            if get_rect
            else None,
            "visible": bool(user32.IsWindowVisible(hwnd_typed)),
            "iconic": bool(user32.IsIconic(hwnd_typed)),
            "has_topmost_style": bool(ex_style & WS_EX_TOPMOST)
            if ex_style is not None
            else None,
            "is_popup": bool(style & WS_POPUP) if style is not None else None,
            "has_caption": bool(style & WS_CAPTION) if style is not None else None,
            "ex_style": int(ex_style) if ex_style is not None else None,
            "style": int(style) if style is not None else None,
            "class_name": cls_buf.value,
            "pid": int(pid.value),
            "cloaked": cloaked,
            "monitor": monitor,
        }
    except Exception:
        logger.debug("Falha ao montar debug info da janela", exc_info=True)
        return None


def get_zorder_snapshot(overlay_hwnd: int, limit: int = 10) -> list[dict] | None:
    """Lista de hwnds acima do overlay na ordem Z (somente leitura).

    Nao loga titulos completos de janela (apenas hwnd/visibilidade).
    Retorna None em falha.
    """
    if not _is_windows():
        return None
    try:
        user32 = _load_user32()
        if not user32.IsWindow(overlay_hwnd):
            return None
        root_overlay = user32.GetAncestor(overlay_hwnd, GA_ROOT)
        if not root_overlay:
            return None
        snapshot: list[dict] = []
        visited = {overlay_hwnd}
        curr = overlay_hwnd
        for _ in range(limit):
            curr = user32.GetWindow(curr, GW_HWNDPREV)
            if not curr:
                break
            if curr in visited:
                break  # ciclo
            visited.add(curr)
            root = user32.GetAncestor(curr, GA_ROOT)
            snapshot.append(
                {
                    "hwnd": int(curr),
                    "same_root": bool(root == root_overlay),
                    "visible": bool(user32.IsWindowVisible(curr)),
                }
            )
        return snapshot
    except Exception:
        logger.debug("Falha ao montar snapshot de ordem Z", exc_info=True)
        return None
