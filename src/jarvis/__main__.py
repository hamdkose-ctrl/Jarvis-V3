"""Single Windows entry point for the initial text-input slice."""

import argparse
import asyncio
import errno
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from .paths import ProfilePaths, development_profile
from .ollama_adapter import local_provider_hub
from .provider import MessageRole, ModelCall, ModelMessage, OutputMode, ProviderError
from .request import RequestOrigin, RequestSource
from .runtime import Correlation, EventStatus, RuntimeEvent, RuntimeProblem


class ProfileInUse(Exception):
    """Another process owns this profile."""


@contextmanager
def profile_owner(profile: ProfilePaths):
    import msvcrt

    profile.root.mkdir(parents=True, exist_ok=True)
    # Keep the file: the OS byte lock, not its existence, is ownership.
    with (profile.root / "instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise ProfileInUse from error
            raise
        # Closing the file releases its OS lock, including on process death.
        yield


def record(log, session_id, event, status, started, *, request=None, error_code=None):
    trace = Correlation(session_id) if request is None else Correlation.from_request(request)
    entry = RuntimeEvent(
        correlation=trace, component="application", event=event,
        timestamp=datetime.now(timezone.utc),
        duration_ms=round((perf_counter() - started) * 1000, 3),
        status=EventStatus(status),
        source=None if request is None else request.source,
        problem=None if error_code is None else RuntimeProblem(error_code),
    )
    log.write(json.dumps(entry.log_fields(), ensure_ascii=True) + "\n")
    log.flush()


def text_session(profile: ProfilePaths, started: float, *, model=None,
                 output=OutputMode.TEXT) -> int:
    profile.log_dir.mkdir(parents=True, exist_ok=True)
    session_id = uuid4().hex
    hub = local_provider_hub() if model is not None else None
    # The local OS user's actual profile and text adapter define ingress scope.
    origin = RequestOrigin(session_id, "local", profile.root.name, RequestSource.TEXT)
    with (profile.log_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        record(log, session_id, "application.started", "ok", started)
        print("JARVIS: Yazılı giriş açık. " + (
            "Model seçilmedi; anlama ve görev yürütme henüz bağlı değil." if hub is None
            else "Yerel model denemesi açık; görev yürütme bağlı değil."), flush=True)
        try:
            for line in sys.stdin:
                received = perf_counter()
                if not line.strip():
                    continue
                # The existing local OS-user profile is the only input scope.
                # This label is not remote identity or permission verification.
                request = origin.create(
                    request_id=uuid4().hex, created_at=datetime.now(timezone.utc),
                    text=line.removesuffix("\n"),
                )
                record(log, request.session_id, "request.received",
                       "not_processed" if hub is None else "ok", received, request=request)
                if hub is None:
                    print(f"JARVIS: İstek alındı ({request.request_id}); henüz işlenemiyor.", flush=True)
                    continue
                call = ModelCall(request, (
                    ModelMessage(MessageRole.SYSTEM,
                                 "Sen JARVIS'sin. Kullanıcıya Türkçe, açık ve kısa yanıt ver. "
                                 "Herhangi bir araç veya bilgisayar işlemi yaptığını iddia etme."),
                    ModelMessage(MessageRole.USER, request.text),
                ), output)
                try:
                    reply = asyncio.run(hub.generate(
                        call, profile=profile, provider_id="ollama", model_id=model))
                except ProviderError as error:
                    record(log, session_id, "model.failed", "error", received,
                           request=request, error_code=error.problem.value)
                    print("JARVIS: Model yanıtı alınamadı (" + error.problem.value + ").", flush=True)
                except KeyboardInterrupt:
                    record(log, session_id, "model.cancelled", "cancelled", received, request=request)
                    raise
                else:
                    record(log, session_id, "model.replied", "ok", received, request=request)
                    print("JARVIS: " + reply.text, flush=True)
        except KeyboardInterrupt:
            record(log, session_id, "application.stopped", "cancelled", started)
            print("\nJARVIS: Kapatıldı.", flush=True)
            return 130
        except (OSError, ValueError):
            # No raw exception text, paths, or user input in diagnostics.
            record(log, session_id, "application.failed", "error", started,
                   error_code="session_io_error")
            raise
        record(log, session_id, "application.stopped", "ok", started)
        print("JARVIS: Kapatıldı.", flush=True)
        return 0


def main() -> int:
    started = perf_counter()
    if sys.platform != "win32":
        print("JARVIS: Bu uygulama Windows gerektiriyor.", file=sys.stderr, flush=True)
        return 1
    parser = argparse.ArgumentParser(description="JARVIS — yerel model denemesi")
    parser.add_argument("--local-model", choices=[route.model_id for route in local_provider_hub().routes()],
                        help="Açık seçim: güvenilir, cloud kapalı yerel Ollama; otomatik kurulum yok.")
    parser.add_argument("--json", action="store_true", help="Modelden JSON nesnesi iste.")
    args = parser.parse_args()
    if args.json and args.local_model is None:
        parser.error("--json requires --local-model")
    try:
        profile = development_profile()
    except (RuntimeError, ValueError):
        print("JARVIS: Yerel profil yolu geçersiz.", file=sys.stderr, flush=True)
        return 1
    try:
        with profile_owner(profile):
            return text_session(profile, started, model=args.local_model,
                                output=OutputMode.JSON if args.json else OutputMode.TEXT)
    except ProfileInUse:
        print("JARVIS: Bu profil zaten açık.", file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError):
        print("JARVIS: Profil, giriş veya tanılama erişimi başarısız.", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
