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


class AchievementRenderingTests(unittest.TestCase):
    def test_renders_achievements_before_icons_are_loaded(self):
        class FakeVariable:
            def set(self, value):
                self.value = value

        class FakeWidget:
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
        window.games_by_id = {
            42: {"playtime_forever": 0, "source": "Biblioteca Steam"}
        }
        window.selected_app_id = 42
        window.artwork_cache = {}
        window.progress = FakeWidget()
        window.game_art_label = FakeWidget()
        window.achievement_tree = FakeTree()
        window._clear_achievements = lambda: None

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
