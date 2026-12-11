import math
import time
import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

from actions.real_life_core import AirDrawing, Frame, GestureNotes, LatestFrame, PlateVote, dominant_color, normalize_plate, voice_request
from actions.real_life_engine import DEFAULT_CONFIG, RealLifeEngine, VehicleTracks, read_config
from actions.real_life_libras import LibrasRecognizer, hand_features
from actions.real_life_services import LocalStringSynth


class PlateTests(unittest.TestCase):
    def test_formats_and_position_specific_ocr_corrections(self):
        for raw, expected in {"ABC1D23": "ABC1D23", "ABC-1234": "ABC-1234", "ABCID23": "ABC1D23", "AB0-I234": "ABO-1234", "abc1d23": "ABC1D23"}.items():
            self.assertEqual(normalize_plate(raw), expected)
        for raw in ["", "AB1234", "ABCDEFG", "ABC1D234", "A8C1D23", "placa ABC1D23", "1231234"]:
            self.assertIsNone(normalize_plate(raw))

    def test_three_independent_frames_and_conflict_do_not_confirm_early(self):
        vote = PlateVote()
        self.assertIsNone(vote.observe("ABC1D23", 1, 0))
        for _ in range(5):
            self.assertIsNone(vote.observe("ABC1D23", 1, .1))
        self.assertIsNone(vote.observe("ABC1D23", 2, .2))
        self.assertEqual(vote.observe("ABC1D23", 3, .3), "ABC1D23")
        self.assertIsNone(vote.confirmed(10))

    def test_track_votes_do_not_leak_to_a_new_vehicle(self):
        tracks = VehicleTracks()
        obs = {"box": (.1, .1, .3, .3), "label": "carro", "confidence": .9}
        old = tracks.update([obs], 0)[0]
        old["plate"] = "ABC1D23"
        self.assertEqual(tracks.update([{**obs, "box": (.12, .1, .3, .3)}], .1)[0]["id"], old["id"])
        new = tracks.update([obs], 3)[0]
        self.assertNotEqual(new["id"], old["id"]); self.assertIsNone(new["plate"])


