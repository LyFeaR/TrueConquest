import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import guia_conquistas as app


class ConfigTests(unittest.TestCase):
    def test_create_rejects_invalid_steam_id(self):
        with self.assertRaisesRegex(ValueError, "17 dígitos"):
            app.Config.create("steam-key", "123", "gemini-key", "", "f9")

    def test_create_rejects_too_small_overlay_size(self):
        with self.assertRaisesRegex(ValueError, "360 x 340"):
            app.Config.create(
                "steam-key",
                "76561198000000000",
                "gemini-key",
                "",
                "f9",
                overlay_width=300,
            )

    def test_create_rejects_out_of_range_overlay_opacity(self):
        with self.assertRaisesRegex(ValueError, "entre 40% e 100%"):
            app.Config.create(
                "steam-key",
                "76561198000000000",
                "gemini-key",
                "",
                "f9",
                overlay_opacity=30,
            )

    def test_old_default_overlay_size_migrates_to_compact_design(self):
        legacy_settings = {
            "steam_api_key": "steam-key",
            "steam_id": "76561198000000000",
            "gemini_api_key": "gemini-key",
            "gemini_model": "gemini-2.5-flash",
            "atalho": "f9",
            "overlay_width": 530,
            "overlay_height": 520,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.dat"
            path.write_bytes(
                app.CONFIG_MAGIC + json.dumps(legacy_settings).encode("utf-8")
            )
            with (
                patch.object(app, "_config_path", return_value=path),
                patch.object(
                    app,
                    "_dpapi_transform",
                    side_effect=lambda data, protect: data,
                ),
            ):
                config = app.carregar_config()

        self.assertEqual((config.overlay_width, config.overlay_height), (400, 460))
        self.assertEqual(config.overlay_opacity, 90)


class ProgressStylingTests(unittest.TestCase):
    def test_progress_gradient_grows_stronger_as_completion_increases(self):
        muted = "#2a475e"
        strong = "#66c0f4"
        early = app._progress_gradient_colors(20, muted, strong)
        late = app._progress_gradient_colors(80, muted, strong)
        complete = app._progress_gradient_colors(100, muted, strong)

        def brightness(color):
            return sum(int(color[index : index + 2], 16) for index in (1, 3, 5))

        self.assertLess(brightness(early[0]), brightness(late[0]))
        self.assertLess(brightness(early[1]), brightness(late[1]))
        self.assertLess(brightness(late[0]), brightness(late[1]))
        self.assertEqual(complete[1], strong)


class RoundedPanelResizeTests(unittest.TestCase):
    def test_resize_events_render_only_the_latest_size(self):
        class FakePanel:
            def __init__(self):
                self._render_job = None
                self._pending_size = None
                self.scheduled = []
                self.rendered = []

            def after(self, delay, callback):
                self.scheduled.append((delay, callback))
                return "render-job"

            def _render_background(self, width, height):
                self.rendered.append((width, height))

            def _render_pending_background(self):
                app.RoundedPanel._render_pending_background(self)

        panel = FakePanel()
        first_event = type("Event", (), {"width": 800, "height": 600})()
        latest_event = type("Event", (), {"width": 960, "height": 720})()

        app.RoundedPanel._on_configure(panel, first_event)
        app.RoundedPanel._on_configure(panel, latest_event)

        self.assertEqual(len(panel.scheduled), 1)
        delay, render = panel.scheduled[0]
        self.assertEqual(delay, 16)
        render()

        self.assertEqual(panel.rendered, [(960, 720)])
        self.assertIsNone(panel._render_job)

    def test_background_is_rasterized_at_display_size(self):
        class FakeCanvas:
            def __init__(self):
                self.image_id = None
                self.image = None

            def itemconfigure(self, item, **kwargs):
                self.image_id = item
                self.image = kwargs["image"]

        panel = app.RoundedPanel.__new__(app.RoundedPanel)
        panel._fill = "#1b2838"
        panel._radius = 18
        panel._rendered_size = None
        panel._background_photo = None
        panel._canvas = FakeCanvas()
        panel._background_id = "background"
        rendered = []

        def fake_photo(image, master):
            rendered.append((image.size, master))
            return image

        with patch.object(app.ImageTk, "PhotoImage", side_effect=fake_photo):
            panel._render_background(800, 500)

        self.assertEqual(rendered, [((800, 500), panel._canvas)])
        self.assertEqual(panel._canvas.image_id, "background")
        self.assertEqual(panel._rendered_size, (800, 500))


class MainWindowResizeTests(unittest.TestCase):
    def test_fast_resize_events_are_coalesced_and_clamped(self):
        class FakeRoot:
            def __init__(self):
                self.scheduled = []
                self.cancelled = []
                self.geometries = []

            def after(self, delay, callback):
                self.scheduled.append((delay, callback))
                return "resize-job"

            def after_cancel(self, job):
                self.cancelled.append(job)

            def geometry(self, geometry):
                self.geometries.append(geometry)

            def winfo_x(self):
                return 12

            def winfo_y(self):
                return 34

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.root = FakeRoot()
        window.main_resize_origin = (100, 100, 1120, 740)
        window.main_resize_job = None
        window.main_resize_size = None

        window._resize_main(type("Event", (), {"x_root": 110, "y_root": 110})())
        window._resize_main(type("Event", (), {"x_root": -1000, "y_root": -1000})())

        self.assertEqual(len(window.root.scheduled), 1)
        self.assertEqual(window.root.scheduled[0][0], 16)
        window._finish_main_resize(type("Event", (), {})())

        self.assertEqual(window.root.cancelled, ["resize-job"])
        self.assertEqual(window.root.geometries, ["1000x740+12+34"])
        self.assertIsNone(window.main_resize_origin)


class OverlayResizeTests(unittest.TestCase):
    def test_fast_resize_events_are_coalesced_and_clamped(self):
        class FakeRoot:
            def __init__(self):
                self.scheduled = []
                self.cancelled = []

            def after(self, delay, callback):
                self.scheduled.append((delay, callback))
                return "resize-job"

            def after_cancel(self, job):
                self.cancelled.append(job)

        class FakeOverlay:
            def __init__(self):
                self.geometries = []

            def winfo_exists(self):
                return True

            def winfo_x(self):
                return 12

            def winfo_y(self):
                return 34

            def geometry(self, geometry):
                self.geometries.append(geometry)

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.root = FakeRoot()
        window.overlay_window = FakeOverlay()
        window.overlay_resize_origin = (100, 100, 400, 460)
        window.overlay_resize_job = None
        window.overlay_resize_size = None

        window._resize_overlay(type("Event", (), {"x_root": 110, "y_root": 110})())
        window._resize_overlay(
            type("Event", (), {"x_root": -1000, "y_root": -1000})()
        )

        self.assertEqual(len(window.root.scheduled), 1)
        self.assertEqual(window.root.scheduled[0][0], 16)
        window._finish_overlay_resize(type("Event", (), {})())

        self.assertEqual(window.root.cancelled, ["resize-job"])
        self.assertEqual(
            window.overlay_window.geometries,
            ["360x340+12+34"],
        )
        self.assertIsNone(window.overlay_resize_origin)


class ImageDownloadTests(unittest.TestCase):
    def test_download_workers_are_daemon_threads(self):
        worker_daemon_flags = []

        def fake_download(url):
            worker_daemon_flags.append(app.threading.current_thread().daemon)
            return url.encode()

        with patch.object(app, "_download_image", side_effect=fake_download):
            downloaded = list(app._download_images(["first", "second"]))

        self.assertEqual(sorted(downloaded), [(0, b"first"), (1, b"second")])
        self.assertEqual(worker_daemon_flags, [True, True])


class AppCloseTests(unittest.TestCase):
    def test_root_is_destroyed_even_if_hotkey_cleanup_fails(self):
        class FakeRoot:
            def __init__(self):
                self.destroyed = False

            def destroy(self):
                self.destroyed = True

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.root = FakeRoot()
        window.overlay_position_job = None
        window.hotkey_handle = "hotkey"
        window.overlay_toggle_hotkey_handle = "overlay-toggle"

        with (
            patch.object(window, "_save_overlay_opacity"),
            patch.object(window, "_stop_overlay_animation"),
            patch.object(
                app.keyboard,
                "remove_hotkey",
                side_effect=RuntimeError,
            ) as remove_hotkey,
            self.assertRaises(RuntimeError),
        ):
            window.close()

        self.assertTrue(window.root.destroyed)
        self.assertEqual(remove_hotkey.call_count, 2)


class TaskbarWindowTests(unittest.TestCase):
    def test_borderless_window_gets_taskbar_app_style(self):
        class FakeWindow:
            def wm_frame(self):
                return "0x1234"

        class FakeFunction:
            def __init__(self, result):
                self.result = result
                self.calls = []

            def __call__(self, *args):
                self.calls.append(args)
                return self.result

        class FakeUser32:
            def __init__(self):
                self.GetWindowLongW = FakeFunction(0x80)
                self.SetWindowLongW = FakeFunction(0x80)
                self.SetWindowPos = FakeFunction(1)

        user32 = FakeUser32()
        fake_windll = type("FakeWindll", (), {"user32": user32})()
        with patch.object(app.ctypes, "windll", fake_windll):
            app._set_taskbar_app_window(FakeWindow())

        updated_style = user32.SetWindowLongW.calls[0][2]
        self.assertTrue(updated_style & 0x00040000)
        self.assertFalse(updated_style & 0x00000080)
        self.assertEqual(user32.SetWindowPos.calls[0][-1], 0x0027)


class SteamDataTests(unittest.TestCase):
    def setUp(self):
        self.config = app.Config.create(
            "steam-key",
            "76561198000000000",
            "gemini-key",
            "",
            "f9",
        )

    def test_library_normalizes_games(self):
        data = {
            "response": {
                "games": [
                    {"appid": 42, "name": "Jogo", "playtime_forever": 180},
                    {"appid": 7, "name": "Outro", "playtime_forever": 0},
                    {"appid": "inválido", "name": "Ignorado"},
                ]
            }
        }
        with (
            patch.object(app, "_steam_library_roots", return_value=([], [])),
            patch.object(app, "_installed_steam_games", return_value=[]),
            patch.object(app, "_steam_get_json", return_value=data),
        ):
            result = app.buscar_biblioteca(self.config)

        games = result["games"]
        self.assertEqual([game["appid"] for game in games], [42, 7])
        self.assertEqual(games[0]["playtime_forever"], 180)
        self.assertEqual(result["warnings"], [])

    def test_game_completion_counts_unlocked_achievements(self):
        player_data = {
            "playerstats": {
                "success": True,
                "gameName": "Jogo",
                "achievements": [
                    {"apiname": "A", "achieved": 1},
                    {"apiname": "B", "achieved": 0},
                ],
            }
        }
        schema_data = {
            "game": {
                "availableGameStats": {
                    "achievements": [
                        {"name": "A", "displayName": "Primeira", "description": "Descrição A"},
                        {"name": "B", "displayName": "Segunda", "description": "Descrição B"},
                    ]
                }
            }
        }
        with patch.object(
            app,
            "_steam_get_json",
            side_effect=[player_data, schema_data],
        ):
            data = app.buscar_dados_jogo(self.config, 42)

        self.assertEqual(data["completion"], 50.0)
        self.assertEqual((data["unlocked"], data["total"]), (1, 2))
        self.assertEqual(data["achievements"][1]["name"], "Segunda")
        self.assertFalse(data["achievements"][1]["unlocked"])


class ListFilterTests(unittest.TestCase):
    def setUp(self):
        self.games = [
            {
                "appid": 1,
                "name": "Alpha",
                "installed": False,
                "source": "Biblioteca Steam",
                "playtime_forever": 120,
            },
            {
                "appid": 2,
                "name": "Beta",
                "installed": True,
                "source": "Instalado",
                "playtime_forever": 60,
            },
            {
                "appid": 3,
                "name": "Gamma",
                "installed": True,
                "source": "Compartilhado (instalado)",
                "playtime_forever": 240,
            },
        ]
        self.game_data_cache = {
            1: {"completion": 95.0},
            2: {"completion": 25.0},
            3: {"completion": 60.0},
        }

    def test_game_scope_filters_install_state_and_family_library(self):
        installed = app._filter_sort_games(
            self.games, "", "Instalados", "Nome A–Z", self.game_data_cache
        )
        not_installed = app._filter_sort_games(
            self.games, "", "Não instalados", "Nome A–Z", self.game_data_cache
        )
        family = app._filter_sort_games(
            self.games, "", "Família", "Nome A–Z", self.game_data_cache
        )

        self.assertEqual([game["appid"] for game in installed], [2, 3])
        self.assertEqual([game["appid"] for game in not_installed], [1])
        self.assertEqual([game["appid"] for game in family], [3])

    def test_game_sorting_handles_completion_playtime_and_unloaded_games(self):
        games_with_unloaded = self.games + [
            {
                "appid": 4,
                "name": "Delta",
                "installed": False,
                "source": "Biblioteca Steam",
                "playtime_forever": 0,
            }
        ]
        highest = app._filter_sort_games(
            games_with_unloaded,
            "",
            "Todos",
            "Maior conclusão",
            self.game_data_cache,
        )
        lowest = app._filter_sort_games(
            self.games, "", "Todos", "Menor conclusão", self.game_data_cache
        )
        most_played = app._filter_sort_games(
            self.games, "", "Todos", "Mais jogados", self.game_data_cache
        )

        self.assertEqual([game["appid"] for game in highest], [1, 3, 2, 4])
        self.assertEqual([game["appid"] for game in lowest], [2, 3, 1])
        self.assertEqual([game["appid"] for game in most_played], [3, 1, 2])

    def test_achievement_filter_and_sort_preserve_original_indexes(self):
        achievements = [
            {"name": "Zulu", "unlocked": True},
            {"name": "Apple", "unlocked": False},
            {"name": "Bravo", "unlocked": True},
        ]

        completed = app._filter_sort_achievements(
            achievements, "", "Concluídas", "Nome A–Z"
        )
        searched = app._filter_sort_achievements(
            achievements, "rav", "Todas", "Ordem original"
        )
        unlocked_first = app._filter_sort_achievements(
            achievements, "", "Todas", "Desbloqueadas primeiro"
        )

        self.assertEqual([index for index, _ in completed], [2, 0])
        self.assertEqual([index for index, _ in searched], [2])
        self.assertEqual([index for index, _ in unlocked_first], [2, 0, 1])


class GeminiGuideTests(unittest.TestCase):
    def test_client_remains_open_while_generating_guide(self):
        client_states = []

        class FakeModels:
            def __init__(self, state):
                self.state = state

            def generate_content(self, **kwargs):
                if self.state["closed"]:
                    raise RuntimeError("Cannot send a request as the client has been closed.")
                return type("Response", (), {"text": "Passos recomendados"})()

        class FakeClient:
            def __init__(self, **kwargs):
                self.state = {"closed": False}
                self.models = FakeModels(self.state)
                client_states.append(self.state)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.state["closed"] = True

            def __del__(self):
                self.state["closed"] = True

        config = app.Config.create(
            "steam-key",
            "76561198000000000",
            "gemini-key",
            "",
            "f9",
        )
        achievements = [{"name": "Conquista", "id": "A", "description": "Descrição"}]
        screenshot = app.Image.new("RGB", (2, 2))
        with patch.object(app.genai, "Client", side_effect=FakeClient):
            result = app.consultar_ia("Jogo", achievements, screenshot, config)

        self.assertEqual(result, "Passos recomendados")
        self.assertTrue(client_states[0]["closed"])


class OverlayBehaviorTests(unittest.TestCase):
    def test_ai_recommendations_are_ranked_by_their_order_in_response(self):
        achievements = [
            {"id": "A", "name": "First", "unlocked": False},
            {"id": "B", "name": "Second", "unlocked": False},
            {"id": "C", "name": "Already done", "unlocked": True},
        ]

        ranked = app._rank_ai_recommendations(
            "1. **Second** — almost done\n2. First — next",
            achievements,
        )

        self.assertEqual([item["id"] for item in ranked], ["B", "A"])

    def test_capture_hides_and_restores_visible_overlay(self):
        class FakeRoot:
            def update_idletasks(self):
                pass

        class FakeOverlay:
            def __init__(self):
                self.visible = True

            def winfo_exists(self):
                return True

            def state(self):
                return "normal" if self.visible else "withdrawn"

            def withdraw(self):
                self.visible = False

            def deiconify(self):
                self.visible = True

            def lift(self):
                pass

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.root = FakeRoot()
        window.overlay_window = FakeOverlay()

        def capture_without_overlay():
            self.assertFalse(window.overlay_window.visible)
            return "screenshot"

        with patch.object(app, "tirar_print", side_effect=capture_without_overlay):
            screenshot = window._capture_game_screen()

        self.assertEqual(screenshot, "screenshot")
        self.assertTrue(window.overlay_window.visible)

    def test_toggle_hotkey_hides_and_restores_overlay(self):
        class FakeOverlay:
            def __init__(self):
                self.visible = True

            def winfo_exists(self):
                return True

            def state(self):
                return "normal" if self.visible else "withdrawn"

            def withdraw(self):
                self.visible = False

            def deiconify(self):
                self.visible = True

            def lift(self):
                pass

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.overlay_hidden = False
        window.overlay_window = FakeOverlay()
        window._stop_overlay_animation = lambda: None

        window._toggle_overlay_visibility()
        self.assertFalse(window.overlay_window.visible)
        self.assertTrue(window.overlay_hidden)

        window._toggle_overlay_visibility()
        self.assertTrue(window.overlay_window.visible)
        self.assertFalse(window.overlay_hidden)

    def test_opacity_control_updates_window_and_label(self):
        class FakeWindow:
            def __init__(self):
                self.opacity = None

            def winfo_exists(self):
                return True

            def attributes(self, name, value):
                self.opacity = value

        class FakeLabel:
            def configure(self, **kwargs):
                self.text = kwargs["text"]

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.overlay_opacity_label = FakeLabel()
        window.overlay_window = FakeWindow()
        window._on_overlay_opacity_changed("75")

        self.assertEqual(window.overlay_window.opacity, 0.75)
        self.assertEqual(window.overlay_opacity_label.text, "75%")


class AchievementRenderingTests(unittest.TestCase):
    def test_renders_achievements_before_icons_are_loaded(self):
        class FakeVariable:
            def __init__(self, value=""):
                self.value = value

            def set(self, value):
                self.value = value

            def get(self):
                return self.value

        class FakeWidget:
            def set(self, value):
                self.value = value

            def configure(self, **kwargs):
                pass

        class FakeTree:
            def __init__(self):
                self.rows = []

            def insert(self, parent, index, iid, **options):
                if "image" in options and options["image"] is None:
                    raise ValueError('value for "-image" missing')
                self.rows.append((iid, options))

        window = app.GuiaConquistasApp.__new__(app.GuiaConquistasApp)
        window.game_title_var = FakeVariable()
        window.game_summary_var = FakeVariable()
        window.achievement_search_var = FakeVariable()
        window.achievement_status_var = FakeVariable("Todas")
        window.achievement_sort_var = FakeVariable("Ordem original")
        window.games_by_id = {
            42: {"playtime_forever": 0, "source": "Biblioteca Steam"}
        }
        window.selected_app_id = 42
        window.artwork_cache = {}
        window.progress = FakeWidget()
        window.game_art_label = FakeWidget()
        window.achievement_tree = FakeTree()
        window._clear_achievements = lambda: None
        window._show_overlay_panel = lambda data: None

        window._render_game(
            {
                "name": "Jogo",
                "unlocked": 1,
                "total": 2,
                "completion": 50.0,
                "achievements": [
                    {"name": "Primeira", "unlocked": True},
                    {"name": "Segunda", "unlocked": False},
                ],
            }
        )

        self.assertEqual(len(window.achievement_tree.rows), 2)
        self.assertEqual(
            [row[1]["text"] for row in window.achievement_tree.rows],
            ["Primeira", "Segunda"],
        )
        self.assertEqual(window.progress.value, 50.0)


class InstalledLibraryTests(unittest.TestCase):
    def test_reads_installed_appmanifest_and_local_art(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            steamapps = root / "steamapps"
            steamapps.mkdir()
            appcache = root / "appcache" / "librarycache"
            appcache.mkdir(parents=True)
            (steamapps / "appmanifest_123.acf").write_text(
                '"AppState" { "appid" "123" "name" "Jogo da Família" '
                '"installdir" "FamilyGame" }',
                encoding="utf-8",
            )
            art = appcache / "123_icon.jpg"
            art.write_bytes(b"steam-art")

            games = app._installed_steam_games([root])

        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["appid"], 123)
        self.assertEqual(games[0]["name"], "Jogo da Família")
        self.assertEqual(games[0]["install_dir"], "FamilyGame")
        self.assertEqual(games[0]["image_path"], str(art))

    def test_adds_installed_shared_games_not_returned_by_owned_games_api(self):
        owned = {
            "response": {
                "games": [
                    {"appid": 42, "name": "Meu jogo", "playtime_forever": 180}
                ]
            }
        }
        installed = [
            {
                "appid": 91,
                "name": "Jogo compartilhado",
                "playtime_forever": 0,
                "installed": True,
                "install_dir": "SharedGame",
                "image_path": None,
            }
        ]
        with (
            patch.object(app, "_steam_library_roots", return_value=([], [])),
            patch.object(app, "_installed_steam_games", return_value=installed),
            patch.object(app, "_steam_get_json", return_value=owned),
        ):
            result = app.buscar_biblioteca(
                app.Config.create("steam-key", "76561198000000000", "gemini-key", "", "f9")
            )

        games = {game["appid"]: game for game in result["games"]}
        self.assertEqual(games[91]["source"], "Compartilhado (instalado)")
        self.assertEqual(games[42]["source"], "Biblioteca Steam")


@unittest.skipUnless(os.name == "nt", "O armazenamento seguro usa Windows DPAPI.")
class EncryptedSettingsTests(unittest.TestCase):
    def test_settings_are_encrypted_and_can_be_loaded(self):
        config = app.Config.create(
            "steam-secret-test",
            "76561198000000000",
            "gemini-secret-test",
            "gemini-2.5-flash",
            "f9",
            235,
            145,
            620,
            510,
            73,
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.dat"
            with patch.object(app, "_config_path", return_value=path):
                app.salvar_config(config)
                encrypted = path.read_bytes()
                loaded = app.carregar_config()

        self.assertNotIn(b"steam-secret-test", encrypted)
        self.assertNotIn(b"gemini-secret-test", encrypted)
        self.assertEqual(loaded, config)


if __name__ == "__main__":
    unittest.main()
