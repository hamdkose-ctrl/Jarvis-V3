import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from jarvis.voice_input import BLOCK, capture, pcm_to_float
from live_device_probe import play, model_fingerprint, summarize_live
from jarvis.voice.voice_output import PlaybackBuffer


class FakeRecognizer:
    def __init__(self, final='merhaba'):
        self.final=final; self.samples=[]; self.is_endpoint=False; self.finished=False
    def stream(self): return self
    def accept(self, samples, sample_rate): self.samples.extend(samples)
    def finish(self): self.finished=True; return self.final


class FakeInput:
    latency=.01
    def __init__(self, stop, overflow=False, incomplete=False):
        self.stop=stop;self.overflow=overflow;self.incomplete=incomplete;self.reads=0;self.closed=False
    def __enter__(self): return self
    def __exit__(self,*a): self.closed=True
    def read(self,n):
        self.reads+=1
        if self.reads==2: self.stop.set()
        return b'\x00\x00'*(n-1 if self.incomplete else n), self.overflow


class FakeSD:
    class CallbackStop(Exception): pass
    def __init__(self, *, cadence=.001, on_buffer=None):
        self.stream=None
        self.cadence=cadence
        self.on_buffer=on_buffer
    def RawOutputStream(self, **kw):
        self.stream=FakeOutput(self,kw);return self.stream


class FakeOutput:
    latency=.01
    def __init__(self,sd,kw):
        self.sd=sd;self.kw=kw;self.stop=Event();self.aborted=False;self.closed=False;self.samples=0
    def __enter__(self):
        def run():
            try:
                while not self.stop.wait(self.sd.cadence):
                    data=bytearray(2*self.kw['blocksize'])
                    try:
                        self.kw['callback'](data,self.kw['blocksize'],None,SimpleNamespace(output_underflow=False))
                    finally:
                        if self.sd.on_buffer is not None:
                            self.sd.on_buffer(bytes(data))
                    self.samples+=len(data)//2
            except self.sd.CallbackStop: pass
            finally: self.kw['finished_callback']()
        self.thread=Thread(target=run);self.thread.start();return self
    def abort(self): self.aborted=True; self.stop.set(); self.thread.join()
    def __exit__(self,*a): self.stop.set();self.thread.join();self.closed=True