class CameraRulesTests(unittest.TestCase):
    def test_invalid_config_and_frame_cannot_reach_qt_paint(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            for key, value in [("drawing_width", "large"), ("drawing_color", "red"), ("mirror", "yes"), ("camera_index", -1), ("local_translation_model", "bad model"), ("inference_hz", float("nan"))]:
                path.write_text(json.dumps({"version": 1, key: value}), encoding="utf-8")
                with self.subTest(key=key), self.assertRaises(ValueError):
                    read_config(path)
        mailbox = LatestFrame()
        with self.assertRaises(ValueError):
            mailbox.put(np.zeros((20, 20, 3), np.float64))
        with self.assertRaises(ValueError):
            mailbox.put(np.zeros((20, 20, 3), np.uint8), float("nan"))

    def test_commands_route_modes_and_never_treat_negation_as_navigation(self):
        self.assertEqual(voice_request("Jarvis, abrir modo visão"), {"action": "open", "mode": "vision"})
        self.assertEqual(voice_request("modo cordas no ar")["mode"], "strings")
        self.assertEqual(voice_request("escaneia esse carro pra mim"), {"action": "scan", "mode": "cars"})
        self.assertEqual(voice_request("traduzir para inglês")["target"], "en")
        self.assertIsNone(voice_request("não abrir modo visão"))
        self.assertIsNone(voice_request("me conta uma história"))

    def test_latest_frame_replaces_queue_and_owns_a_copy(self):
        mailbox = LatestFrame(); frame = np.zeros((20, 30, 3), np.uint8)
        for _ in range(100):
            mailbox.put(frame)
        frame[:] = 255
        latest = mailbox.get()
        self.assertEqual(latest.number, 100); self.assertFalse(latest.image.any())
        self.assertIsNone(mailbox.get(after=100))
        mailbox.clear(); self.assertIsNone(mailbox.get())
        with self.assertRaises(ValueError):
            mailbox.put(np.zeros((1, 1), np.uint8))

    def test_body_sampling_avoids_glass_and_tires(self):
        blue = np.zeros((150, 200, 3), np.uint8); blue[:] = (220, 60, 20)
        blue[:45] = 0; blue[125:] = 0
        color, confidence = dominant_color(blue)
        self.assertEqual(color, "azul"); self.assertGreater(confidence, .95)
        white = np.full((80, 100, 3), 250, np.uint8)
        self.assertEqual(dominant_color(white)[0], "branco")
        mixed = np.zeros((80, 100, 3), np.uint8); mixed[:, :50] = (255, 0, 0); mixed[:, 50:] = (0, 0, 255)
        self.assertIsNone(dominant_color(mixed)[0])

    def test_lost_hand_breaks_strokes_instead_of_connecting_across_frame(self):
        drawing = AirDrawing(); drawing.update((.1, .1), 0); drawing.update((.15, .1), .05)
        drawing.update(None, .1); drawing.update((.8, .8), .2)
        self.assertEqual(len(drawing.strokes), 2)
        self.assertEqual(len(drawing.strokes[1]), 1)
        drawing.undo(); self.assertEqual(len(drawing.strokes), 1)
        drawing.clear(); self.assertFalse(drawing.strokes)

    def test_mode_changes_share_capture_and_external_path_never_opens_webcam(self):
        engine = RealLifeEngine(dict(DEFAULT_CONFIG))
        engine._infer = lambda packet, mode, target, faces: {"message": mode}
        engine.start(external=True)
        worker = engine.worker_thread
        for mode in ["vision", "libras", "strings", "translate", "sketch", "camera", "cars"]:
            engine.switch(mode)
            engine.feed_external(np.full((40, 50, 3), 128, np.uint8))
            self.assertIs(engine.worker_thread, worker)
            self.assertIsNone(engine.capture_thread)
        engine.close(); self.assertFalse(engine.running); self.assertIsNone(engine.frames.get())

    def test_camera_failure_releases_source_and_preserves_error(self):
        class BrokenCapture:
            def __init__(self): self.released = False
            def read(self): raise OSError("Câmera de teste desconectada")
            def release(self): self.released = True
        capture = BrokenCapture(); engine = RealLifeEngine(dict(DEFAULT_CONFIG), lambda: capture)
        engine._infer = lambda *args: {"message": "test"}
        engine.start(); deadline = time.perf_counter() + 2
        while not engine.error and time.perf_counter() < deadline:
            time.sleep(.01)
        self.assertIn("desconectada", engine.error); engine.close(); self.assertTrue(capture.released)


class MusicTests(unittest.TestCase):
    @staticmethod
    def hand(closed=True):
        points = [(.5, .5, 0)] * 21
        points[5], points[17], points[8], points[4] = (.3, .5, 0), (.7, .5, 0), (.5, .4, 0), ((.51 if closed else .8), .4, 0)
        return points

    def test_pinch_is_edge_triggered_and_lost_hand_releases_the_note(self):
        notes = GestureNotes({"notes": [50, 58, 67]})
        on = notes.update([self.hand()], 0)
        self.assertEqual(on[0][0], "on"); self.assertIn(on[0][2], [50, 58, 67])
        self.assertEqual(notes.update([self.hand()], .02), [])
        self.assertEqual(notes.update([], .05), [])
        self.assertEqual(notes.update([], .2)[0][0], "off")
        notes.update([self.hand()], .3)
        self.assertEqual(notes.update([self.hand(False)], .35)[0][0], "off")

    def test_audio_callback_outputs_the_requested_fundamental_without_a_music_api(self):
        class Stream:
            def __init__(self, **kwargs): self.callback = kwargs["callback"]
            def start(self): return None
            def stop(self): return None
            def close(self): return None
        with patch("sounddevice.OutputStream", Stream):
            synth = LocalStringSynth(); synth.event("on", 0, 50)
            audio = np.zeros((24000, 1), np.float32); synth._callback(audio, 24000, None, None)
            frequencies = np.fft.rfftfreq(len(audio), 1 / 48000)
            peak = frequencies[np.argmax(np.abs(np.fft.rfft(audio[:, 0])))]
            self.assertAlmostEqual(peak, 440 * 2 ** ((50 - 69) / 12), delta=3)
            self.assertLessEqual(float(np.abs(audio).max()), 1)
            synth.close()

    def test_dark_or_lost_camera_does_not_sustain_an_old_instrument_note(self):
        class Audio:
            silent = False
            def silence(self): self.silent = True
        engine = RealLifeEngine(dict(DEFAULT_CONFIG)); engine._audio = Audio()
        engine.gestures.active[0] = (50, time.perf_counter())
        engine._infer(Frame(1, time.perf_counter(), np.zeros((40, 40, 3), np.uint8)), "strings", "pt", None)
        self.assertTrue(engine._audio.silent); self.assertFalse(engine.gestures.active)


class LibrasTests(unittest.TestCase):
    def test_real_trained_medoids_match_their_labels_and_ood_is_rejected(self):
        model = LibrasRecognizer()
        for pose in model.model["poses"]:
            result = model.predict(pose["sampleFeature"])
            self.assertEqual(result["label"], pose["letter"]); self.assertTrue(result["eligible"])
        self.assertFalse(model.predict([3.5] * 42)["eligible"])
        self.assertIsNone(hand_features([(1, 1)] * 21))

    def test_geometry_is_translation_rotation_scale_and_mirror_invariant(self):
        model = LibrasRecognizer(); feature = np.asarray(model.model["poses"][0]["sampleFeature"]).reshape(21, 2)
        points = np.column_stack((-feature[:, 0], -feature[:, 1]))
        a = hand_features(points)
        angle = .6; rotation = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
        b = hand_features(points @ rotation * 132 + [320, 240])
        c = hand_features(points * [-2, 2] + [110, 440])
        self.assertTrue(np.allclose(a, b, atol=1e-6)); self.assertTrue(np.allclose(a, c, atol=1e-6))

    def test_temporal_confirmation_requires_one_supported_stable_hand(self):
        model = LibrasRecognizer(); feature = np.asarray(model.model["poses"][0]["sampleFeature"]).reshape(21, 2)
        hands = [[((320 - x * 100) / 640, (240 - y * 100) / 480, 0) for x, y in feature]]
        self.assertIsNone(model.update(hands, 640, 480, 0)["sign"])
        self.assertIsNone(model.update(hands, 640, 480, .1)["sign"])
        self.assertEqual(model.update(hands, 640, 480, .21)["sign"], "A")
        self.assertFalse(model.update(hands, 640, 480, .25)["sign_new"])
        self.assertIsNone(model.update(hands * 2, 640, 480, .3)["sign"])
        self.assertIsNone(model.update([], 640, 480, .4)["sign"])


if __name__ == "__main__":
    unittest.main()
