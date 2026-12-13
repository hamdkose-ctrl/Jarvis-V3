"""Local microphone input. Only a released final utterance becomes a Request."""

from array import array
from dataclasses import InitVar, dataclass, field
from datetime import datetime, timezone
import sys
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from .request import RequestOrigin, RequestSource


@dataclass(frozen=True, eq=False, slots=True)
class Capture:
    """Local capture identity, not an authorization or Request ID."""
    profile_id: str
    session_id: str


_FINAL_ISSUER = object()


@dataclass(frozen=True, eq=False, slots=True)
class FinalSpeech:
    profile_id: str
    session_id: str
    text: str = field(repr=False)
    _request_id: str = field(default_factory=lambda: uuid4().hex, init=False, repr=False)
    _created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), init=False, repr=False)
    _claim_lock: object = field(default_factory=Lock, init=False, repr=False)
    _claimed: bool = field(default=False, init=False, repr=False)
    _issuer: InitVar[object] = None

    def __post_init__(self, _issuer):
        if _issuer is not _FINAL_ISSUER:
            raise ValueError('final must be issued by capture gate')

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        # This local handle and its claim lock must never be duplicated.
        memo[id(self)] = self
        return self


class CaptureGate:
    """User-controlled single-utterance experiment; no partials become requests.
    Driver/UI explicitly opens, releases, or invalidates a capture. Only a final
    for a released, intact capture may be handed to the shared Request adapter.
    """
    def __init__(self):
        self._lock = Lock()
        self._current = None
        self._released = False

    def begin(self, profile_id: str, session_id: str) -> Capture:
        if not profile_id or not session_id:
            raise ValueError('capture needs trusted origin')
        with self._lock:
            self._current = Capture(profile_id, session_id)
            self._released = False
            return self._current

    def release(self, token: Capture) -> bool:
        with self._lock:
            if self._current is None or token is not self._current or self._released:
                return False
            self._released = True
            return True

    def invalidate(self, token: Capture) -> bool:
        """For input overflow, device failure, cancellation or invalidated scope."""
        with self._lock:
            if self._current is None or token is not self._current:
                return False
            self._current = None
            self._released = False
            return True

    def final(self, token: Capture, text: str) -> FinalSpeech | None:
        if type(text) is not str:
            raise ValueError('text must be a final string')
        with self._lock:
            if self._current is None or token is not self._current or not self._released:
                return None
            self._current = None
            self._released = False
            if not text.strip():
                return None
            return FinalSpeech(token.profile_id, token.session_id, text.strip(), _issuer=_FINAL_ISSUER)


def request_from_final(final: FinalSpeech, origin):
    """Construct only the existing Request; the shared session still owns dispatch.

    One successful claim per gate-issued final, including copies and concurrent callers. The
    stable request identity also lets the common session reject repeat dispatch.
    This is not persistent replay protection or an authorization grant. The trusted
    origin comes from the session, never from recognized audio.
    """
    if type(final) is not FinalSpeech or not isinstance(origin, RequestOrigin):
        raise ValueError('typed final and trusted origin required')
    if (origin.source is not RequestSource.VOICE or
            (final.profile_id, final.session_id) != (origin.profile_id, origin.session_id)):
        raise ValueError('voice origin mismatch')
    with final._claim_lock:
        if final._claimed:
            raise ValueError('final speech already claimed')
        request = origin.create(final._request_id, final._created_at, text=final.text)
        object.__setattr__(final, '_claimed', True)
        return request


RATE = 16000
BLOCK = 320  # 20ms requested; actual device latency is reported separately


def pcm_to_float(data):
    values = array('h')
    values.frombytes(bytes(data))
    if sys.byteorder != 'little':
        values.byteswap()
    return [v / 32768 for v in values]


