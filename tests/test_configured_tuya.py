from unittest import TestCase
from unittest.mock import Mock, patch
from actions import jarvis_light_commands as light
from actions import jarvis_tuya_cloud as cloud
from actions.jarvis_tuya_lan import LANError
from types import SimpleNamespace


class ConfiguredLightingTests(TestCase):
    def setUp(self):
        for provider in ("cloud", "lan"):
            value = patch.object(light, provider, autospec=True)
            setattr(self, provider, value.start())
            self.addCleanup(value.stop)
        self.cloud.config_path.return_value = Mock(is_file=lambda: True)
        self.lan._load_config.return_value = {"selected_device": {"name": "Luminária de teste", "id": "demo-lamp"}}
        self.lan.availability.return_value = {"configured": True}

    def test_unknown_target_or_missing_profile_does_not_write(self):
        self.assertIn("não corresponde", light.configured_light("on", "outro aparelho"))
        self.cloud.config_path.return_value = Mock(is_file=lambda: False)
        self.assertIn("Configure", light.configured_light("on", "luz"))
        self.lan.apply.assert_not_called()
        self.cloud.apply.assert_not_called()

    def test_cloud_only_retries_a_write_confirmed_unsent_to_the_same_lamp(self):
        self.lan.apply.return_value = {"ok": False, "text": "sem confirmação"}
        self.assertEqual(light.configured_light("on", "luz"), "sem confirmação")
        self.cloud.apply.assert_not_called()
        self.lan.apply.return_value = {"not_sent_to": "demo-lamp"}
        self.cloud.apply.return_value = {"text": "ok"}
        self.assertEqual(light.configured_light("off", "Luminaria de teste"), "ok")
        self.cloud.apply.assert_called_once_with({"action": "off", "device": "demo-lamp"}, expected_device_id="demo-lamp")

    def test_sdk_never_forwards_its_account_header_on_redirect(self):
        response = Mock(status_code=307)
        send = Mock(return_value=response)
        session = SimpleNamespace(request=send)
        client = SimpleNamespace(customer_api=SimpleNamespace(session=session))
        sdk = SimpleNamespace(Manager=Mock(return_value=client))
        auth = {"endpoint": "https://apigw.tuyaus.com", "client_id": "test-client",
                "user_code": "test-user", "terminal_id": "test-device", "token_info": {}}
        with patch.dict("sys.modules", {"tuya_sharing": sdk}):
            cloud.manager({"auth": auth})
            with self.assertRaises(LANError):
                session.request("GET", auth["endpoint"], headers={"access_token": "fixture"}, allow_redirects=True)
        self.assertEqual(send.call_count, 1)
        self.assertFalse(send.call_args.kwargs["allow_redirects"])
        response.close.assert_called_once()
