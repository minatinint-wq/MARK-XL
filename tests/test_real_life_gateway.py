import json
import secrets
import unittest
import urllib.error
import urllib.request

import cv2
import numpy as np

from actions.real_life_core import mode_name
from actions.real_life_gateway import RealLifeFrameGateway


class GatewayTests(unittest.TestCase):
    def setUp(self):
        class Engine:
            running = True
            _external = True
            mode = "vision"
            seen = 0
            def snapshot(self):
                return {"mode": self.mode, "message": "local", "private_debug": "must never leave", "hands": [[(1, 2)]]}
            def switch(self, mode, target=None):
                self.mode = mode_name(mode)
            def feed_external(self, frame):
                self.seen += 1; return self.seen
        self.engine = Engine(); self.token = secrets.token_urlsafe(32)
        self.gateway = RealLifeFrameGateway(self.engine, self.token)
        self.gateway.start()
        self.url = "http://127.0.0.1:" + str(self.gateway.address[1])

    def tearDown(self):
        self.gateway.close()

    def request(self, path, data=None, content=None, token=True, origin=None, declared_length=None):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + self.token
        if content:
            headers["Content-Type"] = content
        if origin:
            headers["Origin"] = origin
        if declared_length is not None:
            headers["Content-Length"] = str(declared_length)
        return urllib.request.urlopen(urllib.request.Request(self.url + path, data=data, headers=headers), timeout=3)

    def test_missing_auth_or_cross_origin_cannot_access_or_feed_camera(self):
        for kwargs in [{"token": False}, {"origin": "https://unrelated.example"}]:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.request("/v1/result", **kwargs)
            self.assertEqual(error.exception.code, 401)
            error.exception.close()
        self.assertEqual(self.engine.seen, 0)

    def test_valid_jpeg_and_mode_are_accepted_but_response_does_not_dump_internal_state(self):
        ok, image = cv2.imencode(".jpg", np.full((40, 60, 3), 128, np.uint8)); self.assertTrue(ok)
        with self.request("/v1/frame", image.tobytes(), "image/jpeg") as response:
            self.assertEqual(response.status, 202)
            self.assertEqual(json.load(response)["frame"], 1)
        with self.request("/v1/mode", json.dumps({"mode": "libras"}).encode(), "application/json") as response:
            self.assertEqual(json.load(response)["mode"], "libras")
        with self.request("/v1/result") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            result = json.load(response)["result"]
            self.assertNotIn("private_debug", result); self.assertNotIn("hands", result)

    def test_invalid_large_or_wrong_type_frame_is_rejected_before_feed(self):
        for body, content in [(b"not-an-image", "image/jpeg"), (b"{}", "application/json")]:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.request("/v1/frame", body, content)
            self.assertIn(error.exception.code, [400, 413])
            error.exception.close()
        # Reject the declared length before reading/allocating it. Sending a huge
        # body after the rejection can race Windows TCP RST and obscure HTTP 413.
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request("/v1/frame", b"x", "image/jpeg", declared_length=768001)
        self.assertEqual(error.exception.code, 413)
        error.exception.close()
        self.assertEqual(self.engine.seen, 0)

    def test_gateway_rejects_public_bind_and_unprotected_token(self):
        for host, token in [("0.0.0.0", self.token), ("8.8.8.8", self.token), ("127.0.0.1", "short")]:
            with self.assertRaises(ValueError):
                RealLifeFrameGateway(self.engine, token, host)


if __name__ == "__main__":
    unittest.main()
