"""Single lightweight Qt camera surface. Mode changes retain the same engine."""
from __future__ import annotations

from collections import deque
import math
from pathlib import Path
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout, QWidget

from actions.real_life_core import MODES, identification_reply, IDENTIFY_VOICE
from actions.real_life_engine import RealLifeEngine

EDGES = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (0, 17), (17, 18), (18, 19), (19, 20)]


class CameraCanvas(QWidget):
    def __init__(self, engine, parent=None):
        super().__init__(parent); self.engine = engine; self.last_frame = None; self.display_times = deque(maxlen=90)
        self.setMinimumSize(480, 320)
        self._last_number = -1; self._particles = deque(maxlen=20); self._note_stamps = set()

    def paintEvent(self, event):
        painter = QPainter(self); painter.fillRect(self.rect(), QColor("#050c12"))
        packet = self.engine.frames.get()
        if packet is None:
            painter.setPen(QColor("#c1d8e0")); painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.engine.error or "Preparando câmera; permita o acesso no Windows.")
            return
        frame = packet.image
        h, w = frame.shape[:2]; ratio = min(self.width() / w, self.height() / h)
        rw, rh = w * ratio, h * ratio; left, top = (self.width() - rw) / 2, (self.height() - rh) / 2
        rect = QRectF(left, top, rw, rh)
        image = QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_BGR888)
        painter.drawImage(rect, image)
        if packet.number != self._last_number:
            self.display_times.append(time.perf_counter()); self._last_number = packet.number
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        result = self.engine.snapshot()
        fresh = time.perf_counter() - result.get("timestamp", -math.inf) < .55
        point = lambda p: QPointF(left + p[0] * rw, top + p[1] * rh)
        if fresh:
            painter.setPen(QPen(QColor("#54e6ff"), 1.7))
            for hand in result.get("hands", []):
                for a, b in EDGES:
                    painter.drawLine(point(hand[a]), point(hand[b]))
                for p in hand:
                    painter.setBrush(QColor("#defcff")); painter.drawEllipse(point(p), 2.4, 2.4)
            painter.setFont(QFont("Segoe UI", 10))
            for box in result.get("faces", []):
                x, y, bw, bh = box
                painter.setBrush(Qt.BrushStyle.NoBrush); painter.drawRoundedRect(QRectF(left + x * rw, top + y * rh, bw * rw, bh * rh), 5, 5)
            for car in result.get("cars", []):
                x, y, bw, bh = car["box"]
                painter.setPen(QPen(QColor("#54e6ff"), 2)); painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(left + x * rw, top + y * rh, bw * rw, bh * rh), 5, 5)
                title = f"#{car['id']} {car['label']} · {car.get('color') or 'cor não identificada'}"
                painter.drawText(QPointF(left + x * rw + 5, max(18, top + y * rh - 7)), title)
                painter.drawText(QPointF(left + x * rw + 5, top + y * rh + 20), car.get("plate") or "Lendo placa…")
            for item in result.get("objects", []):
                x, y, bw, bh = item["box"]
                painter.setPen(QPen(QColor("#54e6ff"), 2)); painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(left + x * rw, top + y * rh, bw * rw, bh * rh), 5, 5)
                painter.drawText(QPointF(left + x * rw + 5, max(18, top + y * rh - 7)), item["label"])
            for line in result.get("texts", []):
                x, y, bw, bh = line["box"]
                box = QRectF(left + x * rw, top + y * rh, max(100, bw * rw), max(27, bh * rh))
                painter.fillRect(box, QColor(3, 14, 20, 225)); painter.setPen(QColor("#dcf9ff"))
                text = line.get("translation") or "Traduzindo localmente…"
                painter.drawText(box.adjusted(4, 2, -4, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text[:65])
            for note in result.get("notes", []):
                if note["at"] not in self._note_stamps:
                    self._note_stamps.add(note["at"])
                    hands = result.get("hands", [])
                    if note["hand"] < len(hands):
                        self._particles.append((note["at"], tuple(hands[note["hand"]][8][:2]), note["midi"]))
            if len(self._note_stamps) > 100:
                self._note_stamps = {p[0] for p in self._particles}
        with self.engine.draw_lock:
            drawing = [list(stroke) for stroke in self.engine.drawing.strokes] if self.engine.mode == "sketch" else []
        painter.setPen(QPen(QColor(self.engine.config["drawing_color"]), self.engine.config["drawing_width"], Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for stroke in drawing:
            for a, b in zip(stroke, stroke[1:]):
                painter.drawLine(point(a), point(b))
        now = time.perf_counter()
        for stamp, p, midi in list(self._particles):
            age = now - stamp
            if age > .55:
                continue
            painter.setPen(QPen(QColor(110, 235, 255, round(255 * (1 - age / .55))), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(point(p), 12 + age * 65, 12 + age * 65)
            note_name = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"][midi % 12] + str(midi // 12 - 1)
            painter.drawText(point((p[0] + .015, p[1] - .035 - age * .09)), note_name)

    @property
    def fps(self):
        if len(self.display_times) < 2:
            return 0
        return (len(self.display_times) - 1) / max(.01, self.display_times[-1] - self.display_times[0])


class VidaRealWindow(QWidget):
    def __init__(self, parent=None, external: bool = False):
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("JARVIS · Vida Real"); self.resize(1080, 760)
        self.setStyleSheet("QWidget{background:#08121a;color:#dff8ff;font:13px 'Segoe UI'} QPushButton{padding:9px;border:1px solid #24414c;border-radius:8px;background:#10232d} QPushButton:checked{background:#145568;border-color:#54e6ff} QLabel#status{color:#9bc5d3}")
        self.engine = RealLifeEngine(); self._external = external
        self._identify_request = None
        self._voice_owner = object()
        self._identify_text = ""; self._identify_until = -math.inf
        self.canvas = CameraCanvas(self.engine)
        self.status = QLabel("Preparando câmera local…"); self.status.setWordWrap(True); self.status.setObjectName("status")
        self.sign = QLabel(""); self.sign.setStyleSheet("font: bold 22px 'Segoe UI';color:#54e6ff")
        self.metrics = QLabel(""); self.metrics.setStyleSheet("color:#789ca8;font-size:11px")
        self.mode_buttons = {}
        root = QVBoxLayout(self); root.setContentsMargins(12, 12, 12, 12)
        header = QHBoxLayout(); header.addWidget(QLabel("VIDA REAL")); header.addStretch()
        header.addWidget(self.metrics)
        close = QPushButton("Fechar"); close.clicked.connect(self.close); header.addWidget(close)
        root.addLayout(header); root.addWidget(self.canvas, 1)
        root.addWidget(self.sign); root.addWidget(self.status)
        modes = QHBoxLayout()
        for value, title in MODES.items():
            button = QPushButton(title); button.setCheckable(True)
            button.clicked.connect(lambda checked, mode=value: self.open_mode(mode))
            self.mode_buttons[value] = button; modes.addWidget(button)
        root.addLayout(modes)
        controls = QHBoxLayout()
        self.pause = QPushButton("Pausar detecção"); self.pause.setCheckable(True); self.pause.clicked.connect(self._pause)
        undo = QPushButton("Desfazer traço"); undo.clicked.connect(self._undo)
        clear = QPushButton("Limpar desenho"); clear.clicked.connect(self._clear_drawing)
        export = QPushButton("Salvar desenho privado"); export.clicked.connect(self._save_drawing)
        retry = QPushButton("Tentar câmera"); retry.clicked.connect(self._retry)
        for widget in (self.pause, undo, clear, export, retry):
            controls.addWidget(widget)
        root.addLayout(controls)
        self.timer = QTimer(self); self.timer.setInterval(33); self.timer.timeout.connect(self._refresh); self.timer.start()
        QTimer.singleShot(0, lambda: self.engine.start(external=self._external))
        self.open_mode("vision")

    def open_mode(self, mode: str, target: str | None = None):
        self.engine.switch(mode, target)
        for value, button in self.mode_buttons.items():
            button.setChecked(value == self.engine.mode)
        self.sign.setText("")
        self.show(); self.raise_(); self.activateWindow()

    def _pause(self, checked):
        self.engine.paused = checked
        if checked and self.engine._audio:
            self.engine._audio.silence()
        self.pause.setText("Retomar detecção" if checked else "Pausar detecção")

    def _refresh(self):
        self.canvas.update()
        result = self.engine.snapshot()
        now = time.perf_counter()
        request = self._identify_request
        if request:
            ready = result.get("objects_timestamp", -math.inf) >= request["at"] and now - result.get("objects_timestamp", -math.inf) <= 1
            if ready or now >= request["deadline"]:
                self._identify_request = None
                reply = identification_reply(result, request["kind"], request["at"], now)
                self._identify_text = reply; self._identify_until = now + 4
                IDENTIFY_VOICE.submit(request["reply"], reply, self._voice_owner)
        self.status.setText(self._identify_text if now < self._identify_until else self.engine.error or ("Detecção pausada; câmera continua ao vivo." if self.engine.paused else self.engine.status))
        self.metrics.setText(f"Preview {self.canvas.fps:.0f} FPS · análise {result.get('delay_ms', 0):.0f} ms · local")
        if self.engine.mode == "libras":
            letter = result.get("sign")
            self.sign.setText((letter + f"  {result.get('sign_confidence', 0):.0%}") if letter else "Letras: A B C D E I L M N O R S U V W")

    def identify(self, reply, kind="all"):
        if not callable(reply):
            return
        at = time.perf_counter()
        IDENTIFY_VOICE.cancel(self._voice_owner)
        self._identify_text = ""; self._identify_until = -math.inf
        self.open_mode("vision")
        self._identify_request = {"reply": reply, "kind": kind, "at": at, "deadline": at + 6}

    def _undo(self):
        with self.engine.draw_lock:
            self.engine.drawing.undo()

    def _clear_drawing(self):
        with self.engine.draw_lock:
            self.engine.drawing.clear()

    def _save_drawing(self):
        # Export only the drawn strokes, never the camera or recognized plates/faces.
        import cv2
        import numpy as np
        packet = self.engine.frames.get()
        if packet is None:
            self.status.setText("Espere um quadro de câmera antes de salvar."); return
        path, _ = QFileDialog.getSaveFileName(self, "Salvar somente o desenho — fundo sem câmera", "Jarvis-desenho.png", "PNG (*.png)")
        if not path:
            return
        h, w = packet.image.shape[:2]; output = np.zeros((h, w, 3), dtype=np.uint8)
        color = QColor(self.engine.config["drawing_color"]); bgr = (color.blue(), color.green(), color.red())
        with self.engine.draw_lock:
            strokes = [list(stroke) for stroke in self.engine.drawing.strokes]
        for stroke in strokes:
            for a, b in zip(stroke, stroke[1:]):
                cv2.line(output, (round(a[0] * w), round(a[1] * h)), (round(b[0] * w), round(b[1] * h)), bgr, self.engine.config["drawing_width"], cv2.LINE_AA)
        ok, raw = cv2.imencode(".png", output)
        try:
            if not ok:
                raise OSError("PNG não criado")
            Path(path).write_bytes(raw.tobytes())
            self.status.setText("Desenho salvo sem câmera, rostos, textos ou placas.")
        except OSError:
            self.status.setText("Não consegui salvar. Escolha uma pasta com permissão de escrita.")

    def _retry(self):
        self.engine.close()
        if self.engine.capture_thread and self.engine.capture_thread.is_alive():
            self.engine.error = "O driver ainda está liberando a câmera; aguarde antes de tentar novamente."
            return
        self.engine = RealLifeEngine(); self.canvas.engine = self.engine
        self.engine.start(external=self._external)
        self.open_mode("vision")

    def closeEvent(self, event):
        self._identify_request = None
        IDENTIFY_VOICE.cancel(self._voice_owner)
        self.timer.stop(); self.engine.close()
        super().closeEvent(event)
