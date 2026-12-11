import unittest
import os
from unittest.mock import patch

from actions import spotify_connect
from actions import open_app


class FakeSpotify:
    def __init__(self, active=None):
        self.players = [
            {"id": "local", "name": "TEST-PC", "type": "Computer", "is_active": active == "local"},
            {"id": "remote", "name": "OUTRO-PC", "type": "Computer", "is_active": active == "remote"},
        ]
        self.transfers = []
        self.starts = []

    def devices(self):
        return {"devices": [dict(player) for player in self.players]}

    def transfer_playback(self, device_id, force_play=False):
        self.transfers.append((device_id, force_play))
        for player in self.players:
            player["is_active"] = player["id"] == device_id

    def start_playback(self, device_id, **kwargs):
        self.starts.append((device_id, kwargs))

    def current_playback(self):
        if not self.starts:
            return {}
        return {"is_playing": True, "device": {"id": self.starts[-1][0]}}


class SpotifyDeviceTests(unittest.TestCase):
    def test_preparation_does_not_open_duplicate_desktop(self):
        with patch.object(spotify_connect, "_spotify_desktop_running", return_value=True), \
             patch.object(spotify_connect.subprocess, "Popen") as launch:
            problem, opened = spotify_connect.ensure_spotify_desktop_open()
        self.assertIsNone(problem)
        self.assertFalse(opened)
        launch.assert_not_called()

    def test_preparation_opens_missing_desktop_once(self):
        with patch.object(spotify_connect, "_spotify_desktop_running", return_value=False), \
             patch.object(spotify_connect.Path, "is_file", return_value=True), \
             patch.object(spotify_connect.subprocess, "Popen") as launch:
            problem, opened = spotify_connect.ensure_spotify_desktop_open()
        self.assertIsNone(problem)
        self.assertTrue(opened)
        launch.assert_called_once()

    def test_open_spotify_voice_command_uses_same_single_launcher(self):
        with patch("actions.spotify_connect.ensure_spotify_desktop_open", return_value=(None, True)) as launch:
            message = open_app.open_app({"app_name": "Spotify"})
        launch.assert_called_once()
        self.assertIn("Spotify aberto", message)

    def test_lists_every_visible_player(self):
        text = spotify_connect.devices_text(FakeSpotify(active="local"))
        self.assertIn("TEST-PC", text)
        self.assertIn("OUTRO-PC", text)

    def test_explicit_other_pc_transfers_then_plays_without_local_fallback(self):
        spotify = FakeSpotify(active="local")
        with patch.object(spotify_connect, "activate_local_player") as local, \
             patch.object(spotify_connect.time, "sleep"):
            result = spotify_connect.control(spotify, "play", {"device": "OUTRO-PC"})
        local.assert_not_called()
        self.assertIn("OUTRO-PC", result)
        self.assertEqual(spotify.transfers, [("remote", False)])
        self.assertEqual(spotify.starts, [("remote", {})])

    def test_no_target_uses_this_pc_not_active_other_pc(self):
        spotify = FakeSpotify(active="remote")
        with patch.dict(os.environ, {"JARVIS_SPOTIFY_PREFER_LOCAL": "1", "COMPUTERNAME": "TEST-PC", "JARVIS_SPOTIFY_DEVICE": ""}), \
             patch.object(spotify_connect, "ensure_spotify_desktop_open", return_value=(None, False)), \
             patch.object(spotify_connect.time, "sleep"):
            result = spotify_connect.control(spotify, "play", {})
        self.assertIn("TEST-PC", result)
        self.assertEqual(spotify.transfers, [("local", False)])
        self.assertEqual(spotify.starts, [("local", {})])

    def test_no_target_does_not_play_on_other_pc_when_local_missing(self):
        spotify = FakeSpotify(active="remote")
        spotify.players = spotify.players[1:]
        with patch.dict(os.environ, {"JARVIS_SPOTIFY_PREFER_LOCAL": "1", "COMPUTERNAME": "TEST-PC", "JARVIS_SPOTIFY_DEVICE": ""}), \
             patch.object(spotify_connect, "ensure_spotify_desktop_open", return_value=(None, False)), \
             patch.object(spotify_connect.time, "sleep"):
            result = spotify_connect.control(spotify, "play", {})
        self.assertIn("não apareceu", result)
        self.assertIn("OUTRO-PC", result)
        self.assertEqual(spotify.starts, [])

    def test_play_transfers_only_once_when_local_state_is_delayed(self):
        class DelayedTransfer(FakeSpotify):
            def transfer_playback(self, device_id, force_play=False):
                self.transfers.append((device_id, force_play))

        spotify = DelayedTransfer(active="remote")
        with patch.dict(os.environ, {"JARVIS_SPOTIFY_PREFER_LOCAL": "1", "COMPUTERNAME": "TEST-PC", "JARVIS_SPOTIFY_DEVICE": ""}), \
             patch.object(spotify_connect, "ensure_spotify_desktop_open", return_value=(None, False)), \
             patch.object(spotify_connect.time, "sleep"):
            result = spotify_connect.control(spotify, "play", {})
        self.assertIn("TEST-PC", result)
        self.assertEqual(spotify.transfers, [("local", False)])
        self.assertEqual(spotify.starts, [("local", {})])

    def test_preferred_name_selects_web_player_instead_of_other_pc(self):
        spotify = FakeSpotify(active="remote")
        spotify.players[0]["name"] = "Web Player (Chrome)"
        with patch.dict(os.environ, {"JARVIS_SPOTIFY_PREFER_LOCAL": "1", "COMPUTERNAME": "TEST-PC",
                                      "JARVIS_SPOTIFY_DEVICE": "Web Player (Chrome)"}), \
             patch.object(spotify_connect, "ensure_spotify_desktop_open") as desktop, \
             patch.object(spotify_connect.time, "sleep"):
            result = spotify_connect.control(spotify, "play", {})
        desktop.assert_not_called()
        self.assertIn("Web Player (Chrome)", result)
        self.assertEqual(spotify.starts, [("local", {})])

    def test_missing_named_device_does_not_play_elsewhere(self):
        spotify = FakeSpotify(active="local")
        result = spotify_connect.control(spotify, "play", {"device": "TERCEIRO-PC"})
        self.assertIn("não encontrado", result)
        self.assertEqual(spotify.starts, [])

    def test_does_not_claim_playback_when_player_stays_paused(self):
        spotify = FakeSpotify(active="local")
        spotify.current_playback = lambda: {"is_playing": False, "device": {"id": "local"}}
        with patch.object(spotify_connect.time, "sleep"), \
             patch.object(spotify_connect, "_native_play_local", return_value=False):
            result = spotify_connect.control(spotify, "play", {"device": "TEST-PC"})
        self.assertIn("não começou", result)


if __name__ == "__main__":
    unittest.main()
