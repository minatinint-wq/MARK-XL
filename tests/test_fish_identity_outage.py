import asyncio
import unittest
from actions.fish_voice import FishVoiceSession, FishVoiceError, VOICE_NAME

class VoiceIdentityOutage(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, fallback=False, recover=False, missing_text=False):
        emitted=[];notices=[]
        async def unavailable(*args):raise FishVoiceError("Indisponível",503)
        def http(*args):
            if recover:return b"jarvis-pcm"
            raise FishVoiceError("Indisponível",503)
        session=FishVoiceSession(lambda pcm,voice:emitted.append((pcm,voice)),notices.append,
            config=lambda:({"enabled":True,"speed":1,"allow_native_fallback":fallback},"test-key"),
            streamer=unavailable,synth=http)
        task=asyncio.create_task(session.run())
        try:
            self.assertTrue(session.capture(b"gemini-pcm"))
            session.finish("" if missing_text else "Resposta visível")
            await asyncio.wait_for(session.jobs.join(),2)
            self.assertFalse(session.pending)
        finally:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
        return emitted,notices
    async def test_provider_failure_does_not_change_voice(self):
        emitted,notices=await self.exercise()
        self.assertEqual(emitted,[])
        self.assertIn("resposta permanece em texto",notices[-1])
    async def test_same_voice_http_recovery_still_plays(self):
        emitted,_=await self.exercise(recover=True)
        self.assertEqual(emitted,[(b"jarvis-pcm",VOICE_NAME)])
    async def test_missing_transcript_never_leaks_other_voice(self):
        emitted,notices=await self.exercise(missing_text=True)
        self.assertEqual(emitted,[]);self.assertIn("Nenhuma voz alternativa",notices[-1])
    async def test_explicit_alternative_remains_opt_in(self):
        emitted,notices=await self.exercise(fallback=True)
        self.assertEqual(emitted,[(b"gemini-pcm",None)])
        self.assertIn("alternativa habilitada",notices[-1])
if __name__=='__main__':unittest.main()
