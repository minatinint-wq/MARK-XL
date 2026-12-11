import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
import time
import unittest
import tempfile
from unittest.mock import patch

import numpy as np
from PyQt6.QtWidgets import QApplication

from actions.real_life_window import VidaRealWindow
from actions.real_life_core import MODES


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_seven_modes_keep_one_window_engine_and_preview_surface(self):
        window = VidaRealWindow(external=True)
        window.engine._infer = lambda packet, mode, target, faces: {"message": mode, "hands": [], "faces": []}
        self.application.processEvents()
        engine, canvas = window.engine, window.canvas
        frame = np.full((240, 320, 3), (30, 90, 140), dtype=np.uint8)
        for mode in MODES:
            window.open_mode(mode)
            number = window.engine.feed_external(frame)
            deadline = time.monotonic() + 2
            while window.engine.snapshot().get("message") != mode and time.monotonic() < deadline:
                self.application.processEvents(); time.sleep(.01)
            self.assertEqual(window.engine.snapshot().get("message"), mode)
            self.assertIs(window.engine, engine); self.assertIs(window.canvas, canvas)
            self.assertTrue(window.mode_buttons[mode].isChecked())
        image = canvas.grab().toImage()
        self.assertGreater(image.width(), 100); self.assertGreater(image.height(), 100)
        self.assertFalse(image.isNull())
        with tempfile.TemporaryDirectory() as folder:
            private = Path(folder) / "drawing.png"
            with window.engine.draw_lock:
                window.engine.drawing.strokes = [[(.2, .2), (.8, .8)]]
            with patch("actions.real_life_window.QFileDialog.getSaveFileName", return_value=(str(private), "PNG")):
                window._save_drawing()
            import cv2
            saved = cv2.imread(str(private))
            self.assertEqual(tuple(saved[0, 0]), (0, 0, 0))
            self.assertTrue(saved.any())
            self.assertFalse(np.any(np.all(saved == frame[0, 0], axis=2)))
        window.close(); self.application.processEvents()
        self.assertFalse(engine.running)
        self.assertIsNone(engine.frames.get())

    def test_identify_waits_for_new_frame_and_calls_voice_once_only_when_requested(self):
        from unittest.mock import Mock
        window = VidaRealWindow(external=True)
        window.engine._infer = lambda packet, mode, target, faces: {"message": mode, "objects_timestamp": packet.timestamp, "objects": [{"class_id": 16, "label": "cachorro", "box": (.1, .1, .3, .3), "confidence": .9}], "hands": []}
        self.application.processEvents()
        voice = Mock()
        window.engine.feed_external(np.full((100, 140, 3), 128, np.uint8))
        self.application.processEvents(); window._refresh()
        voice.assert_not_called()
        window.identify(voice, "animal")
        window._refresh(); voice.assert_not_called()
        window.engine.feed_external(np.full((100, 140, 3), 128, np.uint8))
        deadline = time.monotonic() + 2
        while not voice.called and time.monotonic() < deadline:
            self.application.processEvents(); window._refresh(); time.sleep(.01)
        voice.assert_called_once_with("Identifiquei: cachorro.")
        window._refresh(); voice.assert_called_once()
        self.assertEqual(window.status.text(), "Identifiquei: cachorro.")
        window.engine.status = "must not overwrite identification"
        window._refresh(); self.assertEqual(window.status.text(), "Identifiquei: cachorro.")
        window._identify_until = -1
        window._refresh(); self.assertEqual(window.status.text(), "must not overwrite identification")
        window.close(); self.application.processEvents()

    def test_blocking_voice_callback_does_not_block_gui_event_processing(self):
        import threading
        from PyQt6.QtCore import QTimer
        entered, release, tick = threading.Event(), threading.Event(), threading.Event()
        window = VidaRealWindow(external=True)
        window.engine._infer = lambda packet, mode, target, faces: {"message": mode}
        self.application.processEvents()
        def blocked(_text):
            entered.set(); release.wait(2)
        try:
            window.identify(blocked)
            window._identify_request["deadline"] = -1
            window._refresh()
            self.assertTrue(entered.wait(1))
            QTimer.singleShot(0, tick.set)
            self.application.processEvents()
            self.assertTrue(tick.is_set())
            self.assertFalse(release.is_set())
            self.assertIn("imagem recente", window.status.text())
        finally:
            window.close(); release.set(); self.application.processEvents()


if __name__ == "__main__":
    unittest.main()
