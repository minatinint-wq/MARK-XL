"""A single camera owner and bounded local processing lane for desktop Vida Real."""
from __future__ import annotations

from collections import deque
import json
import math
import re
from pathlib import Path
import threading
import time

from actions.real_life_core import AirDrawing, GestureNotes, LatestFrame, MODES, PlateVote, dominant_color, mode_name
from actions.real_life_services import MediaPipeHands, WindowsTextOCR, LocalStringSynth, LocalTranslator, YoloV8Detector, DarknetTinyDetector, ROOT


DEFAULT_CONFIG = {
    "version": 1, "camera_index": None, "mirror": False, "width": 960, "height": 540,
    "inference_hz": 15, "notes": [50, 53, 55, 57, 58, 60, 62, 67],
    "pinch_on": .28, "pinch_off": .46, "drawing_color": "#54e6ff", "drawing_width": 4,
    "local_translation_model": "qwen3.5:4b", "vehicle_detector": "darknet-tiny",
}


def read_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config" / "real_life.json"
    result = dict(DEFAULT_CONFIG)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("Configuração Vida Real inválida; use real_life.example.json.")
        result.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
    if not 5 <= float(result["inference_hz"]) <= 30 or not 160 <= int(result["width"]) <= 1920 or not 120 <= int(result["height"]) <= 1080:
        raise ValueError("Resolução ou frequência Vida Real fora do limite.")
    if type(result["mirror"]) is not bool or (result["camera_index"] is not None and (type(result["camera_index"]) is not int or not 0 <= result["camera_index"] <= 16)):
        raise ValueError("Câmera ou espelhamento Vida Real inválido.")
    if not isinstance(result["drawing_color"], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", result["drawing_color"]):
        raise ValueError("A cor do desenho deve ter o formato #RRGGBB.")
    if type(result["drawing_width"]) is not int or not 1 <= result["drawing_width"] <= 20:
        raise ValueError("A largura do desenho deve ficar entre 1 e 20 pixels.")
    if not isinstance(result["local_translation_model"], str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", result["local_translation_model"]):
        raise ValueError("Nome do modelo local inválido.")
    GestureNotes(result)
    return result


def intersection(a, b) -> float:
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    shared = max(0, right - left) * max(0, bottom - top)
    return shared / max(1e-9, a[2] * a[3] + b[2] * b[3] - shared)


class VehicleTracks:
    def __init__(self):
        self.items = {}; self.next_id = 1

    def update(self, observations: list[dict], now: float) -> list[dict]:
        self.items = {key: value for key, value in self.items.items() if now - value["seen"] < 1.5}
        free = set(self.items); visible = []
        for detection in observations:
            key = max(free, key=lambda key: intersection(self.items[key]["box"], detection["box"]), default=None)
            if key is None or intersection(self.items[key]["box"], detection["box"]) < .3:
                key = self.next_id; self.next_id += 1
                self.items[key] = {"id": key, "vote": PlateVote(), "color": None, "color_confidence": 0.0, "plate": None, "last_ocr": -math.inf, "model": None}
            else:
                free.remove(key)
            item = self.items[key]; item.update(box=detection["box"], label=detection["label"], confidence=detection["confidence"], seen=now)
            visible.append(item)
        return visible

    def clear(self) -> None:
        self.items.clear()


class RealLifeEngine:
    def __init__(self, config: dict | None = None, capture_factory=None):
        self.config = config or read_config()
        self.frames = LatestFrame()
        self.mode = "vision"; self.target = "pt"; self.paused = False
        self.status = "Preparando a câmera local…"
        self.error = ""
        self.closed = threading.Event()
        self.lock = threading.RLock(); self.draw_lock = threading.Lock()
        self.capture_thread = None; self.worker_thread = None; self.capture_factory = capture_factory
        self._capture = None; self._generation = 0; self._result = {}; self._hands = None
        self._hands_failed = False; self._ocr = None; self._ocr_failed = False
        self._audio = None; self._audio_failed = False; self._detector = None; self._detector_failed = False
        self._libras = None; self._libras_failed = False
        self.drawing = AirDrawing(); self.gestures = GestureNotes(self.config); self.tracks = VehicleTracks()
        self._translator = None; self._last_ocr = -math.inf; self._text_repeat = {}; self._faces = []; self._last_faces = -math.inf
        self.inference_times = deque(maxlen=120)
        self._external = False
        self._objects = []; self._objects_at = -math.inf

    @property
    def running(self) -> bool:
        return bool(self.worker_thread and self.worker_thread.is_alive() and not self.closed.is_set())

    def start(self, external: bool = False) -> None:
        if self.running:
            return
        if self.worker_thread and self.worker_thread.is_alive():
            raise RuntimeError("O processamento anterior ainda está encerrando.")
        if self.capture_thread and self.capture_thread.is_alive():
            raise RuntimeError("A câmera anterior ainda está encerrando.")
        self.closed.clear(); self._external = external; self.error = ""
        self.worker_thread = threading.Thread(target=self._process, daemon=True, name="VidaRealProcessamento")
        self.worker_thread.start()
        if not external:
            self.capture_thread = threading.Thread(target=self._capture_loop, daemon=True, name="VidaRealCamera")
            self.capture_thread.start()

    def feed_external(self, bgr, timestamp: float | None = None) -> int:
        if not self.running or not self._external:
            raise RuntimeError("Abra Vida Real com fonte externa antes de entregar quadros.")
        if self.config["mirror"]:
            import cv2
            bgr = cv2.flip(bgr, 1)
        return self.frames.put(bgr, timestamp)

    def switch(self, mode: str, target: str | None = None) -> None:
        mode = mode_name(mode)
        if target is not None and target not in {"pt", "en", "es"}:
            raise ValueError("Idioma de destino não suportado.")
        with self.lock:
            self.mode = mode; self.target = target or self.target; self._generation += 1; self._result = {}
            self.status = "Modo " + MODES[mode] + " · mesma câmera."
        if self._audio:
            self._audio.silence()
        with self.draw_lock:
            self.drawing.update(None, time.perf_counter())

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self._result)

    def _capture_loop(self) -> None:
        capture = None
        try:
            if self.capture_factory:
                capture = self.capture_factory()
            else:
                from actions.hand_braille import open_camera_capture
                capture = open_camera_capture(self.config["camera_index"], self.config["width"], self.config["height"])
            self._capture = capture
            failures = 0
            while not self.closed.is_set():
                ok, frame = capture.read()
                if not ok or frame is None or not frame.size:
                    failures += 1
                    if failures >= 12:
                        raise RuntimeError("A câmera parou de entregar imagens. Confira a conexão e clique em Tentar câmera.")
                    self.closed.wait(.05); continue
                failures = 0
                if self.config["mirror"]:
                    import cv2
                    frame = cv2.flip(frame, 1)
                self.frames.put(frame)
                self.closed.wait(.001)
        except (RuntimeError, OSError, ValueError) as exc:
            self.error = str(exc)
        finally:
            if capture is not None:
                capture.release()
            self._capture = None

    def _process(self) -> None:
        import cv2
        faces = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
        seen = -1; previous = None
        try:
            while not self.closed.is_set():
                packet = self.frames.get(seen)
                if packet is None or self.paused:
                    if self.paused:
                        self.gestures.reset(); previous = None
                        if self._audio:
                            self._audio.silence()
                    elif self._audio:
                        for event in self.gestures.update([], time.perf_counter()):
                            self._audio.event(*event)
                    self.closed.wait(.015); continue
                seen = packet.number
                with self.lock:
                    mode, generation, target = self.mode, self._generation, self.target
                if previous != mode:
                    self.gestures.reset()
                    if self._audio:
                        self._audio.silence()
                    previous = mode
                started = time.perf_counter()
                try:
                    result = self._infer(packet, mode, target, faces)
                    delay = (time.perf_counter() - packet.timestamp) * 1000
                    self.inference_times.append((time.perf_counter() - started) * 1000)
                    result.update(mode=mode, frame=packet.number, timestamp=packet.timestamp, delay_ms=round(delay, 1))
                    with self.lock:
                        if generation == self._generation:
                            self._result = result; self.status = result["message"]
                except Exception as exc:
                    # Surface an error, retain live preview, retry only on the next frame.
                    with self.lock:
                        if generation == self._generation:
                            self._result = {"mode": mode, "timestamp": packet.timestamp, "message": "Falha no processamento local (" + type(exc).__name__ + "). Troque de modo ou tente a câmera novamente."}
                self.closed.wait(max(0, 1 / self.config["inference_hz"] - (time.perf_counter() - started)))
        finally:
            if self._hands:
                self._hands.close()
            if self._audio:
                self._audio.close()
            if self._translator:
                self._translator.close()
            self.tracks.clear()

    def _infer(self, packet, mode: str, target: str, faces) -> dict:
        import cv2
        frame, now = packet.image, time.perf_counter()
        result = {"hands": [], "faces": [], "cars": [], "texts": [], "notes": [], "message": "Câmera local ativa · escolha um modo por voz ou pelos botões."}
        if frame.mean() < 12:
            self.gestures.reset()
            if self._audio:
                self._audio.silence()
            with self.draw_lock:
                self.drawing.update(None, now)
            result["message"] = "Imagem muito escura. Ilumine o ambiente e mantenha a câmera livre."; return result
        if now - self._last_faces > .4:
            small = cv2.resize(frame, (320, round(320 * frame.shape[0] / frame.shape[1])))
            found = faces.detectMultiScale(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 1.15, 5, minSize=(26, 26)) if not faces.empty() else []
            self._faces = [(x / small.shape[1], y / small.shape[0], w / small.shape[1], h / small.shape[0]) for x, y, w, h in found]
            self._last_faces = now
        result["faces"] = self._faces
        if mode in {"vision", "strings", "sketch", "libras"}:
            if self._hands is None and not self._hands_failed:
                try:
                    self._hands = MediaPipeHands()
                except (ImportError, OSError, RuntimeError, ValueError):
                    self._hands_failed = True
            if self._hands:
                result["hands"] = self._hands.detect(frame, packet.timestamp)
                if mode != "vision" and time.perf_counter() - packet.timestamp > .35:
                    result["hands"] = []; result["message"] = "Mãos inicializadas; aguardando quadro recente."; return result
            else:
                result["message"] = "Detector das mãos indisponível. Instale as dependências Vida Real e confira hand_landmarker.task."
                if mode != "vision":
                    return result
            result["message"] = "Mãos locais ativas." if result["hands"] else "Mostre a mão inteira à câmera; a visão continua ativa."
        if mode == "strings":
            if self._audio is None and not self._audio_failed:
                try:
                    self._audio = LocalStringSynth()
                except Exception:
                    self._audio_failed = True
            if self.closed.is_set() or self.mode != mode or time.perf_counter() - packet.timestamp > .35:
                self.gestures.reset()
                if self._audio:
                    self._audio.silence()
                result["message"] = "Aguardando o modo atual e um quadro recente."; return result
            for event in self.gestures.update(result["hands"], now):
                if self._audio:
                    self._audio.event(*event)
                if event[0] == "on":
                    result["notes"].append({"hand": event[1], "midi": event[2], "at": now})
            result["active_notes"] = {key: note for key, (note, _) in self.gestures.active.items()}
            result["message"] = "Junte polegar e indicador para tocar; abra para soltar. Altura escolhe a nota." if self._audio else "Sem saída de áudio. Confira o dispositivo de som; a câmera continua ativa."
        elif mode == "sketch":
            pointer = None
            if result["hands"]:
                p = result["hands"][0]
                extended = lambda m, tip: math.dist(p[tip][:2], p[0][:2]) > math.dist(p[m][:2], p[0][:2]) * 1.35
                if extended(5, 8) and not any(extended(m, tip) for m, tip in [(9, 12), (13, 16), (17, 20)]):
                    pointer = tuple(p[8][:2])
            with self.draw_lock:
                self.drawing.update(pointer, now)
            result["message"] = "Indicador estendido desenha. Abra a mão para pausar; fora do quadro o traço para."
        elif mode == "libras":
            result.update(self._read_libras(result["hands"], frame.shape[1], frame.shape[0], now))
        elif mode == "translate":
            result.update(self._read_translation(frame, target, now))
        elif mode == "cars":
            result.update(self._read_cars(packet, now))
        elif mode == "vision":
            result.update(self._read_objects(packet, now))
        return result

    def _get_detector(self):
        if self._detector is None and not self._detector_failed:
            try:
                self._detector = DarknetTinyDetector() if self.config["vehicle_detector"] == "darknet-tiny" else YoloV8Detector(self.config["vehicle_detector"])
            except (OSError, RuntimeError):
                self._detector_failed = True
        return self._detector

    def _read_objects(self, packet, now: float) -> dict:
        detector = self._get_detector()
        if detector is None:
            return {"objects": [], "message": "Detector local de objetos e animais indisponível; prepare os assets Vida Real."}
        if now - self._objects_at >= .3:
            self._objects = detector.detect(packet.image, vehicles_only=False)
            self._objects_at = packet.timestamp
        return {"objects": self._objects, "objects_timestamp": self._objects_at, "message": "Visão local: objetos e animais. Diga ‘Jarvis, identifica’ para ouvir; não há narração automática."}

    def _get_ocr(self):
        if self._ocr is None and not self._ocr_failed:
            try:
                self._ocr = WindowsTextOCR()
            except (ImportError, OSError, RuntimeError):
                self._ocr_failed = True
        return self._ocr

    def _read_translation(self, frame, target: str, now: float) -> dict:
        ocr = self._get_ocr()
        if ocr is None:
            return {"message": "OCR local indisponível. Instale os componentes OCR do Vida Real e um idioma no Windows."}
        if now - self._last_ocr > .7:
            self._last_ocr = now
            lines = self._read_text(frame)
            old = self._text_repeat
            self._text_repeat = {line["text"]: (min(3, old.get(line["text"], (0, line))[0] + 1), line) for line in lines}
        if self._translator is None:
            self._translator = LocalTranslator(self.config["local_translation_model"])
        labels = []
        for text, (count, line) in list(self._text_repeat.items())[:12]:
            if count >= 2:
                translated = self._translator.request(text, target)
                labels.append({**line, "translation": translated, "stable_reads": count})
        message = self._translator.error or ("Tradução local em andamento…" if labels else "Aponte para texto estável e legível; nenhuma tradução é inventada sem leitura.")
        return {"texts": labels, "message": message}

    def _read_cars(self, packet, now: float) -> dict:
        if self._get_detector() is None:
            return {"message": "Detector de veículos não instalado. Prepare os assets Vida Real; nenhum carro ou placa será inventado."}
        h, w = packet.image.shape[:2]
        cars = self.tracks.update(self._detector.detect(packet.image), now)
        ocr = self._get_ocr()
        for item in cars:
            x, y, bw, bh = item["box"]
            crop = packet.image[int(y * h):int((y + bh) * h), int(x * w):int((x + bw) * w)]
            if not item["color"]:
                item["color"], item["color_confidence"] = dominant_color(crop)
            if ocr is not None and not item["plate"] and now - item["last_ocr"] > .45:
                item["last_ocr"] = now
                from actions.real_life_core import normalize_plate
                reads = {normalize_plate(line["text"]) for line in self._read_text(crop)} - {None}
                if len(reads) == 1:
                    item["plate"] = item["vote"].observe(reads.pop(), packet.number, now)
        # Never export the mutable vote object or serialize the session.
        return {"cars": [{k: v for k, v in item.items() if k != "vote"} for item in cars], "message": "Veículos locais · modelo não identificado sem classificador instalado. Placas ficam só nesta sessão."}

    def _read_text(self, frame):
        import cv2
        mirrored = bool(self.config["mirror"])
        lines = self._ocr.read(cv2.flip(frame, 1) if mirrored else frame)
        if mirrored:
            for line in lines:
                x, y, w, h = line["box"]
                line["box"] = (1 - x - w, y, w, h)
        return lines

    def _read_libras(self, hands, width: int, height: int, now: float) -> dict:
        if self._libras is None and not self._libras_failed:
            try:
                from actions.real_life_libras import LibrasRecognizer
                self._libras = LibrasRecognizer()
            except (ImportError, OSError, ValueError):
                self._libras_failed = True
        if self._libras is None:
            return {"message": "Classificador local de Libras não instalado; não vou atribuir palavras a gestos genéricos."}
        return self._libras.update(hands, width, height, now)

    def close(self) -> None:
        self.closed.set()
        if self._audio:
            self._audio.silence()
        for thread in (self.capture_thread, self.worker_thread):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=2)
        with self.lock:
            self._result = {}; self._text_repeat.clear(); self._faces = []; self._objects = []; self._objects_at = -math.inf
        self.frames.clear(); self.tracks.clear()
        with self.draw_lock:
            self.drawing.clear()
