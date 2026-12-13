"""One local voice generation and its Windows audio stream."""

from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from threading import Event, Lock, Thread
import time
from uuid import uuid4


class Offer(Enum):
    ACCEPTED = 'accepted'
    FULL = 'full'
    STALE = 'stale'


@dataclass(frozen=True, eq=False, slots=True)
class Playback:
    request_id: str
    voice_id: str


class PlaybackBuffer:
    """One selected voice; bounded PCM16 mono buffer, generation-scoped.

    render() hands bytes to a hypothetical device callback, not physical playback
    evidence. A real driver must abort already submitted device buffers on stop.
    Producer handles FULL with backpressure outside the audio callback.
    """
    def __init__(self, voice_id: str, sample_rate: int, max_buffer_ms: int = 200):
        if not voice_id or type(sample_rate) is not int or sample_rate <= 0:
            raise ValueError('invalid voice identity or rate')
        if type(max_buffer_ms) is not int or max_buffer_ms <= 0:
            raise ValueError('invalid buffer duration')
        self._voice_id = voice_id
        self.sample_rate = sample_rate
        self.capacity = 2 * (sample_rate * max_buffer_ms // 1000)
        if not self.capacity:
            raise ValueError('buffer too small for one frame')
        self._lock = Lock()
        self._muted = False
        self._active = None
        self._finished = False
        self._chunks = deque()
        self._size = 0

    def _clear(self):
        self._active = None
        self._finished = False
        self._chunks.clear()
        self._size = 0

    def begin(self, request_id: str, voice_id: str):
        if not request_id or voice_id != self._voice_id:
            raise ValueError('invalid request or different voice')
        with self._lock:
            if self._muted:
                return None
            self._clear()
            self._active = Playback(request_id, voice_id)
            return self._active

    def offer(self, token: Playback, pcm: bytes) -> Offer:
        if type(pcm) is not bytes or not pcm or len(pcm) % 2:
            raise ValueError('nonempty whole PCM16 frames required')
        if len(pcm) > self.capacity:
            raise ValueError('producer must split oversized chunks')
        with self._lock:
            if self._active is None or self._active is not token or self._muted or self._finished:
                return Offer.STALE
            if self._size + len(pcm) > self.capacity:
                return Offer.FULL
            self._chunks.append(pcm)
            self._size += len(pcm)
            return Offer.ACCEPTED

    def finish(self, token: Playback) -> bool:
        """Mark generation complete, letting current queued PCM drain."""
        with self._lock:
            if self._active is None or self._active is not token:
                return False
            self._finished = True
            if not self._size:
                self._clear()
            return True

    def stop(self, token: Playback | None = None) -> bool:
        """Stop playback only. None represents explicit stop of current speech."""
        with self._lock:
            if self._active is None or (token is not None and token is not self._active):
                return False
            self._clear()
            return True

    def set_muted(self, value: bool):
        if type(value) is not bool:
            raise ValueError('mute must be boolean')
        with self._lock:
            self._muted = value
            if value:
                self._clear()

    def render(self, frames: int) -> bytes:
        return self._render(frames, None)[0]

    def render_for(self, token: Playback, frames: int) -> tuple[bytes, int]:
        """Device callbacks must carry their generation; return bytes actually dequeued."""
        if not isinstance(token, Playback):
            raise ValueError('playback token required')
        return self._render(frames, token)

    def _render(self, frames: int, token: Playback | None) -> tuple[bytes, int]:
        if type(frames) is not int or frames < 0:
            raise ValueError('invalid frame count')
        out = bytearray(frames * 2)
        with self._lock:
            if token is not None and self._active is not token:
                return bytes(out), 0
            pos = 0
            while self._chunks and pos < len(out):
                chunk = self._chunks.popleft()
                n = min(len(out) - pos, len(chunk))
                out[pos:pos+n] = chunk[:n]
                self._size -= n
                pos += n
                if n < len(chunk):
                    self._chunks.appendleft(chunk[n:])
            if self._finished and not self._size:
                self._clear()
        return bytes(out), pos

    @property
    def active(self):
        with self._lock:
            return self._active


def chunks_pcm(tts, text):
    import numpy as np
    for chunk in tts.stream(text, length_scale=1.18):
        data = np.asarray(chunk, dtype=np.float32)
        if data.ndim != 1 or not np.isfinite(data).all():
            raise ValueError('invalid TTS audio')
        if data.size:
            yield (np.clip(data, -1, 1) * 32767).astype('<i2').tobytes()


SEDA_VOICE_ID = 'seda-tts-v0.1'


def play(sd, pcm_chunks, rate, device, *, cut_after_ms=None, interrupt_at=None,
         playback=None, audible=None, timeout=30, clock=time.perf_counter):
    """One explicit device stream and voice generation. Abort only that stream.
    Driver-abort return is not evidence of physical acoustic silence.
    """
    if cut_after_ms is not None and (not math.isfinite(cut_after_ms) or cut_after_ms <= 0):
        raise ValueError('cut time must be positive')
    metrics = {'first_chunk_ms':None,'first_device_handoff_ms':None,
               'driver_abort_ms':None,'output_underflows':0,'handed_frames':0,
               'physical_silence_ms':None,'physical_first_sound_ms':None,
               'interrupt_to_driver_abort_ms':None}
    buf = PlaybackBuffer(SEDA_VOICE_ID, rate) if playback is None else playback
    if buf.sample_rate != rate:
        raise ValueError('playback sample rate mismatch')
    token = buf.begin(uuid4().hex, SEDA_VOICE_ID)
    if token is None:
        return dict(metrics, status='muted', producer_stopped=True, errors=[])
    done, stop, producer_done, drained, primed = Event(), Event(), Event(), Event(), Event()
    errors = []
    started = clock()
    priming_bytes = min(buf.capacity, 2 * max(1, rate * 60 // 1000))
    callback_frames = max(1, rate // 50)
    # Refill in device-sized pieces. Waiting for room for a full queue's
    # worth of ready PCM lets a partially filled callback pad a gap.
    refill_bytes = min(buf.capacity, 2 * callback_frames)

    def produce():
        queued = 0
        try:
            for pcm in pcm_chunks:
                if stop.is_set():
                    break
                if type(pcm) is not bytes or not pcm or len(pcm)%2:
                    raise ValueError('invalid PCM16 block')
                if metrics['first_chunk_ms'] is None:
                    metrics['first_chunk_ms'] = (clock()-started)*1000
                for i in range(0, len(pcm), refill_bytes):
                    block = pcm[i:i+refill_bytes]
                    while not stop.is_set():
                        result = buf.offer(token, block)
                        if result is Offer.STALE:
                            return
                        if result is Offer.ACCEPTED:
                            if not primed.is_set():
                                queued += len(block)
                                if queued >= priming_bytes:
                                    primed.set()
                            break
                        # A large next block can hit backpressure below the
                        # threshold. Start draining what is already queued.
                        primed.set()
                        stop.wait(.005)
                    if stop.is_set():
                        return
            if not stop.is_set():
                buf.finish(token)
        except Exception as exc:
            errors.append(type(exc).__name__)
            buf.stop(token)
        finally:
            producer_done.set()
            primed.set()

    def callback(outdata, frames, timing, status):
        try:
            if status.output_underflow:
                metrics['output_underflows'] += 1
            data, count = buf.render_for(token, frames)
            outdata[:] = data
            if count:
                if metrics['first_device_handoff_ms'] is None:
                    metrics['first_device_handoff_ms'] = (clock()-started)*1000
                    if audible is not None:
                        audible.set()
                metrics['handed_frames'] += count//2
        except Exception as exc:
            errors.append(type(exc).__name__)
            raise
        if buf.active is not token:
            drained.set()
            raise sd.CallbackStop

    thread = Thread(target=produce, daemon=True)
    outcome = 'device_completed'
    try:
        thread.start()
        while True:
            ready = primed.wait(.005)
            if errors:
                outcome = 'producer_error'
            elif clock() - started >= timeout:
                outcome = 'timeout'
            elif interrupt_at is not None and interrupt_at() is not None:
                outcome = 'cut_before_audio'
            elif ready and buf.active is not token:
                outcome = 'no_audio'
            elif not ready:
                continue
            break

        if outcome == 'device_completed':
            with sd.RawOutputStream(device=device, samplerate=rate, channels=1,
                                dtype='int16', blocksize=callback_frames, latency='low',
                                callback=callback, finished_callback=done.set) as stream:
                metrics['device_latency_ms'] = stream.latency*1000
                while not done.wait(.005):
                    elapsed = (clock()-started)*1000
                    first = metrics['first_device_handoff_ms']
                    signal = interrupt_at() if interrupt_at is not None else None
                    cut_due = cut_after_ms is not None and first is not None and elapsed-first>=cut_after_ms
                    if errors or elapsed >= timeout*1000 or signal is not None or cut_due:
                        outcome = 'producer_error' if errors else ('timeout' if elapsed>=timeout*1000 else 'cut')
                        cut = clock()
                        stop.set(); buf.stop(token); stream.abort()
                        metrics['driver_abort_ms'] = (clock()-cut)*1000
                        if signal is not None and outcome == 'cut':
                            metrics['interrupt_to_driver_abort_ms'] = (clock()-signal)*1000
                        break
    finally:
        stop.set(); buf.stop(token)
        if thread.ident is not None:
            thread.join(timeout=2)
    if outcome == 'device_completed':
        if thread.is_alive():
            outcome = 'producer_not_stopped'
        elif errors:
            outcome = 'producer_error'
        elif not drained.is_set():
            outcome = 'device_stopped_unexpectedly'
        elif metrics['handed_frames']==0:
            outcome = 'no_audio'
        elif cut_after_ms is not None or interrupt_at is not None:
            outcome = 'cut_not_exercised'
    elif outcome in {'cut', 'cut_before_audio'} and (thread.is_alive() or errors):
        # A driver abort alone is not a successful cut if the producer failed.
        outcome = 'producer_not_stopped' if thread.is_alive() else 'producer_error'
    metrics.update(status=outcome,producer_stopped=producer_done.is_set(),errors=errors)
    return metrics


class VoiceOutput:
    """One session-owned voice. Its stop control affects only current speech."""

    def __init__(self, sd, synthesizer, device, *, on_error, listener=None, on_listener_error=None):
        self._sd = sd
        self._synthesizer = synthesizer
        self._device = device
        self._on_error = on_error
        self._buffer = PlaybackBuffer(SEDA_VOICE_ID, synthesizer.sample_rate)
        self._thread = None
        self._interrupt = None
        self._muted = False
        self._failed = Event()
        self._listener = listener
        self._on_listener_error = on_listener_error
        self._listener_stuck = Event()

    @classmethod
    def open(cls, model_dir, speaker, *, on_error, listener=None, on_listener_error=None):
        try:
            import sounddevice as sd
            from sedalib import Synthesizer
            import numpy  # noqa: F401, required by streaming PCM conversion
        except (ImportError, OSError):
            on_error()
            return None
        try:
            device = sd.default.device[1] if speaker is None else speaker
            if device < 0:
                raise ValueError("no default speaker")
            synthesizer = Synthesizer(model_dir)
            sd.check_output_settings(device=device, samplerate=synthesizer.sample_rate,
                                     channels=1, dtype="int16")
        except Exception:
            on_error()
            return None
        return cls(sd, synthesizer, device, on_error=on_error, listener=listener,
                   on_listener_error=on_listener_error)

    def _disable(self):
        if not self._failed.is_set():
            self._failed.set()
            self._on_error()

    @property
    def speaking(self):
        return self._buffer.active is not None

    @property
    def available(self):
        return not self._failed.is_set()

    @property
    def muted(self):
        return self._muted

    def stop(self):
        if self._thread is not None and self._thread.is_alive():
            self._interrupt.set()
            self._thread.join(timeout=3)
            if self._thread.is_alive():
                self._disable()
                return False
        return not self._listener_stuck.is_set()

    def set_muted(self, value):
        if value:
            self.stop()
        self._buffer.set_muted(value)
        self._muted = value

    def speak(self, text):
        self.stop()
        if self._muted or self._failed.is_set():
            return
        interrupt = self._interrupt = Event()

        def render():
            if interrupt.is_set():
                return
            audible = Event()
            listener_stop = Event()
            detected = []
            listener = self._listener
            monitor = None
            if listener is not None:
                def watch():
                    try:
                        when = listener(audible, listener_stop)
                        if when is not None:
                            detected.append(when)
                    except Exception:
                        self._listener = None
                        if self._on_listener_error is not None:
                            self._on_listener_error()

                monitor = Thread(target=watch, daemon=True)
                monitor.start()

            def interruption():
                if interrupt.is_set():
                    return time.perf_counter()
                return detected[0] if detected else None

            try:
                report = play(
                    self._sd, chunks_pcm(self._synthesizer, text),
                    self._synthesizer.sample_rate, self._device, playback=self._buffer,
                    audible=audible, interrupt_at=interruption,
                )
            except Exception:
                self._disable()
                return
            finally:
                listener_stop.set()
                if monitor is not None:
                    monitor.join(timeout=2)
                    if monitor.is_alive():
                        self._listener = None
                        self._listener_stuck.set()
                        if self._on_listener_error is not None:
                            self._on_listener_error()
            if report["status"] not in {"cut_not_exercised", "cut", "cut_before_audio"}:
                self._disable()

        self._thread = Thread(target=render, daemon=True)
        self._thread.start()
