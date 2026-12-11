import time
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from actions.real_life_core import COCO_PT, Frame, LatestReplyWorker, identification_reply, voice_request
from actions.real_life_engine import DEFAULT_CONFIG, RealLifeEngine
from actions.vida_real import vida_real


class IdentifyTests(unittest.TestCase):
    def test_voice_worker_retains_only_latest_pending_request(self):
        worker = LatestReplyWorker(); entered = threading.Event(); release = threading.Event(); done = threading.Event()
        calls = []
        def blocked(text):
            calls.append((text, threading.get_ident())); entered.set(); release.wait(2)
        try:
            worker.submit(blocked, "first")
            self.assertTrue(entered.wait(1))
            thread = worker.thread
            for i in range(100):
                worker.submit(lambda text: (calls.append((text, threading.get_ident())), done.set()), str(i))
            self.assertIs(worker.thread, thread)
            self.assertEqual(worker.pending[1], "99")
            release.set(); self.assertTrue(done.wait(1))
            self.assertEqual([value for value, _ in calls], ["first", "99"])
            self.assertTrue(all(ident != threading.get_ident() for _, ident in calls))
        finally:
            release.set(); worker.close(); worker.thread.join(1)

    def test_voice_callback_exception_is_contained_and_closed_worker_refuses_requests(self):
        worker = LatestReplyWorker(); failed = threading.Event(); done = threading.Event()
        def fail(_text):
            failed.set(); raise RuntimeError("mock callback failure")
        try:
            worker.submit(fail, "ignored"); self.assertTrue(failed.wait(1))
            worker.submit(lambda _: done.set(), "recovered"); self.assertTrue(done.wait(1))
            self.assertEqual(worker.failures, 1)
            worker.close(); self.assertFalse(worker.submit(lambda _: self.fail("closed worker invoked"), "ignored"))
        finally:
            worker.close(); worker.thread.join(1)

    def test_explicit_commands_only_and_action_passes_callback_without_speaking(self):
        self.assertEqual(voice_request("Jarvis, identifica esse animal"), {"action": "identify", "kind": "animal"})
        self.assertEqual(voice_request("Jarvis identifica")['kind'], "all")
        self.assertIsNone(voice_request("não identifica esse objeto"))
        self.assertIsNone(voice_request("explica como identifica esse objeto"))
        voice, player = Mock(), Mock()
        response = vida_real({"action": "identify", "kind": "animal"}, player=player, speak=voice)
        self.assertIn("solicitada", response)
        voice.assert_not_called()
        self.assertIs(player.control_real_life.call_args.args[0]["reply"], voice)

    def test_fresh_detector_labels_only_never_ocr_plates_or_uncertain(self):
        result = {"objects_timestamp": 10, "texts": [{"text": "PRIVATE"}], "cars": [{"plate": "ABC1D23"}], "objects": [
            {"class_id": 16, "label": "injected arbitrary text", "confidence": .91},
            {"class_id": 63, "confidence": .85}, {"class_id": 15, "confidence": .55}]}
        self.assertEqual(len(COCO_PT), 80)
        self.assertEqual(identification_reply(result, "all", 9.9, 10.2), "Identifiquei: cachorro, notebook.")
        self.assertEqual(identification_reply(result, "animal", 9.9, 10.2), "Identifiquei: cachorro.")
        self.assertIn("Não consegui", identification_reply(result, "vehicle", 9.9, 10.2))
        for request, now in [(10.1, 10.2), (9.9, 12), (9.9, 9.8)]:
            self.assertIn("imagem recente", identification_reply(result, "all", request, now))

    def test_vision_reuses_detector_throttles_and_does_not_create_ocr_or_voice(self):
        engine = RealLifeEngine(dict(DEFAULT_CONFIG))
        engine._detector = Mock()
        engine._detector.detect.return_value = [{"class_id": 16, "label": "cachorro", "confidence": .9, "box": (.2, .2, .4, .4)}]
        frame = np.full((50, 60, 3), 128, np.uint8)
        first = engine._read_objects(Frame(1, 10, frame), 10)
        second = engine._read_objects(Frame(2, 10.1, frame), 10.1)
        self.assertIs(first["objects"], second["objects"])
        self.assertEqual(engine._detector.detect.call_count, 1)
        self.assertFalse(engine._detector.detect.call_args.kwargs["vehicles_only"])
        self.assertIsNone(engine._ocr)
        engine._read_objects(Frame(3, 10.31, frame), 10.31)
        self.assertEqual(engine._detector.detect.call_count, 2)
        engine.close(); self.assertFalse(engine._objects)


if __name__ == "__main__":
    unittest.main()
