"""Local 15-letter Libras fingerspelling MLP, shared with the native iPhone app.

This is NOT a sign-language translator. See the embedded MIT source and validation
limitations in assets/vida_real/RealLifeLibrasModel.json.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import time

import numpy as np

MODEL_PATH = Path(__file__).resolve().parents[1] / "assets" / "vida_real" / "RealLifeLibrasModel.json"


def hand_features(points) -> np.ndarray | None:
    if len(points) != 21:
        return None
    try:
        xy = np.asarray([point[:2] for point in points], dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if xy.shape != (21, 2) or not np.isfinite(xy).all():
        return None
    delta = xy[9] - xy[0]
    length, span = float(np.linalg.norm(delta)), float(np.linalg.norm(xy[5] - xy[17]))
    if length <= 1e-5 or span <= 1e-5:
        return None
    up = delta / length
    side = np.array([up[1], -up[0]])
    mirror = 1 if np.dot(xy[5] - xy[17], side) >= 0 else -1
    scale = (length + span) / 2
    a, b = xy[5] - xy[0], xy[17] - xy[0]
    if abs(a[0] * b[1] - a[1] * b[0]) / scale ** 2 <= .03:
        return None
    q = xy - xy[0]
    result = np.column_stack((q @ side * mirror / scale, q @ up / scale)).reshape(-1)
    return result if np.isfinite(result).all() and np.max(np.abs(result)) < 4 else None


class LibrasRecognizer:
    def __init__(self, path: Path = MODEL_PATH):
        raw = path.read_bytes()
        if len(raw) > 2_000_000:
            raise ValueError("Modelo local de datilologia inválido.")
        self.model = json.loads(raw)
        if self.model.get("schemaVersion") != 1 or self.model.get("language") != "bzs" or self.model.get("scope") != "static-fingerspelling-15":
            raise ValueError("Formato de classificador de Libras não suportado.")
        self.supported = self.model["labels"]
        if self.supported != list("ABCDEILMNORSUVW"):
            raise ValueError("Alfabeto local inválido.")
        self.mean = np.asarray(self.model["mean"], dtype=np.float64)
        self.scale = np.asarray(self.model["scale"], dtype=np.float64)
        if self.mean.shape != (42,) or self.scale.shape != (42,) or not np.isfinite(self.mean).all() or not np.isfinite(self.scale).all() or (self.scale <= 0).any():
            raise ValueError("Normalização do modelo inválida.")
        self.layers = []
        previous = 42
        for index, layer in enumerate(self.model["layers"]):
            width = int(layer["outputCount"])
            if layer["inputCount"] != previous or not 1 <= width <= 128:
                raise ValueError("Dimensões do modelo inválidas.")
            weights = np.asarray(layer["weights"], dtype=np.float64).reshape(width, previous)
            bias = np.asarray(layer["bias"], dtype=np.float64)
            if bias.shape != (width,) or not np.isfinite(weights).all() or not np.isfinite(bias).all():
                raise ValueError("Pesos locais inválidos.")
            if layer["activation"] != ("softmax" if index == 2 else "relu"):
                raise ValueError("Ativação do modelo inválida.")
            self.layers.append((weights, bias, layer["activation"])); previous = width
        if len(self.layers) != 3 or previous != len(self.supported):
            raise ValueError("Saída do modelo inválida.")
        self.centroids = np.asarray([row["center"] for row in self.model["centroids"]], dtype=np.float64)
        self.radii = np.asarray([row["radius"] for row in self.model["centroids"]], dtype=np.float64)
        if self.centroids.shape != (15, 42) or self.radii.shape != (15,) or not np.isfinite(self.centroids).all() or not np.isfinite(self.radii).all() or (self.radii <= 0).any():
            raise ValueError("Limites de confiança inválidos.")
        self.thresholds = self.model["thresholds"]
        self.reset()

    def reset(self):
        self.previous = None; self.candidate = None; self.candidate_since = 0
        self.samples = 0; self.last_timestamp = None; self.emitted = None

    def predict(self, features) -> dict | None:
        value = np.asarray(features, dtype=np.float64)
        if value.shape != (42,) or not np.isfinite(value).all():
            return None
        values = np.clip((value - self.mean) / self.scale, -12, 12)
        for weights, bias, activation in self.layers:
            values = weights @ values + bias
            if activation == "relu":
                values = np.maximum(0, values)
            else:
                values = np.exp(values - values.max()); values /= values.sum()
        ranked = np.argsort(values)[::-1]
        index = int(ranked[0]); p = float(values[index]); margin = p - float(values[ranked[1]])
        distance = float(np.sqrt(np.mean((value - self.centroids[index]) ** 2)))
        return {"label": self.supported[index], "confidence": p, "eligible": p >= self.thresholds["probability"] and margin >= self.thresholds["margin"] and distance <= self.radii[index], "distance": distance}

    def update(self, hands: list, width: int, height: int, timestamp: float) -> dict:
        begin = time.perf_counter()
        result = {"sign": None, "sign_confidence": 0.0, "supported": self.supported, "sign_new": False}
        def answer(message: str):
            result.update(message=message, classification_ms=round((time.perf_counter() - begin) * 1000, 3))
            return result
        if not math.isfinite(timestamp):
            self.reset(); return answer("Não consegui acompanhar a mão.")
        if self.last_timestamp is not None and (timestamp <= self.last_timestamp or timestamp - self.last_timestamp > self.thresholds["maximumGapSeconds"]):
            self.reset()
        self.last_timestamp = timestamp
        if len(hands) != 1:
            self.previous = None; self.candidate = None; self.samples = 0; self.emitted = None
            return answer("Mostre uma mão inteira; este modo reconhece apenas 15 letras estáticas de datilologia.")
        feature = hand_features([(p[0] * width, p[1] * height) for p in hands[0]])
        if feature is None:
            self.candidate = None; self.samples = 0; self.emitted = None
            return answer("Não consegui ler os 21 pontos da mão.")
        prediction = self.predict(feature)
        motion = float(np.sqrt(np.mean((feature - self.previous) ** 2))) if self.previous is not None else 0
        self.previous = feature
        result["sign_confidence"] = prediction["confidence"]
        if not prediction["eligible"] or motion > self.thresholds["maximumMotion"]:
            self.candidate = None; self.samples = 0; self.emitted = None
            return answer("Estabilize a letra por um instante." if motion > self.thresholds["maximumMotion"] else "Não entendi esse sinal; confira as 15 letras suportadas.")
        if self.candidate != prediction["label"]:
            self.candidate = prediction["label"]; self.candidate_since = timestamp; self.samples = 0; self.emitted = None
        self.samples += 1
        if self.samples < self.thresholds["minimumSamples"] or timestamp - self.candidate_since < self.thresholds["holdSeconds"]:
            return answer("Confirmando a letra…")
        result.update(sign=prediction["label"], sign_new=self.emitted != prediction["label"])
        self.emitted = prediction["label"]
        return answer("Letra " + prediction["label"] + " · datilologia local; não é tradução de Libras completa.")
