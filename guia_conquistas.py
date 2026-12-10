import ctypes
import json
import os
import queue
import re
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from ctypes import wintypes
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk
from typing import Any, Callable
import winreg

import keyboard
import mss
import requests
from google import genai
from PIL import Image, ImageOps, ImageTk, UnidentifiedImageError


STEAM_API_URL = "https://api.steampowered.com"
MAX_CONQUISTAS_PARA_IA = 60
CONFIG_MAGIC = b"TRUECONQUEST1\0"


@dataclass(frozen=True)
class Config:
    steam_api_key: str
    steam_id: str
    gemini_api_key: str
    gemini_model: str = "gemini-2.5-flash"
    atalho: str = "f9"
    overlay_x: int = 40
    overlay_y: int = 40

    @classmethod
    def create(
        cls,
        steam_api_key: str,
        steam_id: str,
        gemini_api_key: str,
        gemini_model: str,
        atalho: str,
        overlay_x: int = 40,
        overlay_y: int = 40,
    ) -> "Config":
        steam_api_key = steam_api_key.strip()
        steam_id = steam_id.strip()
        gemini_api_key = gemini_api_key.strip()
        if not steam_api_key:
            raise ValueError("Informe sua chave da Steam.")
        if not steam_id.isdigit() or len(steam_id) != 17:
            raise ValueError("O SteamID64 deve conter exatamente 17 dígitos.")
        if not gemini_api_key:
            raise ValueError("Informe sua chave da API Gemini.")
        if not atalho.strip():
            raise ValueError("Informe uma tecla de atalho.")
        if type(overlay_x) is not int or type(overlay_y) is not int:
            raise ValueError("A posição do overlay deve usar coordenadas inteiras.")
        return cls(
            steam_api_key=steam_api_key,
            steam_id=steam_id,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model.strip() or "gemini-2.5-flash",
            atalho=atalho.strip().lower(),
            overlay_x=overlay_x,
            overlay_y=overlay_y,
        )


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_transform(data: bytes, protect: bool) -> bytes:
    if not _is_windows():
        raise OSError("O armazenamento criptografado requer Windows.")

    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    input_buffer = ctypes.create_string_buffer(data)
    input_blob = _DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = _DataBlob()
    flags = 0x1

    if protect:
        transform = crypt32.CryptProtectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        succeeded = transform(
            ctypes.byref(input_blob),
            "TrueConquest settings",
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )
    else:
        transform = crypt32.CryptUnprotectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        succeeded = transform(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )

    transform.restype = wintypes.BOOL
    if not succeeded:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.POINTER(ctypes.c_ubyte)]
        kernel32.LocalFree.restype = ctypes.POINTER(ctypes.c_ubyte)
        kernel32.LocalFree(output_blob.pbData)


def _is_windows() -> bool:
    return os.name == "nt"


def _config_path() -> Path:
    app_data = os.environ.get("LOCALAPPDATA")
    if not app_data:
        raise OSError("O Windows não informou a pasta de dados local do usuário.")
    return Path(app_data) / "TrueConquest" / "config.dat"


def salvar_config(config: Config) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "steam_api_key": config.steam_api_key,
            "steam_id": config.steam_id,
            "gemini_api_key": config.gemini_api_key,
            "gemini_model": config.gemini_model,
            "atalho": config.atalho,
            "overlay_x": config.overlay_x,
            "overlay_y": config.overlay_y,
        }
    ).encode("utf-8")
    encrypted = CONFIG_MAGIC + _dpapi_transform(payload, protect=True)
    temporary_path = path.with_suffix(".tmp")
    temporary_path.write_bytes(encrypted)
    os.replace(temporary_path, path)


def carregar_config() -> Config:
    stored = _config_path().read_bytes()
    if not stored.startswith(CONFIG_MAGIC):
        raise ValueError("O arquivo local de configuração não é reconhecido.")
    payload = _dpapi_transform(stored[len(CONFIG_MAGIC) :], protect=False)
    values = json.loads(payload.decode("utf-8"))
    if not isinstance(values, dict):
        raise ValueError("O arquivo local de configuração está inválido.")
    return Config.create(
        values.get("steam_api_key", ""),
        values.get("steam_id", ""),
        values.get("gemini_api_key", ""),
        values.get("gemini_model", ""),
        values.get("atalho", "f9"),
        values.get("overlay_x", 40),
        values.get("overlay_y", 40),
    )