class DeviceTests(unittest.TestCase):
    def test_model_fingerprint_changes_with_weights(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);model=root/'model.onnx';model.write_bytes(b'old')
            old=model_fingerprint(root)
            self.assertEqual(old,model_fingerprint(root))
            model.write_bytes(b'new');self.assertNotEqual(old,model_fingerprint(root))
    def test_summary_does_not_turn_missing_into_pass(self):
        row={'command':'speaker','model_sha256':'a','device_index':1,'status':'cut','driver_abort_ms':2}
        result=summarize_live([row,dict(row,driver_abort_ms=4)])
        self.assertEqual(result['driver_abort_ms']['p95'],4)
        self.assertEqual(result['physical_silence_ms']['unmeasured'],2)
        self.assertIsNone(result['physical_silence_ms']['p95'])
        with self.assertRaises(ValueError): summarize_live([row,dict(row,device_index=2)])
    def test_pcm(self): self.assertEqual(pcm_to_float(b'\x00\x80\x00\x00\xff\x7f'),[-1,0,32767/32768])
    def test_capture_final(self):
        stop=Event();stream=FakeInput(stop);rec=FakeRecognizer();sd=SimpleNamespace(RawInputStream=lambda **kw:stream)
        final,report=capture(rec,sd,1,stop)
        self.assertEqual(final.text,'merhaba');self.assertEqual(report['frames'],2*BLOCK);self.assertEqual(len(rec.samples),2*BLOCK)
        self.assertTrue(stream.closed);self.assertTrue(rec.finished)
        self.assertNotIn('merhaba',str(report))
    def test_capture_failure(self):
        for flag in ('overflow','incomplete'):
            stop=Event();stream=FakeInput(stop,**{flag:True});rec=FakeRecognizer();sd=SimpleNamespace(RawInputStream=lambda **kw:stream)
            with self.assertRaises(RuntimeError): capture(rec,sd,1,stop)
            self.assertFalse(rec.finished);self.assertTrue(stream.closed)
    def test_empty_capture(self):
        stop=Event();stop.set();stream=FakeInput(stop);rec=FakeRecognizer();sd=SimpleNamespace(RawInputStream=lambda **kw:stream)
        final,report=capture(rec,sd,1,stop)
        self.assertIsNone(final);self.assertEqual(report['status'],'empty_capture');self.assertFalse(rec.finished)
    def test_old_callback_cannot_drain_new_pcm(self):
        buf=PlaybackBuffer('v',1000);old=buf.begin('old','v');new=buf.begin('new','v')
        buf.offer(new,b'\x01\x00'*4)
        self.assertEqual(buf.render_for(old,4),(bytes(8),0))
        self.assertEqual(buf.render_for(new,4),(b'\x01\x00'*4,8))
    def test_play_completes(self):
        sd=FakeSD();report=play(sd,[b'\x01\x00'*160],8000,1,timeout=2)
        self.assertEqual(report['status'],'device_completed');self.assertEqual(report['handed_frames'],160)
        self.assertTrue(sd.stream.closed);self.assertIsNone(report['physical_first_sound_ms'])
    def test_play_does_not_insert_silence_between_ready_pcm_chunks(self):
        output = []
        sd = FakeSD(cadence=.02, on_buffer=output.append)
        first = b'\x01\x00' * 720  # 90 ms, midway through a 20 ms callback.
        next_chunk = b'\x02\x00' * 1600
        report = play(sd, [first, next_chunk], 8000, 1, timeout=3)
        pcm = b''.join(output)
        self.assertEqual(report['status'], 'device_completed')
        self.assertEqual(report['handed_frames'], 2320)
        self.assertEqual(pcm[1436:1444], b'\x01\x00' * 2 + b'\x02\x00' * 2)
        self.assertTrue(pcm.startswith(first + next_chunk))

    def test_play_cut(self):
        sd=FakeSD();report=play(sd,[b'\x01\x00'*160]*300,8000,1,cut_after_ms=10,timeout=2)
        self.assertEqual(report['status'],'cut');self.assertTrue(sd.stream.aborted);self.assertTrue(report['producer_stopped'])
        self.assertIsNone(report['physical_silence_ms']);self.assertLess(report['handed_frames'],48000)
    def test_no_audio_and_producer_error(self):
        sd=FakeSD();self.assertEqual(play(sd,[],8000,1,timeout=2)['status'],'no_audio')
        sd=FakeSD();self.assertEqual(play(sd,[b'x'],8000,1,timeout=2)['status'],'producer_error')
    def test_cut_not_exercised(self):
        sd=FakeSD();self.assertEqual(play(sd,[b'\x01\x00'],8000,1,cut_after_ms=500,timeout=2)['status'],'cut_not_exercised')

    def test_external_interrupt_aborts_only_active_stream(self):
        from time import perf_counter
        sd = FakeSD()

        def signal_after_playback():
            return perf_counter() if sd.stream is not None and sd.stream.samples else None

        report = play(sd, [bytes(320)]*300, 8000, 1,
                      interrupt_at=signal_after_playback, timeout=2)
        self.assertEqual(report['status'], 'cut')
        self.assertIsNotNone(report['interrupt_to_driver_abort_ms'])
        self.assertTrue(sd.stream.aborted)
        self.assertTrue(report['producer_stopped'])

    def test_muted_output_skips_device_and_unmute_plays_a_new_response(self):
        from jarvis.voice.voice_output import SEDA_VOICE_ID
        sd = FakeSD()
        buf = PlaybackBuffer(SEDA_VOICE_ID, 8000)
        buf.set_muted(True)

        def must_not_generate():
            self.fail('muted playback consumed TTS')
            yield b''

        report = play(sd, must_not_generate(), 8000, 1, playback=buf)
        self.assertEqual(report['status'], 'muted')
        self.assertEqual(report['handed_frames'], 0)
        self.assertIsNone(sd.stream)
        buf.set_muted(False)
        report = play(sd, [bytes(320)], 8000, 1, playback=buf, timeout=2)
        self.assertEqual(report['status'], 'device_completed')
        self.assertEqual(report['handed_frames'], 160)

    def test_session_mute_stops_current_voice_and_only_new_output_resumes(self):
        from unittest.mock import patch
        from jarvis.voice.voice_output import VoiceOutput
        started = Event()
        stopped = Event()
        errors = []
        generated = []

        def played(sd, chunks, rate, device, *, playback, playback_started, interrupt_at):
            generated.append(next(chunks))
            started.set()
            for _ in range(100):
                if interrupt_at() is not None:
                    stopped.set()
                    return {"status": "cut"}
                Event().wait(.01)
            return {"status": "timeout"}

        session = VoiceOutput(None, SimpleNamespace(sample_rate=8000), 0,
                              on_error=lambda: errors.append(True))
        with patch("jarvis.voice.voice_output.play", side_effect=played), \
                patch("jarvis.voice.voice_output.chunks_pcm", side_effect=lambda voice, text: iter([text])):
            try:
                session.speak("first")
                self.assertTrue(started.wait(1))
                session.set_muted(True)
                self.assertTrue(stopped.is_set())
                session.speak("muted")
                session.set_muted(False)
                started.clear()
                session.speak("new")
                self.assertTrue(started.wait(1))
            finally:
                session.stop()
        self.assertEqual(generated, ["first", "new"])
        self.assertEqual(errors, [])

    def test_output_opens_only_after_first_pcm_is_available(self):
        from time import sleep
        sd = FakeSD()

        def late():
            sleep(.03)
            self.assertIsNone(sd.stream)
            yield bytes(320)

        report = play(sd, late(), 8000, 1, timeout=2)
        self.assertEqual(report['status'], 'device_completed')
        self.assertEqual(report['handed_frames'], 160)

    def test_session_distinguishes_preparation_and_driver_drain(self):
        from unittest.mock import patch
        from jarvis.voice.voice_output import VoiceOutput

        preparing, start_device, draining = Event(), Event(), Event()

        def playback(*args, playback_started=None, interrupt_at=None, **kwargs):
            preparing.set()
            if start_device.wait(2) and playback_started is not None:
                playback_started.set()
            draining.set()
            for _ in range(100):
                if interrupt_at() is not None:
                    return {"status":"cut"}
                Event().wait(.01)
            return {"status":"timeout"}

        session = VoiceOutput(None, SimpleNamespace(sample_rate=8000), 0,
                              on_error=lambda: self.fail("unexpected voice error"))
        with patch("jarvis.voice.voice_output.play", side_effect=playback):
            session.speak("test")
            try:
                self.assertTrue(preparing.wait(1))
                self.assertTrue(session.active)
                self.assertFalse(session.speaking)
                start_device.set()
                self.assertTrue(draining.wait(1))
                self.assertTrue(session.speaking)
                session.interrupt_current()
            finally:
                start_device.set()
                self.assertTrue(session.stop())
            self.assertFalse(session.speaking)

    def test_session_stop_aborts_active_speech(self):
        from unittest.mock import patch
        from jarvis.voice.voice_output import VoiceOutput
        delivering = Event()
        sd = FakeSD(on_buffer=lambda _: delivering.set())
        completed = Event()
        results = []

        def tracked(*args, **kwargs):
            result = play(*args, **kwargs)
            results.append(result)
            completed.set()
            return result

        session = VoiceOutput(sd, SimpleNamespace(sample_rate=8000), 1,
                              on_error=lambda: self.fail("unexpected voice error"))
        with patch("jarvis.voice.voice_output.play", side_effect=tracked), \
                patch("jarvis.voice.voice_output.chunks_pcm", return_value=iter([bytes(320)]*300)):
            session.speak("test")
            try:
                self.assertTrue(delivering.wait(2))
                session.interrupt_current()
                self.assertTrue(completed.wait(2))
            finally:
                self.assertTrue(session.stop())
        self.assertTrue(completed.is_set())
        self.assertEqual(results[0]["status"], "cut")
        self.assertGreater(results[0]["handed_frames"], 0)
        self.assertTrue(sd.stream.aborted)

    def test_timeout_before_first_audio_keeps_timeout(self):
        from time import sleep
        sd = FakeSD()

        def late():
            sleep(.04)
            yield bytes(320)

        report=play(sd,late(),8000,1,timeout=.005)
        self.assertEqual(report['status'],'timeout')
        self.assertEqual(report['handed_frames'],0)
        self.assertIsNone(sd.stream)
        self.assertTrue(report['producer_stopped'])

    def test_interrupt_while_buffering_never_opens_speaker(self):
        from time import perf_counter, sleep
        sd = FakeSD()

        def late():
            sleep(.03)
            yield bytes(320)

        report = play(sd, late(), 8000, 1, interrupt_at=perf_counter, timeout=1)
        self.assertEqual(report['status'], 'cut_before_audio')
        self.assertEqual(report['handed_frames'], 0)
        self.assertIsNone(sd.stream)
        self.assertTrue(report['producer_stopped'])

    def test_release_crossing_first_block_is_not_lost(self):
        stop=Event();stream=FakeInput(stop);stream.reads=1
        rec=FakeRecognizer();sd=SimpleNamespace(RawInputStream=lambda **kw:stream)
        final,report=capture(rec,sd,1,stop)
        self.assertEqual(final.text,'merhaba')
        self.assertEqual(report['frames'],BLOCK)
        self.assertEqual(len(rec.samples),BLOCK)

if __name__=='__main__': unittest.main()
