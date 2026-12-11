import urllib.parse
from unittest import TestCase
from unittest.mock import Mock, patch

from actions import smart_home


class SpotifyAuthorizationTests(TestCase):
    def test_full_callback_is_bound_to_the_original_attempt_and_consumed_once(self):
        config = {"spotify_client_id": "example-app", "spotify_client_secret": "example-secret"}
        auth = Mock()
        auth.get_authorize_url.side_effect = lambda state: "https://example.test/authorize?state=" + state
        api = Mock()
        api.current_user.return_value = {"display_name": "Fixture"}
        with patch.dict(smart_home._SPOTIFY_PENDING, clear=True), \
             patch.object(smart_home, "_load_config", return_value=config), \
             patch("spotipy.oauth2.SpotifyOAuth", return_value=auth), patch("spotipy.Spotify", return_value=api):
            _, url = smart_home._spotify_generate_auth_url()
            state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
            callback = smart_home.SPOTIFY_REDIRECT_URI + "?code=fake-code&state=" + state
            for invalid in [callback.replace("8888", "8889"), callback.replace(state, "wrong"), callback + "&state=x"]:
                self.assertEqual(smart_home._spotify_process_callback(invalid), smart_home.SPOTIFY_CALLBACK_REJECTED)
            auth.get_access_token.assert_not_called()
            self.assertIn("Fixture", smart_home._spotify_process_callback(callback))
            self.assertEqual(smart_home._spotify_process_callback(callback), smart_home.SPOTIFY_CALLBACK_REJECTED)
            auth.get_access_token.assert_called_once_with("fake-code", check_cache=False)

    def test_expired_or_bare_code_is_rejected_without_network_access(self):
        auth = Mock()
        redirect = smart_home.SPOTIFY_REDIRECT_URI
        with patch.dict(smart_home._SPOTIFY_PENDING, {"test-state": (redirect, 0, auth)}, clear=True):
            self.assertEqual(smart_home._spotify_process_callback(redirect + "?code=test"), smart_home.SPOTIFY_CALLBACK_REJECTED)
            self.assertEqual(smart_home._spotify_process_callback(redirect + "?code=test&state=test-state"), smart_home.SPOTIFY_CALLBACK_REJECTED)
            auth.get_access_token.assert_not_called()
