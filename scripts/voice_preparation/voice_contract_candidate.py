"""07 preparation: isolated candidate for the single Voice owner's I/O boundary.
No microphone, TTS model, authorization, task lifecycle or application runtime.
Tokens belong to one owner instance; a stopped generation never becomes active again.
"""
from collections import deque
from dataclasses import InitVar, dataclass, field
from enum import Enum
from threading import Lock
from datetime import datetime, timezone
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
    from jarvis.request import RequestOrigin, RequestSource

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
