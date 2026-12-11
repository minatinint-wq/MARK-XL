import asyncio
import json
import threading
import unittest
from unittest.mock import patch
from actions import fish_voice as fish

@patch.object(fish, "BACKUP_VOICE_ID", "test-voice-alternate")
class ApprovedRotation(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, primary_ok=False, backup_ok=True):
        calls=[];emitted=[];notices=[]
        async def stream(*args):raise fish.FishVoiceError("unavailable",503)
        def primary(*args):
            calls.append("primary")
            if primary_ok:return b"primary-pcm"
            raise fish.FishVoiceError("unavailable",503)
        def backup(*args):
            calls.append("backup")
            if backup_ok:return b"backup-pcm"
            raise fish.FishVoiceError("unavailable",503)
        session=fish.FishVoiceSession(lambda pcm,name:emitted.append((pcm,name)),notices.append,
            config=lambda:({"enabled":True,"jarvis_backup_enabled":True},"test-key"),
            synth=primary,backup_synth=backup,streamer=stream)
        task=asyncio.create_task(session.run())
        try:
            session.capture(b"unapproved-native")
            session.finish("Olá, senhor.")
            await asyncio.wait_for(session.jobs.join(),2)
        finally:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
        return calls,emitted,notices

    async def test_backup_recovers_with_approved_identity(self):
        calls,audio,_=await self.exercise()
        self.assertEqual(calls,["primary","backup"])
        self.assertEqual(audio,[(b"backup-pcm",fish.BACKUP_VOICE_NAME)])

    async def test_primary_success_does_not_call_backup(self):
        calls,audio,_=await self.exercise(primary_ok=True)
        self.assertEqual(calls,["primary"])
        self.assertEqual(audio,[(b"primary-pcm",fish.VOICE_NAME)])

    async def test_both_fail_do_not_leak_generic_audio(self):
        calls,audio,notices=await self.exercise(backup_ok=False)
        self.assertEqual(calls,["primary","backup"])
        self.assertEqual(audio,[])
        self.assertIn("duas vozes Jarvis aprovadas falharam",notices[-1])

    async def test_mute_during_backup_discards_late_audio(self):
        started=threading.Event();release=threading.Event();emitted=[]
        async def stream(*args):raise fish.FishVoiceError("unavailable",503)
        def primary(*args):raise fish.FishVoiceError("unavailable",503)
        def backup(*args):started.set();release.wait(3);return b"late-pcm"
        session=fish.FishVoiceSession(lambda *v:emitted.append(v),lambda _:None,
            config=lambda:({"enabled":True,"jarvis_backup_enabled":True},"test-key"),
            synth=primary,backup_synth=backup,streamer=stream)
        task=asyncio.create_task(session.run())
        try:
            session.finish("Teste.")
            self.assertTrue(await asyncio.to_thread(started.wait,2))
            session.cancel();release.set()
            await asyncio.wait_for(session.jobs.join(),2)
            self.assertEqual(emitted,[])
        finally:
            release.set();task.cancel()
            try:await task
            except asyncio.CancelledError:pass

@patch.object(fish, "BACKUP_VOICE_ID", "test-voice-alternate")
class RotationPayload(unittest.TestCase):
    def test_only_approved_references_use_same_free_model(self):
        requests=[]
        class Response:
            headers={"Content-Type":"audio/pcm"}
            def __enter__(self):self.sent=False;return self
            def __exit__(self,*args):pass
            def read(self,n):
                if self.sent:return b""
                self.sent=True;return b"\x01\x00"*40
        class Opener:
            def open(self,request,timeout):requests.append(request);return Response()
        with patch.object(fish.urllib.request,"build_opener",return_value=Opener()):
            fish.synthesize("Teste.","test-key")
            fish.synthesize_backup("Teste.","test-key")
        self.assertEqual([json.loads(r.data)["reference_id"] for r in requests],[fish.VOICE_ID,fish.BACKUP_VOICE_ID])
        self.assertEqual([r.get_header("Model") for r in requests],["s2.1-pro-free"]*2)
if __name__=="__main__":unittest.main()