def capture(recognizer, sd, device, stop, *, max_seconds=30, ready=None, origin=None, clock=time.perf_counter):
    """User-opened, user-released capture; no partials, no overflow final.
    Blocking device read runs on a worker, not a GUI or asyncio thread.
    """
    gate = CaptureGate()
    token = gate.begin(origin.profile_id, origin.session_id) if origin else gate.begin('local-experiment', uuid4().hex)
    decoder = recognizer.stream()
    frames = 0
    parts = []
    release_seen = None
    started = clock()
    try:
        with sd.RawInputStream(device=device, samplerate=RATE, blocksize=BLOCK,
                               channels=1, dtype='int16', latency='low') as stream:
            latency_ms = stream.latency * 1000
            started = clock()
            if ready is not None:
                ready.set()
            while not stop.is_set():
                if clock() - started >= max_seconds:
                    raise TimeoutError('capture deadline')
                data, overflow = stream.read(BLOCK)
                if overflow:
                    raise RuntimeError('input overflow')
                if stop.is_set():
                    # Finish the already-started read; never start another block.
                    # Up to one block can straddle release in this blocking probe.
                    release_seen = clock()
                samples = pcm_to_float(data)
                if len(samples) != BLOCK:
                    raise RuntimeError('incomplete microphone block')
                frames += len(samples)
                decoder.accept(samples, sample_rate=RATE)
                if decoder.is_endpoint:
                    part = decoder.end_utterance().strip()
                    if part:
                        parts.append(part)
            if release_seen is None:
                release_seen = clock()
        if not frames:
            gate.invalidate(token)
            return None, {'status':'empty_capture','frames':0,'release_observed_to_final_ms':None}
        gate.release(token)
        tail = decoder.finish().strip()
        if tail:
            parts.append(tail)
        final = gate.final(token, ' '.join(parts))
        return final, {'status':'final' if final else 'no_speech', 'frames':frames,
                       'device_latency_ms':latency_ms,
                       'release_observed_to_final_ms':(clock()-release_seen)*1000,
                       'natural_segments':len(parts)-bool(tail)}
    except BaseException:
        gate.invalidate(token)
        raise


class VoiceInputError(RuntimeError):
    """The local microphone or recognizer could not deliver a final utterance."""


def listen_for_interrupt(vad_path, device, audible, stop):
    """Return the local detection time. This input creates no transcript or request."""
    import numpy as np
    import sherpa_onnx as sherpa
    import sounddevice as sd

    while not audible.wait(.02):
        if stop.is_set():
            return None
    if stop.is_set():
        return None
    config = sherpa.VadModelConfig()
    config.silero_vad.model = str(vad_path)
    config.silero_vad.min_speech_duration = .12
    detector = sherpa.VoiceActivityDetector(config, buffer_size_in_seconds=2)
    frame_count = config.silero_vad.window_size
    selected = sd.default.device[0] if device is None else device
    with sd.RawInputStream(device=selected, samplerate=RATE, blocksize=frame_count,
                           channels=1, dtype="int16", latency="low") as stream:
        while not stop.is_set():
            data, overflow = stream.read(frame_count)
            if overflow:
                raise VoiceInputError("Sesle kesme sırasında mikrofon taşması.")
            if stop.is_set():
                break
            detector.accept_waveform(np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768)
            if detector.is_speech_detected() and not stop.is_set():
                return time.perf_counter()
    return None


def open_microphone(model_dir, device=None):
    try:
        import sounddevice as sd
        from sedalib import Recognizer
    except (ImportError, OSError):
        raise VoiceInputError("Ses bağımlılıkları kullanılamıyor.") from None
    try:
        selected = sd.default.device[0] if device is None else device
        if selected < 0:
            raise ValueError("no default microphone")
        sd.check_input_settings(device=selected, samplerate=RATE, channels=1, dtype="int16")
        recognizer = Recognizer(model_dir, mode="fast", endpoint_silence=.25, punctuate=False)
    except (OSError, ValueError, RuntimeError, sd.PortAudioError):
        raise VoiceInputError("Mikrofon, yerel model veya ses bağımlılıkları kullanılamıyor.") from None
    return recognizer, sd, selected


def microphone_requests(origin, model_dir, device=None, *, output=None):
    """Capture only after explicit local interaction and yield one final per turn."""
    recognizer, sd, selected = open_microphone(model_dir, device)
    while True:
        options = " Sessize al: m. Sesi aç: u." if output is not None else ""
        print("JARVIS: Konuşmak için Enter, çıkmak için q ve Enter." + options, flush=True)
        line = sys.stdin.readline()
        if not line or line.strip().lower() == "q":
            return
        choice = line.strip().lower()
        if choice:
            if output is not None and choice in ("m", "u"):
                output.set_muted(choice == "m")
                print("JARVIS: " + ("Ses kapalı." if choice == "m" else "Ses açık."), flush=True)
            continue
        if output is not None:
            if not output.stop():
                raise VoiceInputError("Önceki ses akışı mikrofonu henüz bırakmadı.")
        stop, ready = Event(), Event()
        results = []

        def read_audio():
            try:
                final, _ = capture(recognizer, sd, selected, stop, ready=ready, origin=origin)
                results.append(final)
            except (OSError, ValueError, RuntimeError, sd.PortAudioError):
                pass

        reader = Thread(target=read_audio, daemon=True)
        reader.start()
        try:
            if ready.wait(5):
                print("JARVIS: Konuş. Bitirince Enter’a bas.", flush=True)
                if not sys.stdin.readline():
                    return
        finally:
            stop.set()
            reader.join(timeout=5)
        if reader.is_alive() or not results:
            raise VoiceInputError("Mikrofon denemesi tamamlanamadı.")
        if results[0] is None:
            print("JARVIS: Konuşma algılanmadı.", flush=True)
            continue
        yield request_from_final(results[0], origin)
