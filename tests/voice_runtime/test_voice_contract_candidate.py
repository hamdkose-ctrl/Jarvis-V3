import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from jarvis.voice_input import CaptureGate
from jarvis.voice.voice_output import PlaybackBuffer, Offer

A = b'\x11\x11' * 3
B = b'\x22\x22' * 3
SILENCE = b'\0\0'

class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.voice = PlaybackBuffer('fixed-voice', 1000, 5)
        self.first = self.voice.begin('request-a', 'fixed-voice')

    def test_buffer_backpressure_and_drain(self):
        self.assertIs(self.voice.offer(self.first,A), Offer.ACCEPTED)
        self.assertIs(self.voice.offer(self.first,B), Offer.FULL)
        self.assertEqual(self.voice.render_for(self.first,2)[0], A[:4])
        self.assertIs(self.voice.offer(self.first,B), Offer.ACCEPTED)
        self.assertTrue(self.voice.finish(self.first))
        self.assertEqual(self.voice.render_for(self.first,5)[0], A[4:] + B + SILENCE)
        self.assertIsNone(self.voice.active)

    def test_interruption_discards_buffer_and_late_chunk(self):
        self.voice.offer(self.first,A)
        self.assertTrue(self.voice.stop(self.first))
        self.assertEqual(self.voice.render_for(self.first,3)[0], SILENCE*3)
        self.assertIs(self.voice.offer(self.first,B), Offer.STALE)

    def test_old_completion_does_not_stop_new_answer(self):
        self.voice.offer(self.first,A)
        new = self.voice.begin('request-b','fixed-voice')
        self.voice.offer(new,B)
        self.assertFalse(self.voice.finish(self.first))
        self.assertFalse(self.voice.stop(self.first))
        self.assertEqual(self.voice.render_for(new,3)[0], B)
        self.assertIs(self.voice.active,new)

    def test_mute_unmute_does_not_revive_audio(self):
        self.voice.offer(self.first,A)
        self.voice.set_muted(True)
        self.assertIsNone(self.voice.begin('request-b','fixed-voice'))
        self.voice.set_muted(False)
        self.assertEqual(self.voice.render_for(self.first,3)[0],SILENCE*3)
        self.assertIs(self.voice.offer(self.first,A),Offer.STALE)
        new = self.voice.begin('request-b','fixed-voice')
        self.assertIs(self.voice.offer(new,B),Offer.ACCEPTED)

    def test_voice_identity_not_silently_switched(self):
        with self.assertRaises(ValueError):
            self.voice.begin('request-b','another-voice')
        self.assertIs(self.voice.active,self.first)

    def test_delayed_producer_thread_cannot_overwrite_current(self):
        waiting, proceed = Event(), Event()
        def late():
            waiting.set()
            if not proceed.wait(2): raise TimeoutError()
            return self.voice.offer(self.first,A), self.voice.finish(self.first)
        with ThreadPoolExecutor(1) as pool:
            f = pool.submit(late)
            try:
                self.assertTrue(waiting.wait(2))
                new = self.voice.begin('request-b','fixed-voice')
                self.voice.offer(new,B)
            finally:
                proceed.set()
            self.assertEqual(f.result(2),(Offer.STALE,False))
        self.assertEqual(self.voice.render_for(new,3)[0],B)

    def test_other_owner_token_is_rejected(self):
        other = PlaybackBuffer('fixed-voice',1000,5)
        foreign = other.begin('request-a','fixed-voice')
        self.assertIs(self.voice.offer(foreign,A),Offer.STALE)

    def test_missing_token_never_owns_idle_buffer(self):
        self.voice.stop(self.first)
        self.assertIs(self.voice.offer(None,A),Offer.STALE)
        self.assertFalse(self.voice.finish(None))
        self.assertEqual(self.voice.render_for(self.first,3)[0],SILENCE*3)

    def test_bad_and_oversized_pcm(self):
        for value in (b'',b'\x01',b'\0'*12):
            with self.assertRaises(ValueError): self.voice.offer(self.first,value)

class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.gate = CaptureGate()
        self.token = self.gate.begin('profile-a','session-a')

    def test_no_submission_before_release_or_double_final(self):
        self.assertIsNone(self.gate.final(self.token,'Sesi aç'))
        self.assertTrue(self.gate.release(self.token))
        result = self.gate.final(self.token,'  Sesi aç  ')
        self.assertEqual((result.profile_id,result.session_id,result.text),('profile-a','session-a','Sesi aç'))
        self.assertIsNone(self.gate.final(self.token,'Sesi aç'))
        self.assertNotIn('Sesi aç',repr(result))

    def test_stale_final_cannot_cross_profiles(self):
        self.gate.release(self.token)
        new = self.gate.begin('profile-b','session-b')
        self.assertIsNone(self.gate.final(self.token,'Sesi aç'))
        self.assertFalse(self.gate.invalidate(self.token))
        self.gate.release(new)
        self.assertEqual(self.gate.final(new,'Saat kaç').profile_id,'profile-b')

    def test_capture_fault_invalidates_pending_final(self):
        self.gate.release(self.token)
        self.assertTrue(self.gate.invalidate(self.token))
        self.assertIsNone(self.gate.final(self.token,'Sesi aç'))

    def test_missing_token_never_owns_idle_capture(self):
        self.gate.invalidate(self.token)
        self.assertFalse(self.gate.release(None))
        self.assertFalse(self.gate.invalidate(None))
        self.assertIsNone(self.gate.final(None,'Sesi aç'))

    def test_silence_never_submits(self):
        self.gate.release(self.token)
        self.assertIsNone(self.gate.final(self.token,'  '))
        self.assertIsNone(self.gate.final(self.token,'late'))

if __name__=='__main__': unittest.main()