def _steam_get_json(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        response = requests.get(
            f"{STEAM_API_URL}/{endpoint}/",
            params=params,
            timeout=(5, 15),
        )
        response.raise_for_status()
    except requests.RequestException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        detail = f"HTTP {status}" if status else type(error).__name__
        raise RuntimeError(f"Falha ao consultar a Steam ({endpoint}; {detail}).") from error

    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(f"A Steam retornou uma resposta inválida ({endpoint}).") from error
    if not isinstance(data, dict):
        raise RuntimeError(f"A Steam retornou dados em formato inesperado ({endpoint}).")
    return data


def _read_vdf_value(contents: str, field: str) -> str | None:
    match = re.search(
        rf'"{re.escape(field)}"\s+"((?:[^"\\]|\\.)*)"',
        contents,
    )
    if match is None:
        return None
    return match.group(1).replace(r"\"", '"').replace("\\\\", "\\")


def _steam_library_roots() -> tuple[list[Path], list[str]]:
    warnings = []
    roots: list[Path] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam_path, _ = winreg.QueryValueEx(key, "SteamPath")
        roots.append(Path(steam_path))
    except OSError:
        warnings.append("Não foi possível localizar o Steam instalado no Registro do Windows.")

    discovered = list(roots)
    for steam_root in roots:
        library_file = steam_root / "steamapps" / "libraryfolders.vdf"
        try:
            contents = library_file.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError as error:
            warnings.append(f"Não foi possível ler {library_file}: {error}")
            continue
        for raw_path in re.findall(
            r'"path"\s+"((?:[^"\\]|\\.)*)"',
            contents,
        ):
            library_path = Path(raw_path.replace(r"\"", '"').replace("\\\\", "\\"))
            discovered.append(library_path)

    unique_roots = []
    seen = set()
    for root in discovered:
        normalized = os.path.normcase(os.path.abspath(root))
        if normalized not in seen:
            seen.add(normalized)
            unique_roots.append(root)
    return unique_roots, warnings


def _find_game_art(steam_roots: list[Path], app_id: int) -> str | None:
    filenames = (
        f"{app_id}_icon.jpg",
        f"{app_id}_header.jpg",
        f"{app_id}_library_600x900.jpg",
        f"{app_id}_library_600x900_2x.jpg",
    )
    for root in steam_roots:
        cache = root / "appcache" / "librarycache"
        for filename in filenames:
            path = cache / filename
            if path.is_file():
                return str(path)
    return None


def _installed_steam_games(steam_roots: list[Path]) -> list[dict[str, Any]]:
    games_by_id: dict[int, dict[str, Any]] = {}
    for root in steam_roots:
        for manifest in (root / "steamapps").glob("appmanifest_*.acf"):
            try:
                contents = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            app_id_match = re.search(r"appmanifest_(\d+)\.acf$", manifest.name)
            name = _read_vdf_value(contents, "name")
            if app_id_match is None or name is None:
                continue
            app_id = int(app_id_match.group(1))
            install_dir = _read_vdf_value(contents, "installdir")
            games_by_id[app_id] = {
                "appid": app_id,
                "name": name,
                "playtime_forever": 0,
                "installed": True,
                "install_dir": install_dir,
                "image_path": _find_game_art(steam_roots, app_id),
            }
    return list(games_by_id.values())


def buscar_biblioteca(config: Config) -> dict[str, Any]:
    steam_roots, warnings = _steam_library_roots()
    installed_games = _installed_steam_games(steam_roots)
    owned_games: list[dict[str, Any]] = []
    try:
        data = _steam_get_json(
            "IPlayerService/GetOwnedGames/v1",
            {
                "key": config.steam_api_key,
                "steamid": config.steam_id,
                "include_appinfo": 1,
                "include_played_free_games": 1,
            },
        )
        response = data.get("response", {})
        games = response.get("games") if isinstance(response, dict) else None
        if not isinstance(games, list):
            raise RuntimeError(
                "A Steam não retornou a biblioteca. Verifique o SteamID64 e se os "
                "detalhes de jogos do perfil estão públicos."
            )
        for game in games:
            if not isinstance(game, dict) or not isinstance(game.get("appid"), int):
                continue
            app_id = game["appid"]
            owned_games.append(
                {
                    "appid": app_id,
                    "name": game.get("name") or f"App {app_id}",
                    "playtime_forever": int(game.get("playtime_forever") or 0),
                    "icon_hash": game.get("img_icon_url"),
                    "installed": False,
                    "install_dir": None,
                    "image_path": _find_game_art(steam_roots, app_id),
                }
            )
    except RuntimeError as error:
        warnings.append(
            f"A biblioteca online da Steam não pôde ser carregada ({error}); "
            "foram mantidos os jogos instalados localmente."
        )

    merged = {game["appid"]: game for game in owned_games}
    for installed in installed_games:
        app_id = installed["appid"]
        if app_id in merged:
            merged[app_id].update(installed=True, image_path=installed["image_path"])
        else:
            installed["icon_hash"] = None
            installed["source"] = "Compartilhado (instalado)"
            merged[app_id] = installed
    for game in merged.values():
        if "source" not in game:
            game["source"] = "Instalado" if game["installed"] else "Biblioteca Steam"

    return {
        "games": sorted(merged.values(), key=lambda game: game["name"].casefold()),
        "warnings": warnings,
    }


def buscar_dados_jogo(
    config: Config,
    app_id: int,
    local_image_path: str | None = None,
    report_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if report_progress is not None:
        report_progress("Steam: consultando o progresso de conquistas do perfil...")
    player_data = _steam_get_json(
        "ISteamUserStats/GetPlayerAchievements/v1",
        {
            "key": config.steam_api_key,
            "steamid": config.steam_id,
            "appid": app_id,
            "l": "brazilian",
        },
    )
    player_stats = player_data.get("playerstats", {})
    if not isinstance(player_stats, dict) or not player_stats.get("success"):
        api_error = (
            player_stats.get("error")
            if isinstance(player_stats, dict)
            else None
        )
        detail = f" Detalhe da Steam: {api_error}" if api_error else ""
        raise RuntimeError(
            "A Steam não disponibilizou as conquistas deste jogo. Ele pode não "
            "ter conquistas ou os detalhes de jogos/conquistas do perfil podem "
            f"estar privados.{detail}"
        )
    player_achievements = player_stats.get("achievements")
    if not isinstance(player_achievements, list):
        raise RuntimeError("A resposta da Steam não contém as conquistas do jogo.")

    if report_progress is not None:
        report_progress("Steam: carregando nomes, descrições e imagens das conquistas...")
    schema_data = _steam_get_json(
        "ISteamUserStats/GetSchemaForGame/v2",
        {
            "key": config.steam_api_key,
            "appid": app_id,
            "l": "brazilian",
        },
    )
    game_schema = schema_data.get("game", {})
    available_stats = (
        game_schema.get("availableGameStats", {})
        if isinstance(game_schema, dict)
        else {}
    )
    schema_achievements = (
        available_stats.get("achievements", [])
        if isinstance(available_stats, dict)
        else []
    )
    details = {
        achievement["name"]: achievement
        for achievement in schema_achievements
        if isinstance(achievement, dict) and isinstance(achievement.get("name"), str)
    }

    all_achievements = []
    for player_achievement in player_achievements:
        if not isinstance(player_achievement, dict):
            continue
        achievement_id = player_achievement.get("apiname")
        if not isinstance(achievement_id, str):
            continue
        details_for_achievement = details.get(achievement_id, {})
        unlocked = player_achievement.get("achieved") == 1
        all_achievements.append(
            {
                "id": achievement_id,
                "name": details_for_achievement.get("displayName") or achievement_id,
                "description": details_for_achievement.get("description")
                or "Conquista oculta ou sem descrição fornecida pela Steam.",
                "unlocked": unlocked,
                "icon_url": details_for_achievement.get("icon")
                if unlocked
                else details_for_achievement.get("icongray"),
            }
        )

    unlocked_count = sum(achievement["unlocked"] for achievement in all_achievements)
    total_count = len(all_achievements)
    completion = (unlocked_count / total_count * 100) if total_count else 0.0
    return {
        "name": player_stats.get("gameName") or f"App {app_id}",
        "achievements": all_achievements,
        "unlocked": unlocked_count,
        "total": total_count,
        "completion": completion,
        "image_path": local_image_path,
        "header_url": f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/header.jpg",
    }


def _download_image(url: str) -> bytes | None:
    try:
        response = requests.get(url, timeout=(4, 8))
        response.raise_for_status()
        if len(response.content) > 5 * 1024 * 1024:
            return None
        with Image.open(BytesIO(response.content)) as image:
            image.verify()
        return response.content
    except (requests.RequestException, OSError, UnidentifiedImageError):
        return None


def _load_image_bytes(path: str | None, url: str) -> bytes | None:
    if path:
        try:
            data = Path(path).read_bytes()
            with Image.open(BytesIO(data)) as image:
                image.verify()
            return data
        except (OSError, UnidentifiedImageError):
            pass
    return _download_image(url)


def tirar_print() -> Image.Image:
    with mss.mss() as capturador:
        if len(capturador.monitors) < 2:
            raise RuntimeError("Não foi possível localizar o monitor principal.")
        monitor = capturador.monitors[1]
        screenshot = capturador.grab(monitor)
        image = Image.frombytes("RGB", screenshot.size, screenshot.bgra, "raw", "BGRX")
        image.thumbnail((1280, 720))
        return image


def consultar_ia(
    nome_jogo: str,
    conquistas: list[dict[str, Any]],
    imagem_tela: Image.Image,
    config: Config,
) -> str:
    candidates = conquistas[:MAX_CONQUISTAS_PARA_IA]
    achievement_text = "\n".join(
        f"- {item['name']} (ID: {item['id']}): {item['description']}"
        for item in candidates
    )
    prompt = f"""
Você é um guia de conquistas de videogame. Estou jogando "{nome_jogo}".
Analise a captura para identificar local, missão, itens, objetivo ou situação
atual do personagem.

Estas são algumas conquistas que ainda estão bloqueadas:
{achievement_text}

Escolha até 3 conquistas que pareçam mais próximas ou viáveis de concluir
com base no que aparece na captura e nas descrições. Liste em ordem, começando
pela mais próxima, e explique passos curtos e práticos para cada uma.
Não trate conquistas já desbloqueadas como pendentes. Se a imagem não der
informação suficiente para estimar o progresso, diga isso e não invente
detalhes do jogo.
"""
    try:
        with genai.Client(api_key=config.gemini_api_key) as client:
            response = client.models.generate_content(
                model=config.gemini_model,
                contents=[imagem_tela, prompt],
            )
    except Exception as error:
        message = str(error).replace(config.gemini_api_key, "[chave ocultada]")
        raise RuntimeError(f"Falha ao consultar a IA: {message}") from error
    if not response.text or not response.text.strip():
        raise RuntimeError("A IA retornou uma resposta vazia.")
    return response.text


class GuiaConquistasApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("TrueConquest — Guia de Conquistas")
        self.root.geometry("1120x740")
        self.root.minsize(900, 600)
        self.config: Config | None = None
        self.games: list[dict[str, Any]] = []
        self.games_by_id: dict[int, dict[str, Any]] = {}
        self.game_data_cache: dict[int, dict[str, Any]] = {}
        self.selected_app_id: int | None = None
        self.pending_app_id: int | None = None
        self.busy = False
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.settings_window: tk.Toplevel | None = None
        self.overlay_window: tk.Toplevel | None = None
        self.overlay_text: scrolledtext.ScrolledText | None = None
        self.overlay_position_job: str | None = None
        self.hotkey_handle: Any = None
        self.library_loaded = False
        self.library_photo_refs: dict[int, ImageTk.PhotoImage] = {}
        self.game_art_photo: ImageTk.PhotoImage | None = None
        self.artwork_cache: dict[
            int,
            tuple[ImageTk.PhotoImage | None, list[ImageTk.PhotoImage | None]],
        ] = {}
        self.artwork_loading: set[int] = set()
        self.library_art_loading: set[int] = set()

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._poll_events)
        self._load_saved_settings()

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        background = "#10141c"
        card = "#191f2a"
        foreground = "#ecf1f8"
        muted = "#9ca9bb"
        accent = "#67e8c1"
        self.root.configure(bg=background)
        style.configure(".", font=("Segoe UI", 10), background=background, foreground=foreground)
        style.configure("TFrame", background=background)
        style.configure("Header.TFrame", background="#151b25")
        style.configure("Card.TFrame", background=card)
        style.configure("TLabel", background=background, foreground=foreground)
        style.configure("Muted.TLabel", background=background, foreground=muted)
        style.configure("Hero.TLabel", background=card, foreground=foreground)
        style.configure(
            "Title.TLabel",
            background="#151b25",
            foreground=foreground,
            font=("Segoe UI", 20, "bold"),
        )
        style.configure("HeaderMuted.TLabel", background="#151b25", foreground=muted)
        style.configure("TEntry", fieldbackground="#202836", foreground=foreground)
        style.configure("TButton", background="#263243", foreground=foreground, padding=(11, 7), borderwidth=0)
        style.map("TButton", background=[("active", "#35465d")])
        style.configure("Accent.TButton", background="#1c806a", foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", "#249b7e")])
        style.configure(
            "Treeview",
            background=card,
            fieldbackground=card,
            foreground=foreground,
            rowheight=54,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.map(
            "Treeview",
            background=[("selected", "#274e51")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Treeview.Heading",
            background="#222b38",
            foreground=muted,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )
        style.configure("Horizontal.TProgressbar", troughcolor="#293241", background=accent)

        header = ttk.Frame(self.root, style="Header.TFrame", padding=(18, 14))
        header.pack(fill="x")
        ttk.Label(header, text="TRUECONQUEST", style="Title.TLabel").pack(side="left")
        ttk.Label(
            header,
            text="STEAM ACHIEVEMENT COMPANION",
            style="HeaderMuted.TLabel",
        ).pack(side="left", padx=(14, 0), pady=(7, 0))
        ttk.Button(header, text="⚙ Configurações", command=self.abrir_configuracoes).pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(
            header,
            text="↻ Atualizar",
            command=self.carregar_biblioteca,
        ).pack(side="right")

        body = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        body.pack(fill="both", expand=True, padx=16, pady=14)

        left = ttk.Frame(body, style="Card.TFrame", padding=12)
        right = ttk.Frame(body, style="Card.TFrame", padding=16)
        body.add(left, weight=1)
        body.add(right, weight=3)

        ttk.Label(
            left,
            text="SUA BIBLIOTECA",
            font=("Segoe UI", 11, "bold"),
            background=card,
        ).pack(
            anchor="w", pady=(0, 10)
        )
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._render_library())
        search = ttk.Entry(left, textvariable=self.search_var)
        search.pack(fill="x", ipady=5, pady=(0, 10))
        library_frame = ttk.Frame(left)
        library_frame.pack(fill="both", expand=True)
        self.library_tree = ttk.Treeview(
            library_frame,
            columns=("completion", "source"),
            show="tree headings",
            selectmode="browse",
        )
        self.library_tree.heading("#0", text="JOGO")
        self.library_tree.heading("completion", text="FEITO")
        self.library_tree.heading("source", text="TIPO")
        self.library_tree.column("#0", width=185, minwidth=130)
        self.library_tree.column("completion", width=67, anchor="center")
        self.library_tree.column("source", width=87, anchor="center")
        library_scroll = ttk.Scrollbar(
            library_frame, orient="vertical", command=self.library_tree.yview
        )
        self.library_tree.configure(yscrollcommand=library_scroll.set)
        self.library_tree.pack(side="left", fill="both", expand=True)
        library_scroll.pack(side="right", fill="y")
        self.library_tree.bind("<<TreeviewSelect>>", self._on_game_selected)

        self.status_var = tk.StringVar(value="Configure suas chaves para carregar a biblioteca.")
        ttk.Label(
            self.root,
            textvariable=self.status_var,
            anchor="w",
            background="#151b25",
            foreground=muted,
            padding=(14, 8),
        ).pack(side="bottom", fill="x")

        self.game_title_var = tk.StringVar(value="Selecione um jogo da biblioteca")
        hero = ttk.Frame(right, style="Card.TFrame")
        hero.pack(fill="x", pady=(0, 12))
        self.game_art_label = tk.Label(
            hero,
            text="STEAM",
            bg="#252e3b",
            fg=muted,
            width=23,
            height=7,
            font=("Segoe UI", 9, "bold"),
        )
        self.game_art_label.pack(side="left", padx=(0, 16))
        hero_info = ttk.Frame(hero, style="Card.TFrame")
        hero_info.pack(side="left", fill="both", expand=True, pady=8)
        ttk.Label(
            hero_info,
            text="JOGO SELECIONADO",
            style="Muted.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            hero_info,
            textvariable=self.game_title_var,
            style="Hero.TLabel",
            font=("Segoe UI", 17, "bold"),
            wraplength=500,
        ).pack(anchor="w", pady=(4, 6))
        self.game_summary_var = tk.StringVar(
            value="Os dados são carregados quando você seleciona um jogo."
        )
        ttk.Label(
            hero_info,
            textvariable=self.game_summary_var,
            style="Hero.TLabel",
        ).pack(anchor="w", pady=(0, 8))
        self.progress = ttk.Progressbar(
            hero_info,
            maximum=100,
            mode="determinate",
            style="Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x", pady=(0, 4))

        ttk.Label(
            right,
            text="CONQUISTAS",
            font=("Segoe UI", 11, "bold"),
            background=card,
        ).pack(anchor="w", pady=(2, 8))
        achievement_frame = ttk.Frame(right)
        achievement_frame.pack(fill="both", expand=True)
        self.achievement_tree = ttk.Treeview(
            achievement_frame,
            columns=("status",),
            show="tree headings",
            selectmode="browse",
        )
        self.achievement_tree.heading("#0", text="CONQUISTA")
        self.achievement_tree.heading("status", text="STATUS")
        self.achievement_tree.column("#0", width=500, minwidth=180)
        self.achievement_tree.column("status", width=115, anchor="center")
        self.achievement_tree.tag_configure("unlocked", foreground="#67e8c1")
        self.achievement_tree.tag_configure("locked", foreground="#f2bd6d")
        achievement_scroll = ttk.Scrollbar(
            achievement_frame,
            orient="vertical",
            command=self.achievement_tree.yview,
        )
        self.achievement_tree.configure(yscrollcommand=achievement_scroll.set)
        self.achievement_tree.pack(side="left", fill="both", expand=True)
        achievement_scroll.pack(side="right", fill="y")
        self.achievement_tree.bind("<<TreeviewSelect>>", self._on_achievement_selected)

        self.description_text = scrolledtext.ScrolledText(
            right,
            height=4,
            wrap=tk.WORD,
            font=("Segoe UI", 9),
            bg="#151b25",
            fg=foreground,
            insertbackground=foreground,
            relief="flat",
            padx=10,
            pady=8,
            state="disabled",
        )
        self.description_text.pack(fill="x", pady=(8, 8))
        footer = ttk.Frame(right)
        footer.pack(fill="x")
        self.guide_button = ttk.Button(
            footer,
            text="Analisar tela e abrir guia",
            style="Accent.TButton",
            command=self.ao_pressionar_atalho,
        )
        self.guide_button.pack(side="left")
        self.hotkey_var = tk.StringVar(value="O overlay também pode ser chamado com F9.")
        ttk.Label(footer, textvariable=self.hotkey_var).pack(side="left", padx=12)

    def _load_saved_settings(self) -> None:
        try:
            self.config = carregar_config()
        except FileNotFoundError:
            self.abrir_configuracoes()
            return
        except (OSError, ValueError, json.JSONDecodeError) as error:
            messagebox.showerror(
                "Configuração",
                f"Não foi possível abrir as configurações criptografadas:\n{error}",
                parent=self.root,
            )
            self.abrir_configuracoes()
            return

        self._bind_hotkey()
        self.carregar_biblioteca()

    def abrir_configuracoes(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return

        window = tk.Toplevel(self.root)
        self.settings_window = window
        window.title("Configurações — TrueConquest")
        window.resizable(False, False)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Conecte suas contas",
            font=("Segoe UI", 15, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(
            frame,
            text="As chaves ficam criptografadas pelo Windows para sua conta de usuário.",
            wraplength=420,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

        current = self.config
        fields = [
            ("Chave da Steam", current.steam_api_key if current else "", True),
            ("SteamID64 (17 dígitos)", current.steam_id if current else "", False),
            ("Chave da API Gemini", current.gemini_api_key if current else "", True),
            ("Modelo Gemini", current.gemini_model if current else "gemini-2.5-flash", False),
            ("Atalho do overlay", current.atalho if current else "f9", False),
        ]
        self.settings_vars: dict[str, tk.StringVar] = {}
        self.settings_entries: list[tuple[ttk.Entry, bool]] = []
        for index, (label, value, secret) in enumerate(fields, start=2):
            ttk.Label(frame, text=label).grid(
                row=index,
                column=0,
                sticky="w",
                pady=5,
                padx=(0, 12),
            )
            variable = tk.StringVar(value=value)
            self.settings_vars[label] = variable
            entry = ttk.Entry(
                frame,
                textvariable=variable,
                width=43,
                show="*" if secret else "",
            )
            entry.grid(row=index, column=1, sticky="ew", pady=5)
            self.settings_entries.append((entry, secret))

        show_secrets = tk.BooleanVar(value=False)

        def toggle_secrets() -> None:
            for entry, secret in self.settings_entries:
                if secret:
                    entry.configure(show="" if show_secrets.get() else "*")

        ttk.Checkbutton(
            frame,
            text="Mostrar chaves",
            variable=show_secrets,
            command=toggle_secrets,
        ).grid(row=7, column=1, sticky="w", pady=(2, 10))
        actions = ttk.Frame(frame)
        actions.grid(row=8, column=0, columnspan=2, sticky="e")
        ttk.Button(actions, text="Cancelar", command=window.destroy).pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(actions, text="Salvar e carregar", command=self._save_settings).pack(
            side="right"
        )
        frame.columnconfigure(1, weight=1)
        window.grab_set()

    def _save_settings(self) -> None:
        if self.settings_window is None or not self.settings_window.winfo_exists():
            return
        values = self.settings_vars
        try:
            config = Config.create(
                values["Chave da Steam"].get(),
                values["SteamID64 (17 dígitos)"].get(),
                values["Chave da API Gemini"].get(),
                values["Modelo Gemini"].get(),
                values["Atalho do overlay"].get(),
                self.config.overlay_x if self.config else 40,
                self.config.overlay_y if self.config else 40,
            )
            salvar_config(config)
        except (ValueError, OSError) as error:
            messagebox.showerror(
                "Não foi possível salvar",
                str(error),
                parent=self.settings_window,
            )
            return

        self.config = config
        self.settings_window.grab_release()
        self.settings_window.destroy()
        self._bind_hotkey()
        self.status_var.set("Configurações salvas. Carregando sua biblioteca Steam...")
        self.games = []
        self.games_by_id.clear()
        self.game_data_cache.clear()
        self.library_loaded = False
        self.carregar_biblioteca()

    def _bind_hotkey(self) -> None:
        if self.hotkey_handle is not None:
            keyboard.remove_hotkey(self.hotkey_handle)
            self.hotkey_handle = None
        if self.config is None:
            return
        try:
            self.hotkey_handle = keyboard.add_hotkey(
                self.config.atalho,
                lambda: self.events.put(("hotkey", None)),
            )
            self.hotkey_var.set(
                f"Atalho global: {self.config.atalho.upper()} (selecione um jogo antes)."
            )
        except (ValueError, OSError) as error:
            self.status_var.set(f"Não foi possível registrar o atalho: {error}")

    def carregar_biblioteca(self) -> None:
        if self.config is None:
            self.abrir_configuracoes()
            return
        if self.busy:
            self.status_var.set("Aguarde a operação atual terminar.")
            return
        self.status_var.set("Carregando os jogos da biblioteca Steam...")
        self._start_job("library", lambda: buscar_biblioteca(self.config))

    def _start_job(self, kind: str, job: Callable[[], Any]) -> None:
        self.busy = True
        threading.Thread(
            target=self._run_job,
            args=(kind, job),
            daemon=True,
        ).start()

    def _run_job(self, kind: str, job: Callable[[], Any]) -> None:
        try:
            self.events.put((kind, job()))
        except Exception as error:
            self.events.put(("error", f"{kind}: {error}"))
        finally:
            self.events.put(("job_done", kind))

    def _poll_events(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break

            if kind == "hotkey":
                self.ao_pressionar_atalho()
            elif kind == "library":
                self.games = payload["games"]
                self.games_by_id = {game["appid"]: game for game in self.games}
                self.library_loaded = True
                self._render_library()
                self._start_library_art_downloads()
                shared_count = sum(
                    game["source"] == "Compartilhado (instalado)" for game in self.games
                )
                status = (
                    f"{len(self.games)} jogos carregados; "
                    f"{shared_count} compartilhados encontrados instalados."
                )
                if payload["warnings"]:
                    status += " " + " ".join(payload["warnings"])
                self.status_var.set(status)
            elif kind == "game":
                app_id, data = payload
                self.game_data_cache[app_id] = data
                self._render_library()
                if self.selected_app_id == app_id:
                    self._render_game(data)
                self._start_artwork_download(app_id, data)
                self.status_var.set(f"Dados de {data['name']} carregados.")
            elif kind == "artwork":
                app_id, game_image_bytes, achievement_image_bytes = payload
                self.artwork_loading.discard(app_id)
                game_image = (
                    self._photo_from_bytes(game_image_bytes, (180, 102))
                    if game_image_bytes
                    else None
                )
                achievement_images = [
                    self._photo_from_bytes(image_bytes, (34, 34))
                    if image_bytes
                    else None
                    for image_bytes in achievement_image_bytes
                ]
                self.artwork_cache[app_id] = (game_image, achievement_images)
                if self.selected_app_id == app_id:
                    self._render_game(self.game_data_cache[app_id])
            elif kind == "library_artwork":
                app_id, image_bytes = payload
                self.library_art_loading.discard(app_id)
                if image_bytes:
                    photo = self._photo_from_bytes(image_bytes, (38, 38))
                    self.library_photo_refs[app_id] = photo
                    if self.library_tree.exists(str(app_id)):
                        self.library_tree.item(str(app_id), image=photo)
            elif kind == "guide":
                self._mostrar_overlay(payload)
                self.status_var.set("Guia pronto.")
            elif kind == "status":
                self.status_var.set(payload)
            elif kind == "error":
                self.status_var.set(payload)
                if payload.startswith("game:"):
                    game = self.games_by_id.get(self.selected_app_id or -1, {})
                    self.game_title_var.set(game.get("name", "Jogo selecionado"))
                    self.game_summary_var.set(
                        "Falha ao carregar. Veja o detalhe do erro nesta janela."
                    )
                    self.progress.configure(value=0)
                    self._clear_achievements()
                    self._set_description(payload.partition(":")[2].strip())
                messagebox.showerror("TrueConquest", payload, parent=self.root)
            elif kind == "job_done":
                self.busy = False
                if self.pending_app_id is not None:
                    app_id = self.pending_app_id
                    self.pending_app_id = None
                    self._load_selected_game(app_id)

        self.root.after(100, self._poll_events)

    def _render_library(self) -> None:
        selected = self.selected_app_id
        query = self.search_var.get().casefold().strip()
        for item in self.library_tree.get_children():
            self.library_tree.delete(item)
        for game in self.games:
            if query and query not in game["name"].casefold():
                continue
            app_id = game["appid"]
            data = self.game_data_cache.get(app_id)
            completion = f"{data['completion']:.1f}%" if data else "—"
            source = "Família" if game["source"] == "Compartilhado (instalado)" else (
                "Instalado" if game["installed"] else "Steam"
            )
            photo = self.library_photo_refs.get(app_id)
            if photo is None and game.get("image_path"):
                try:
                    photo = self._photo_from_bytes(
                        Path(game["image_path"]).read_bytes(),
                        (38, 38),
                    )
                except (OSError, UnidentifiedImageError):
                    photo = None
                if photo is not None:
                    self.library_photo_refs[app_id] = photo
            item_options: dict[str, Any] = {
                "text": game["name"],
                "values": (completion, source),
            }
            if photo is not None:
                item_options["image"] = photo
            self.library_tree.insert(
                "",
                "end",
                iid=str(app_id),
                **item_options,
            )
        if selected is not None and self.library_tree.exists(str(selected)):
            self.library_tree.selection_set(str(selected))
            self.library_tree.see(str(selected))

    def _start_library_art_downloads(self) -> None:
        games = [
            game
            for game in self.games
            if game["installed"]
            and game["appid"] not in self.library_photo_refs
            and game["appid"] not in self.library_art_loading
        ]
        if not games:
            return
        self.library_art_loading.update(game["appid"] for game in games)
        threading.Thread(
            target=self._download_library_artwork,
            args=(games,),
            daemon=True,
        ).start()

    def _download_library_artwork(self, games: list[dict[str, Any]]) -> None:
        with ThreadPoolExecutor(max_workers=8) as executor:
            jobs = {
                executor.submit(
                    _download_image,
                    f"https://cdn.akamai.steamstatic.com/steam/apps/{game['appid']}/header.jpg",
                ): game["appid"]
                for game in games
            }
            for future in as_completed(jobs):
                self.events.put(
                    ("library_artwork", (jobs[future], future.result()))
                )

    @staticmethod
    def _photo_from_bytes(
        image_bytes: bytes,
        size: tuple[int, int],
    ) -> ImageTk.PhotoImage:
        with Image.open(BytesIO(image_bytes)) as image:
            fitted = ImageOps.fit(
                image.convert("RGB"),
                size,
                method=Image.Resampling.LANCZOS,
            )
            return ImageTk.PhotoImage(fitted)

    def _start_artwork_download(self, app_id: int, data: dict[str, Any]) -> None:
        if app_id in self.artwork_cache or app_id in self.artwork_loading:
            return
        self.artwork_loading.add(app_id)
        game = self.games_by_id.get(app_id, {})
        threading.Thread(
            target=self._download_game_artwork,
            args=(app_id, game, data),
            daemon=True,
        ).start()

    def _download_game_artwork(
        self,
        app_id: int,
        game: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        game_image = _load_image_bytes(game.get("image_path"), data["header_url"])
        achievement_bytes: list[bytes | None] = [None] * len(data["achievements"])
        with ThreadPoolExecutor(max_workers=8) as executor:
            jobs = {
                executor.submit(_download_image, achievement["icon_url"]): index
                for index, achievement in enumerate(data["achievements"])
                if achievement.get("icon_url")
            }
            for future in as_completed(jobs):
                achievement_bytes[jobs[future]] = future.result()
        self.events.put(("artwork", (app_id, game_image, achievement_bytes)))

    def _on_game_selected(self, event: tk.Event) -> None:
        selection = event.widget.selection()
        if not selection:
            return
        try:
            app_id = int(selection[0])
        except ValueError:
            return
        self.selected_app_id = app_id
        cached = self.game_data_cache.get(app_id)
        if cached is not None:
            self._render_game(cached)
        else:
            game = self.games_by_id.get(app_id, {})
            self.game_title_var.set(game.get("name", f"App {app_id}"))
            self.game_summary_var.set("Carregando conquistas e progresso...")
            self.progress.configure(value=0)
            self._clear_achievements()
            self._load_selected_game(app_id)

    def _load_selected_game(self, app_id: int) -> None:
        if self.config is None:
            return
        if app_id in self.game_data_cache:
            if self.selected_app_id == app_id:
                self._render_game(self.game_data_cache[app_id])
            return
        if self.busy:
            self.pending_app_id = app_id
            return
        self.status_var.set("Consultando as conquistas deste jogo na Steam...")
        config = self.config
        game = self.games_by_id.get(app_id, {})

        def report_progress(message: str) -> None:
            self.events.put(("status", message))

        self._start_job(
            "game",
            lambda: (
                app_id,
                buscar_dados_jogo(
                    config,
                    app_id,
                    game.get("image_path"),
                    report_progress,
                ),
            ),
        )

    def _clear_achievements(self) -> None:
        for item in self.achievement_tree.get_children():
            self.achievement_tree.delete(item)
        self._set_description("")

    def _render_game(self, data: dict[str, Any]) -> None:
        self.game_title_var.set(data["name"])
        library_game = self.games_by_id.get(self.selected_app_id or -1, {})
        hours = library_game.get("playtime_forever", 0) / 60
        source = library_game.get("source", "Biblioteca Steam")
        self.game_summary_var.set(
            f"{data['unlocked']} de {data['total']} conquistas desbloqueadas "
            f"({data['completion']:.1f}%) · {hours:.1f} h jogadas · {source}"
        )
        self.progress.configure(value=data["completion"])
        image = self.artwork_cache.get(self.selected_app_id or -1, (None, []))[0]
        self.game_art_photo = image
        if image is None:
            self.game_art_label.configure(text="STEAM", image="")
        else:
            self.game_art_label.configure(text="", image=image)
        self._clear_achievements()
        icon_images = self.artwork_cache.get(self.selected_app_id or -1, (None, []))[1]
        for index, achievement in enumerate(data["achievements"]):
            unlocked = achievement["unlocked"]
            icon_image = icon_images[index] if index < len(icon_images) else None
            item_options = {
                "text": achievement["name"],
                "values": ("Desbloqueada" if unlocked else "Pendente",),
                "tags": ("unlocked" if unlocked else "locked",),
            }
            if icon_image is not None:
                item_options["image"] = icon_image
            self.achievement_tree.insert(
                "",
                "end",
                iid=str(index),
                **item_options,
            )

    def _on_achievement_selected(self, event: tk.Event) -> None:
        selection = event.widget.selection()
        if not selection or self.selected_app_id is None:
            return
        data = self.game_data_cache.get(self.selected_app_id)
        if data is None:
            return
        achievement = data["achievements"][int(selection[0])]
        self._set_description(achievement["description"])

    def _set_description(self, text: str) -> None:
        self.description_text.configure(state="normal")
        self.description_text.delete("1.0", tk.END)
        self.description_text.insert("1.0", text)
        self.description_text.configure(state="disabled")

    def ao_pressionar_atalho(self) -> None:
        if self.config is None:
            self.status_var.set("Configure suas chaves antes de pedir um guia.")
            self.abrir_configuracoes()
            return
        config = self.config
        if self.selected_app_id is None:
            self.status_var.set("Selecione um jogo da biblioteca antes de pedir um guia.")
            return
        if self.busy:
            self.status_var.set("Aguarde a operação atual terminar para pedir o guia.")
            return
        game_data = self.game_data_cache.get(self.selected_app_id)
        if game_data is None:
            self._load_selected_game(self.selected_app_id)
            self.status_var.set("Carregue as conquistas do jogo antes de pedir o guia.")
            return
        remaining = [
            achievement
            for achievement in game_data["achievements"]
            if not achievement["unlocked"]
        ]
        if not remaining:
            messagebox.showinfo(
                "TrueConquest",
                "Você já desbloqueou todas as conquistas deste jogo.",
                parent=self.root,
            )
            return
        self.status_var.set("Capturando a tela e pedindo recomendações à IA...")
        try:
            screenshot = self._capture_game_screen()
        except Exception as error:
            self.status_var.set(f"Não foi possível capturar a tela: {error}")
            messagebox.showerror(
                "TrueConquest",
                f"Não foi possível capturar a tela:\n{error}",
                parent=self.root,
            )
            return
        self._start_job(
            "guide",
            lambda: consultar_ia(
                game_data["name"],
                remaining,
                screenshot,
                config,
            ),
        )

    def _capture_game_screen(self) -> Image.Image:
        window = self.overlay_window
        overlay_was_visible = (
            window is not None
            and window.winfo_exists()
            and window.state() != "withdrawn"
        )
        try:
            if overlay_was_visible:
                window.withdraw()
                self.root.update_idletasks()
            return tirar_print()
        finally:
            if overlay_was_visible and window.winfo_exists():
                window.deiconify()
                window.lift()

    def _mostrar_overlay(self, texto_guia: str) -> None:
        window = self.overlay_window
        if window is None or not window.winfo_exists():
            window = tk.Toplevel(self.root)
            self.overlay_window = window
            x = self.config.overlay_x if self.config else 40
            y = self.config.overlay_y if self.config else 40
            x_offset = f"+{x}" if x >= 0 else str(x)
            y_offset = f"+{y}" if y >= 0 else str(y)
            window.geometry(f"530x470{x_offset}{y_offset}")
            window.attributes("-topmost", True)
            window.attributes("-alpha", 0.88)
            window.configure(bg="#1e1e1e")
            window.title("TrueConquest — arraste a barra para mover · F9 atualiza")
            window.protocol("WM_DELETE_WINDOW", self._hide_overlay)
            window.bind("<Configure>", self._schedule_overlay_position_save, add="+")
            title = tk.Label(
                window,
                text="Próximos passos · arraste pela barra de título para mover",
                fg="#00ffcc",
                bg="#1e1e1e",
                font=("Segoe UI", 11, "bold"),
            )
            title.pack(pady=8)
            self.overlay_text = scrolledtext.ScrolledText(
                window,
                wrap=tk.WORD,
                bg="#2d2d2d",
                fg="#ffffff",
                font=("Segoe UI", 10),
                padx=10,
                pady=10,
            )
            self.overlay_text.pack(expand=True, fill="both", padx=10, pady=(0, 10))

        if self.overlay_text is None:
            raise RuntimeError("Não foi possível criar o conteúdo do overlay.")
        self.overlay_text.configure(state="normal")
        self.overlay_text.delete("1.0", tk.END)
        self.overlay_text.insert(tk.INSERT, texto_guia)
        self.overlay_text.configure(state="disabled")
        window.attributes("-topmost", True)
        window.deiconify()
        window.lift()

    def _hide_overlay(self) -> None:
        if self.overlay_window is not None and self.overlay_window.winfo_exists():
            self.overlay_window.withdraw()

    def _schedule_overlay_position_save(self, event: tk.Event) -> None:
        if (
            event.widget is not self.overlay_window
            or self.overlay_window is None
            or self.config is None
        ):
            return
        if self.overlay_position_job is not None:
            self.root.after_cancel(self.overlay_position_job)
        self.overlay_position_job = self.root.after(
            350,
            self._save_overlay_position,
        )

    def _save_overlay_position(self) -> None:
        self.overlay_position_job = None
        window = self.overlay_window
        if (
            self.config is None
            or window is None
            or not window.winfo_exists()
        ):
            return
        x, y = window.winfo_x(), window.winfo_y()
        if (x, y) == (self.config.overlay_x, self.config.overlay_y):
            return
        updated_config = replace(self.config, overlay_x=x, overlay_y=y)
        try:
            salvar_config(updated_config)
        except OSError as error:
            self.status_var.set(f"Não foi possível salvar a posição do overlay: {error}")
            messagebox.showerror(
                "TrueConquest",
                f"Não foi possível salvar a posição do overlay:\n{error}",
                parent=window,
            )
            return
        self.config = updated_config

    def close(self) -> None:
        if self.overlay_position_job is not None:
            self.root.after_cancel(self.overlay_position_job)
        if self.hotkey_handle is not None:
            keyboard.remove_hotkey(self.hotkey_handle)
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    GuiaConquistasApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
