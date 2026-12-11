import json
import os
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from actions.jarvis_iphone_control import iphone_control
from actions.real_life_services import LocalTranslator


class PrivateLocalServicesTests(unittest.TestCase):
    def test_synthetic_ocr_does_not_follow_redirect_or_contact_proxy(self):
        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(302)
                self.send_header("Location", "/redirected")
                self.end_headers()
            def do_GET(self):
                requests.append((self.path, b""))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            translator = LocalTranslator()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/chat"
                proxy = {"http_proxy": "http://127.0.0.1:1", "no_proxy": "", "NO_PROXY": ""}
                with patch("actions.real_life_services.OLLAMA_TRANSLATE_URL", url), patch.dict(os.environ, proxy):
                    with self.assertRaises(HTTPError) as failure:
                        translator._translate("texto sintético", "en")
                    self.assertEqual(failure.exception.code, 302)
                    failure.exception.close()
            finally:
                translator.close()
                server.shutdown()
                thread.join(2)
        self.assertEqual([path for path, _ in requests], ["/api/chat"])
        self.assertIn("messages", json.loads(requests[0][1]))

    def test_paired_iphone_maps_relative_volume_to_mock_receiver(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "relay.json"
            config.write_text(json.dumps({"port": 12345, "admin_token": "test-placeholder"}), encoding="utf8")
            reply = nullcontext(BytesIO(b'{"message": "ok"}'))
            with patch("actions.jarvis_iphone_control.relay_config_path", return_value=config), \
                 patch("actions.jarvis_iphone_control.open_loopback", return_value=reply) as send:
                self.assertEqual(iphone_control({"action": "volume_up"}), "ok")
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:12345/v1/admin/command")
            self.assertEqual(json.loads(request.data), {"action": "volume", "delta": 10})
