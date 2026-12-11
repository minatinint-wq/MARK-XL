"""Local, camera-independent rules for the Vida Real shared camera pipeline.

Nothing in this module writes or logs recognized text, plates or frames.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
import math
import re
import threading
import time
import unicodedata


MODES = {
    "vision": "Visão", "cars": "Scanner", "strings": "Cordas",
    "sketch": "Desenho", "translate": "Traduzir", "libras": "Libras", "camera": "Câmera",
}
ALIASES = {"ar": "vision", "wallar": "vision", "3d": "vision", "hand": "vision",
           "music": "strings", "draw": "sketch", "desenho": "sketch", "traduzir": "translate"}

# COCO's fixed 80-class index order, not guessed species or model names.
COCO_PT = ("pessoa", "bicicleta", "carro", "moto", "avião", "ônibus", "trem", "caminhão", "barco", "semáforo", "hidrante", "placa de pare", "parquímetro", "banco", "pássaro", "gato", "cachorro", "cavalo", "ovelha", "vaca", "elefante", "urso", "zebra", "girafa", "mochila", "guarda-chuva", "bolsa", "gravata", "mala", "frisbee", "esquis", "snowboard", "bola", "pipa", "taco de beisebol", "luva de beisebol", "skate", "prancha de surfe", "raquete de tênis", "garrafa", "taça", "copo", "garfo", "faca", "colher", "tigela", "banana", "maçã", "sanduíche", "laranja", "brócolis", "cenoura", "cachorro-quente", "pizza", "rosquinha", "bolo", "cadeira", "sofá", "vaso de planta", "cama", "mesa de jantar", "vaso sanitário", "televisor", "notebook", "mouse", "controle remoto", "teclado", "celular", "micro-ondas", "forno", "torradeira", "pia", "geladeira", "livro", "relógio", "vaso", "tesoura", "ursinho de pelúcia", "secador de cabelo", "escova de dentes")
VEHICLE_IDS = {1, 2, 3, 4, 5, 6, 7, 8}


def coco_category(class_id: int) -> str:
    return "animal" if 14 <= class_id <= 23 else "vehicle" if class_id in VEHICLE_IDS else "person" if class_id == 0 else "object"


def identification_reply(result: dict, kind: str, requested_at: float, now: float) -> str:
    """Whitelist detector labels only: never speak OCR, plates, identity or stale data."""
    stamp = result.get("objects_timestamp", -math.inf)
    if not isinstance(stamp, (float, int)) or not math.isfinite(stamp) or stamp < requested_at or not 0 <= now - stamp <= 1.0:
        return "Ainda não tenho uma imagem recente para identificar com segurança."
    found = []
    for item in sorted(result.get("objects", []), key=lambda item: item.get("confidence", 0), reverse=True):
        index = item.get("class_id")
        confidence = item.get("confidence", 0)
        if type(index) is not int or not 0 <= index < len(COCO_PT) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or confidence < .6:
            continue
        if kind != "all" and coco_category(index) != kind:
            continue
        label = COCO_PT[index]
        if label not in found:
            found.append(label)
        if len(found) == 3:
            break
    return "Identifiquei: " + ", ".join(found) + "." if found else "Não consegui identificar com segurança. Aproxime o objeto e melhore a iluminação."


class LatestReplyWorker:
    """One lazy worker and one replaceable pending reply, never a speech queue."""
    def __init__(self):
        self.condition = threading.Condition()
        self.thread = None
        self.pending = None
        self.closed = False
        self.failures = 0

    def submit(self, callback, text: str, owner=None) -> bool:
        if not callable(callback):
            return False
        with self.condition:
            if self.closed:
                return False
            self.pending = (callback, text, owner)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="VidaRealVoz")
                self.thread.start()
            self.condition.notify()
            return True

    def cancel(self, owner) -> None:
        with self.condition:
            if self.pending is not None and self.pending[2] is owner:
                self.pending = None

    def close(self) -> None:
        # A third-party callback already running cannot be forcibly interrupted.
        # Never join it from the GUI; clear only future work and return promptly.
        with self.condition:
            self.closed = True; self.pending = None; self.condition.notify_all()

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending is not None)
                if self.closed:
                    return
                callback, text, owner = self.pending
                self.pending = None
            try:
                callback(text)
            except Exception:
                # No recognized/private content is logged by this worker.
                self.failures += 1
            finally:
                del callback, text, owner


# Shared across reopened windows: even a stuck callback cannot create more workers.
IDENTIFY_VOICE = LatestReplyWorker()


def mode_name(value: str) -> str:
    value = str(value).strip().lower()
    value = ALIASES.get(value, value)
    if value not in MODES:
        raise ValueError("Modo Vida Real desconhecido.")
    return value


def voice_request(text: str) -> dict | None:
    """Only deliberate, bounded local navigation. Ordinary speech stays with Jarvis."""
    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = " ".join(s.split())
    s = re.sub(r"^(?:(?:oi|ei) )?jarvis ", "", s)
    if re.search(r"\b(nao|nunca|nem|explique|se eu)\b", s):
        return None
    if s in {"identifica", "identificar", "identifica isso", "identifique isso", "identifica esse animal", "identifica esse objeto", "identifica esse carro", "identifique esse animal", "identifique esse objeto", "identifique esse carro"}:
        return {"action": "identify", "kind": "animal" if s.endswith("animal") else "object" if s.endswith("objeto") else "vehicle" if s.endswith("carro") else "all"}
    if s in {"fechar modo visao", "fechar vida real", "sair do modo ar", "fechar modo ar", "sair do modo visao"}:
        return {"action": "close"}
    if s in {"escaneia esse carro pra mim", "escaneia esse carro", "escaneie esse carro", "escanear esse carro"}:
        return {"action": "scan", "mode": "cars"}
    phrases = {
        "vision": {"abrir modo visao", "abre modo visao", "abrir vida real", "abrir modo vida real", "modo vida real", "modo ar", "abrir modo ar", "cenario 3d", "abrir cenario 3d", "modo visao"},
        "cars": {"modo scanner de carros", "abrir scanner de carros", "scanner de carros"},
        "strings": {"modo cordas no ar", "cordas no ar", "abrir cordas no ar", "modo instrumentos", "abrir instrumentos"},
        "sketch": {"modo desenho", "desenhar no ar", "abrir desenho no ar", "desenho na tela"},
        "translate": {"modo traduzir", "traduzir pela camera", "abrir tradutor pela camera", "modo traducao"},
        "libras": {"modo libras", "abrir libras", "ativar libras", "abrir modo libras", "libras"},
        "camera": {"modo camera", "abrir camera local"},
    }
    for mode, candidates in phrases.items():
        if s in candidates:
            return {"action": "open", "mode": mode}
    if s in {"traduzir para ingles", "traduzir para espanhol", "traduzir para portugues"}:
        return {"action": "open", "mode": "translate", "target": {"ingles": "en", "espanhol": "es", "portugues": "pt"}[s.split()[-1]]}
    return None


def normalize_plate(raw: str) -> str | None:
    s = re.sub(r"[^A-Z0-9]", "", str(raw).upper())
    if len(s) != 7:
        return None
    # Correct only the explicitly known O/0 and I/1 OCR confusions, by position.
    letters = str.maketrans({"0": "O", "1": "I"})
    digits = str.maketrans({"O": "0", "I": "1"})
    prefix = s[:3].translate(letters)
    old = prefix + s[3:].translate(digits)
    mercosul = prefix + s[3].translate(digits) + s[4].translate(letters) + s[5:].translate(digits)
    if re.fullmatch(r"[A-Z]{3}[0-9][A-Z][0-9]{2}", mercosul) and s[4].isalpha():
        return mercosul
    if re.fullmatch(r"[A-Z]{3}[0-9]{4}", old):
        return old[:3] + "-" + old[3:]
    if re.fullmatch(r"[A-Z]{3}[0-9][A-Z][0-9]{2}", mercosul):
        return mercosul
    return None


class PlateVote:
    def __init__(self, required: int = 3, horizon: float = 4.0):
        self.required, self.horizon = required, horizon
        self.samples: deque[tuple[float, str]] = deque(maxlen=12)
        self.last_frame: int | None = None
        self.last_timestamp = -math.inf

    def observe(self, raw: str, frame_id: int, timestamp: float) -> str | None:
        if not math.isfinite(timestamp) or timestamp < self.last_timestamp:
            return None
        if frame_id == self.last_frame:
            return self.confirmed(timestamp)
        self.last_timestamp = timestamp
        self.last_frame = frame_id
        plate = normalize_plate(raw)
        if plate:
            self.samples.append((timestamp, plate))
        return self.confirmed(timestamp)

    def confirmed(self, now: float) -> str | None:
        if not math.isfinite(now):
            return None
        while self.samples and now - self.samples[0][0] > self.horizon:
            self.samples.popleft()
        counts = Counter(p for _, p in self.samples)
        if not counts:
            return None
        ranked = counts.most_common(2)
        winner, total = ranked[0]
        return winner if total >= self.required and (len(ranked) == 1 or total >= ranked[1][1] + 2) else None


@dataclass(frozen=True)
class Frame:
    number: int
    timestamp: float
    image: object


class LatestFrame:
    """A bounded mailbox: a slow detector can never queue stale camera frames."""
    def __init__(self):
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._number = 0

    def put(self, image, timestamp: float | None = None) -> int:
        if image is None or not getattr(image, "size", 0):
            raise ValueError("Quadro de câmera vazio.")
        if image.ndim != 3 or image.shape[2] != 3 or image.shape[0] > 2160 or image.shape[1] > 3840:
            raise ValueError("O quadro precisa ser BGR, com até 3840 × 2160 pixels.")
        if str(image.dtype) != "uint8" or (timestamp is not None and not math.isfinite(timestamp)):
            raise ValueError("O quadro precisa usar uint8 e um instante finito.")
        with self._lock:
            self._number += 1
            self._frame = Frame(self._number, time.perf_counter() if timestamp is None else timestamp, image.copy())
            return self._number

    def get(self, after: int = -1) -> Frame | None:
        with self._lock:
            return self._frame if self._frame and self._frame.number > after else None

    def clear(self) -> None:
        with self._lock:
            self._frame = None


def dominant_color(bgr) -> tuple[str | None, float]:
    import cv2
    import numpy as np
    if bgr is None or bgr.size < 192 or bgr.ndim != 3:
        return None, 0.0
    h, w = bgr.shape[:2]
    # Sample body panels, avoid most glass (top), tires (bottom), borders/plate.
    crop = bgr[int(h * .35):max(int(h * .78), int(h * .35) + 1), int(w * .12):max(int(w * .88), int(w * .12) + 1)]
    if crop.size < 192:
        return None, 0.0
    pixels = cv2.cvtColor(cv2.resize(crop, (80, 32)), cv2.COLOR_BGR2HSV).reshape(-1, 3)
    votes: Counter[str] = Counter()
    for hue, saturation, value in pixels[::3]:
        hue, saturation, value = int(hue), int(saturation), int(value)
        if value < 35:
            name = "preto"
        elif saturation < 32:
            name = "branco" if value > 228 else "prata" if value > 170 else "cinza"
        elif 8 <= hue < 30 and saturation < 105 and value > 150:
            name = "bege"
        elif 5 <= hue < 32 and value < 145:
            name = "marrom"
        elif hue < 8 or hue >= 172:
            name = "vermelho"
        elif hue < 20:
            name = "laranja"
        elif hue < 35:
            name = "amarelo"
        elif hue < 88:
            name = "verde"
        elif hue < 135:
            name = "azul"
        else:
            name = "roxo"
        votes[name] += 1
    name, count = votes.most_common(1)[0]
    confidence = count / sum(votes.values())
    return (name if confidence >= .6 else None), confidence


class GestureNotes:
    def __init__(self, config: dict):
        self.notes = tuple(int(n) for n in config.get("notes", [50, 53, 55, 57, 58, 60, 62, 67]))
        if not self.notes or len(self.notes) > 16 or any(not 0 <= n <= 127 for n in self.notes):
            raise ValueError("O mapa de notas precisa conter 1 a 16 notas MIDI de 0 a 127.")
        self.pinch_on = float(config.get("pinch_on", .28))
        self.pinch_off = float(config.get("pinch_off", .46))
        if not 0 < self.pinch_on < self.pinch_off < 2:
            raise ValueError("Os limites de pinça são inválidos.")
        self.active: dict[int, tuple[int, float]] = {}

    def update(self, hands: list, now: float) -> list[tuple[str, int, int]]:
        events, seen = [], set()
        for index, points in enumerate(hands[:2]):
            if len(points) != 21:
                continue
            seen.add(index)
            span = math.dist(points[5][:2], points[17][:2])
            if span < .015:
                continue
            ratio = math.dist(points[4][:2], points[8][:2]) / span
            previous = self.active.get(index)
            if previous:
                if ratio >= self.pinch_off:
                    events.append(("off", index, previous[0])); self.active.pop(index)
                else:
                    self.active[index] = (previous[0], now)
            elif ratio <= self.pinch_on:
                cell = min(len(self.notes) - 1, max(0, int((1 - points[8][1]) * len(self.notes))))
                note = self.notes[cell]
                self.active[index] = (note, now); events.append(("on", index, note))
        for index, (note, last) in list(self.active.items()):
            if index not in seen and now - last >= .12:
                self.active.pop(index); events.append(("off", index, note))
        return events

    def reset(self) -> list[tuple[str, int, int]]:
        events = [("off", i, note) for i, (note, _) in self.active.items()]
        self.active.clear()
        return events


class AirDrawing:
    def __init__(self):
        self.strokes: list[list[tuple[float, float]]] = []
        self._current: list[tuple[float, float]] | None = None
        self._last_time = -math.inf

    def update(self, point: tuple[float, float] | None, now: float) -> None:
        if point is None or not all(math.isfinite(v) and 0 <= v <= 1 for v in point):
            self._current = None
            return
        if self._current is None or now - self._last_time > .18:
            self._current = [point]; self.strokes.append(self._current)
            if len(self.strokes) > 100:
                self.strokes.pop(0)
        elif math.dist(point, self._current[-1]) > .002:
            if math.dist(point, self._current[-1]) > .22:
                self._current = [point]; self.strokes.append(self._current)
            elif len(self._current) < 5000:
                self._current.append(point)
        self._last_time = now

    def undo(self) -> None:
        if self.strokes:
            self.strokes.pop()
        self._current = None

    def clear(self) -> None:
        self.strokes.clear(); self._current = None
