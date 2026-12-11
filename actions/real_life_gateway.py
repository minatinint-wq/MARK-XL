"""Opt-in, bounded local frame input. No public relay, disk capture or telemetry."""
from __future__ import annotations

import hmac
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import threading


class RealLifeFrameGateway:
    def __init__(self, engine, token: str, host: str = "127.0.0.1", port: int = 0):
        address = ipaddress.ip_address(host)
        if not address.is_loopback and not any(address in block for block in (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"))):
            raise ValueError("O receptor aceita somente loopback ou IP privado explícito; nunca 0.0.0.0/internet.")
        if not isinstance(token, str) or len(token) < 32:
            raise ValueError("O receptor exige um token local aleatório com ao menos 32 caracteres.")
        if not engine.running or not engine._external:
            raise ValueError("Inicie o motor com fonte externa antes de abrir o receptor.")
        self.engine, self._token = engine, token
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup(); self.connection.settimeout(3)

            def log_message(self, format, *args):
                # Deliberately no access logs: paths, frames and plates are session-only.
                return None

            def _reply(self, status: int, data: dict):
                raw = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def _authorized(self):
                auth = self.headers.get("Authorization", "")
                return not self.headers.get("Origin") and hmac.compare_digest(auth.encode(), ("Bearer " + owner._token).encode())

            def do_GET(self):
                if not self._authorized():
                    self._reply(401, {"ok": False, "error": "Autenticação local necessária."}); return
                if self.path != "/v1/result":
                    self._reply(404, {"ok": False, "error": "Rota não disponível."}); return
                result = owner.engine.snapshot()
                safe = {key: result[key] for key in ["mode", "cars", "sign", "sign_confidence", "supported", "message", "delay_ms", "frame"] if key in result}
                self._reply(200, {"ok": True, "result": safe})

            def do_POST(self):
                if not self._authorized():
                    self._reply(401, {"ok": False, "error": "Autenticação local necessária."}); return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 768_000:
                        self._reply(413, {"ok": False, "error": "Quadro ou comando fora do limite."}); return
                    self.connection.settimeout(3)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("Entrada incompleta.")
                    if self.path == "/v1/frame":
                        if self.headers.get("Content-Type", "").split(";")[0] != "image/jpeg" or raw[:2] != b"\xff\xd8":
                            raise ValueError("Envie um recorte JPEG válido.")
                        import cv2
                        import numpy as np
                        from PIL import Image
                        try:
                            with Image.open(io.BytesIO(raw)) as image:
                                if image.format != "JPEG" or max(image.size) > 1920 or min(image.size) < 16:
                                    raise ValueError("JPEG fora do limite.")
                        except Image.DecompressionBombError:
                            raise ValueError("JPEG fora do limite.")
                        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                        if frame is None or max(frame.shape[:2]) > 1920:
                            raise ValueError("JPEG inválido ou maior que 1920 pixels.")
                        number = owner.engine.feed_external(frame)
                        self._reply(202, {"ok": True, "frame": number})
                    elif self.path == "/v1/mode":
                        if length > 2048 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                            raise ValueError("Comando local inválido.")
                        command = json.loads(raw)
                        if not isinstance(command, dict):
                            raise ValueError("Comando local inválido.")
                        owner.engine.switch(command.get("mode", "vision"), command.get("target"))
                        self._reply(200, {"ok": True, "mode": owner.engine.mode})
                    else:
                        self._reply(404, {"ok": False, "error": "Rota não disponível."})
                except (OSError, ValueError, TypeError):
                    self._reply(400, {"ok": False, "error": "Não consegui aceitar o quadro ou comando local."})

        class BoundedServer(ThreadingHTTPServer):
            slots = threading.BoundedSemaphore(4)
            request_queue_size = 4
            def process_request(self, request, client_address):
                if not self.slots.acquire(blocking=False):
                    self.shutdown_request(request); return
                try:
                    super().process_request(request, client_address)
                except Exception:
                    self.slots.release(); raise
            def process_request_thread(self, request, client_address):
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    self.slots.release()
        self.server = BoundedServer((host, int(port)), Handler)
        self.server.daemon_threads = True
        self.address = self.server.server_address
        self.thread = threading.Thread(target=self.server.serve_forever, name="VidaRealReceptor", daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        if self.thread.is_alive():
            self.server.shutdown(); self.thread.join(timeout=3)
        self.server.server_close(); self._token = ""
