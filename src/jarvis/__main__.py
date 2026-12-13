"""Single Windows entry point for the initial text-input slice."""

import argparse
import asyncio
import errno
import getpass
import json
import os
import secrets
import sqlite3
import sys
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from .paths import ProfilePaths, development_profile
from .memory import HistoryTurn, Memory
from .brain import MAX_HISTORY, BrainContractError, decide as brain_decide
from .candidates import Candidate, CandidateKind, CandidateSnapshot
from .context import build_context
from .core import (Authorization, Refusal, Refused, TrustedLocalControl, TrustedScope,
                   describe as core_describe)
from .decision import DecisionKind, GoalRelation, TaskShape
from .windows_device import APPLICATIONS, WindowsDevice
from .windows_worker import WindowsWorker
from .worker import Receipt, describe as step_describe, execute
from .permission import apply as permission_apply
from .credentials import CredentialError, ProfileSecrets
from .provider import ModelAccess, ModelClass, ProviderError
from .provider_catalog import provider_hub
from .provider_http import valid_bearer, valid_cloudflare_account
from .reflex import propose_reflex
from .request import RequestOrigin, RequestSource, UIInput
from .runtime import Correlation, EventStatus, RuntimeEvent, RuntimeProblem


_WINDOWS_WAIT_NOTICE_SECONDS = 0.5
_LOCAL_CONFIRM_SECONDS = 30.0
_LOCAL_CONFIRM_COMMAND = ":uygula"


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


def record(log, session_id, event, status, started, *, request=None, error_code=None, finished=None):
    end = perf_counter() if finished is None else finished
    trace = Correlation(session_id) if request is None else Correlation.from_request(request)
    entry = RuntimeEvent(
        correlation=trace, component="application", event=event,
        timestamp=datetime.now(timezone.utc),
        duration_ms=round((end - started) * 1000, 3),
        status=EventStatus(status),
        source=None if request is None else request.source,
        problem=None if error_code is None else RuntimeProblem(error_code),
    )
    write_event(log, entry)


def write_event(log, entry):
    log.write(json.dumps(entry.log_fields(), ensure_ascii=True) + "\n")
    log.flush()


def observed_candidates(history: tuple[HistoryTurn, ...], request, conversation_id: str,
                        *, limit=MAX_HISTORY) -> CandidateSnapshot:
    """Only facts this adapter actually knows: the safe local conversation history."""
    turns = tuple(turn for turn in history[-limit:] if turn.reply is not None)
    return CandidateSnapshot(
        request.owner_id, request.profile_id, request.created_at,
        tuple(Candidate(CandidateKind.LAST_OUTPUT, turn.request.request_id,
                        conversation_id + ":" + turn.request.created_at.isoformat(),
                        "local_conversation_history") for turn in turns))


def core_reason(verdict) -> str:
    """Stable event code only: no argument values, no user text."""
    if isinstance(verdict, Refused):
        return "core.refused." + verdict.reason.value
    if hasattr(verdict, "risk"):
        return "core.authorized"
    return "core.pending_confirmation"


async def run_windows_step(verdict, workers, scope):
    # This timer only presents progress. It neither retries nor changes the effect.
    timer = asyncio.get_running_loop().call_later(
        _WINDOWS_WAIT_NOTICE_SECONDS,
        lambda: print("JARVIS: Windows yanıtını bekliyorum.", flush=True))
    started = perf_counter()
    try:
        step = await execute(verdict, workers, scope)
        return step, started, perf_counter()
    finally:
        timer.cancel()


def report_core_verdict(log, decision, catalog, scope, received, *, workers):
    verdict = permission_apply(decision, catalog, scope)
    record(log, decision.request.session_id, "core.verdict", "ok", received,
           request=decision.request, error_code=core_reason(verdict))
    if not isinstance(verdict, Authorization):
        response = core_describe(verdict)
    else:
        waiting_started = perf_counter()
        try:
            step, started, finished = asyncio.run(run_windows_step(verdict, workers, scope))
        except KeyboardInterrupt:
            record(log, decision.request.session_id, "worker.cancelled", "cancelled",
                   waiting_started, request=decision.request)
            print("JARVIS: Bekleme durdu. Windows işleminin sonucu doğrulanmadı.", flush=True)
            raise
        accepted = isinstance(step, Receipt)
        record(log, decision.request.session_id, "worker.result", "ok" if accepted else "error",
               started, finished=finished, request=decision.request,
               error_code=None if accepted else "worker.unverified")
        response = step_describe(step)
    if isinstance(verdict, Refused) and verdict.reason is Refusal.MISSING_DATA:
        response = response.rstrip(".") + ". Netleştirir misin?"
    return response, verdict


def local_control_preview(decision, verdict):
    # Present only a single supported, already validated local proposal.
    if (not isinstance(verdict, Refused) or verdict.reason is not Refusal.UNVERIFIED_LOCAL_CONTROL
            or decision.task_shape is not TaskShape.DIRECT or decision.relation is not GoalRelation.NEW
            or decision.references or decision.request.context):
        return None
    action = verdict.proposal
    if action is None or len(action.arguments) != 1:
        return None
    value = action.arguments[0].value
    name = action.capability_id
    if name == "pc.set_volume":
        return f"Çıkış sesi: %{value}"
    if name == "pc.set_brightness":
        return f"Ekran parlaklığı: %{value}"
    if name in ("pc.open_app", "pc.close_app") and value in APPLICATIONS:
        return f"{value.title()} {'aç' if name == 'pc.open_app' else 'kapat'}"
    return None


def text_session(profile: ProfilePaths, started: float, *, hub, route=None,
                 allow_alternative=False, task_class=None, conversation_id=None) -> int:
    memory = Memory(profile)
    if conversation_id is not None:
        memory.require_conversation(conversation_id)
    profile.log_dir.mkdir(parents=True, exist_ok=True)
    session_id = uuid4().hex
    # The local OS user's actual profile and text adapter define ingress scope.
    origin = RequestOrigin(session_id, "local", profile.root.name, RequestSource.TEXT)
    scope = TrustedScope(origin.profile_id, origin.session_id, origin.owner_id)
    worker = WindowsWorker(WindowsDevice())
    catalog = worker.catalog
    attached_console = sys.stdin.isatty()
    pending_local = None
    with (profile.log_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        record(log, session_id, "application.started", "ok", started)
        print("JARVIS: Yazılı giriş açık. " + (
            "Model seçilmedi. Kesin saat, tarih ve ses komutları etkin." if route is None
            else f"Model denemesi: {route.provider_id}/{route.model_id}. "
                 + ("Cihaz değişikliklerinde önce hedefi ve değeri gösteririm." if attached_console
                    else "Yalnız doğrulanmış kesin komutlar ve salt okunur işlemler yürütülür.")),
              flush=True)
        if conversation_id is not None:
            print(f"JARVIS: Konuşma: {conversation_id}", flush=True)
        if allow_alternative:
            alternatives = hub.alternatives_for(route, task_class)
            names = ", ".join(f"{item.provider_id}/{item.model_id}" for item in alternatives)
            print(f"JARVIS: Ücretsiz alternatifler sırayla izinli: {names}. "
                  "İstek içeriği bu sağlayıcıya gönderilebilir; özel veri kullanma.", flush=True)
        try:
            for line in sys.stdin:
                received = perf_counter()
                entry = line.strip()
                if not entry:
                    continue
                prior, pending_local = pending_local, None
                # This is a one-use terminal control, not a natural-language classifier.
                if entry.partition(" ")[0] == _LOCAL_CONFIRM_COMMAND:
                    if (attached_console and prior is not None
                            and entry == f"{_LOCAL_CONFIRM_COMMAND} {prior[1]}"
                            and received <= prior[2]):
                        chosen = prior[0]
                        local = RequestOrigin(session_id, scope.owner_id, scope.profile_id,
                                              RequestSource.UI)
                        confirmed = local.create(uuid4().hex, datetime.now(timezone.utc),
                                                 ui=UIInput(chosen.capability_id))
                        memory.record_request(conversation_id, confirmed, origin=local)
                        record(log, session_id, "request.received", "ok", received, request=confirmed)
                        control = TrustedLocalControl(confirmed, chosen)
                        response, _ = report_core_verdict(log, control, catalog, scope, received,
                                                          workers=worker.registry)
                        print("JARVIS: " + response, flush=True)
                    else:
                        print("JARVIS: Geçerli cihaz onayı yok; ayar değişmedi.", flush=True)
                    continue
                # A new topic discards the pending device proposal without consuming the turn.
                # The existing local OS-user profile is the only input scope.
                # This label is not remote identity or permission verification.
                request = origin.create(
                    request_id=uuid4().hex, created_at=datetime.now(timezone.utc),
                    text=line.removesuffix("\n"),
                )
                if conversation_id is None:
                    conversation_id = memory.create_conversation(request.created_at)
                    print(f"JARVIS: Konuşma: {conversation_id}", flush=True)
                memory.record_request(conversation_id, request, origin=origin)
                # A context-free protocol command cannot consume a pending question.
                reflex_started = perf_counter()
                proposal = propose_reflex(request)
                if proposal is not None:
                    reflex_finished = perf_counter()
                    record(log, session_id, "request.received", "ok", received, request=request)
                    record(log, session_id, "reflex.matched", "ok", reflex_started,
                           finished=reflex_finished, request=request)
                    control = TrustedLocalControl(request, proposal)
                    response, _ = report_core_verdict(log, control, catalog, scope, received,
                                                      workers=worker.registry)
                    print("JARVIS: " + response, flush=True)
                    continue
                # Only answers that already existed when this turn was typed are observable.
                observed = observed_candidates(memory.context_data(
                    conversation_id, request)[0], request, conversation_id)
                origin = RequestOrigin(session_id, "local", profile.root.name,
                                       RequestSource.TEXT, observed.references())
                context = build_context(memory, conversation_id, request, origin=origin,
                                        candidates=observed)
                request = context.request
                record(log, request.session_id, "request.received",
                       "not_processed" if route is None else "ok", received, request=request)
                if route is None:
                    print(f"JARVIS: İstek alındı ({request.request_id}); henüz işlenemiyor.", flush=True)
                    continue
                try:
                    turn = asyncio.run(brain_decide(
                        hub, profile, context, catalog, route=route,
                        allow_alternative=allow_alternative,
                        on_event=lambda event: write_event(log, event)))
                except ProviderError as error:
                    record(log, session_id, "model.failed", "error", received,
                           request=request, error_code=error.problem.value)
                    wait = (f" Yaklaşık {error.retry_after} saniye sonra tekrar denenebilir."
                            if error.retry_after is not None else "")
                    print("JARVIS: Model yanıtı alınamadı (" + error.problem.value + ")." + wait, flush=True)
                except KeyboardInterrupt:
                    record(log, session_id, "model.cancelled", "cancelled", received, request=request)
                    raise
                except BrainContractError:
                    # One bounded repair already ran; guessing further is not a decision.
                    record(log, session_id, "brain.invalid", "not_processed", received,
                           request=request, error_code="contract_mismatch")
                    print("JARVIS: Kararı sözleşmeye uymadı; hiçbir eylem yapılmadı. "
                          "Soruyu daha açık yazar mısınız?", flush=True)
                else:
                    decision = turn.decision
                    record(log, session_id, "brain.decided", "ok", received, request=request)
                    pending = context.open_question
                    unresolved = False
                    if pending and decision.relation is GoalRelation.CONTINUE and decision.references:
                        unresolved = (len(decision.references) != 1 or
                                      decision.references[0] not in context.question_outputs)
                        if not unresolved and not decision.missing_fields:
                            memory.answer_question(conversation_id, pending.request_id,
                                                   answered_by=request.request_id)
                    if decision.references and not unresolved:
                        resolved = [context.resolve(ref).status.value for ref in decision.references]
                        print("JARVIS: Kaynak: " + ",".join(resolved), flush=True)
                    print(f"JARVIS: Karar: {decision.kind.value}; istem={turn.prompt_chars} karakter.", flush=True)
                    if unresolved or ("reference" in decision.missing_fields
                                      and context.requires_user_question()):
                        if pending is None:
                            memory.ask(conversation_id, request.request_id,
                                       reference_kind=observed.candidates[0].kind.value,
                                       asked_at=datetime.now(timezone.utc))
                            record(log, session_id, "reference.question", "waiting", received,
                                   request=request)
                        response = "Hangi önceki yanıtı kastediyorsun?"
                    elif decision.kind is DecisionKind.TASK:
                        response, verdict = report_core_verdict(log, decision, catalog, scope,
                                                               received, workers=worker.registry)
                        preview = local_control_preview(decision, verdict) if attached_console else None
                        if preview is not None:
                            token = secrets.token_hex(3)
                            pending_local = (verdict.proposal, token, perf_counter() + _LOCAL_CONFIRM_SECONDS)
                            print(f"JARVIS: {preview}. Uygulamak için {_LOCAL_CONFIRM_COMMAND} {token}.",
                                  flush=True)
                            response = preview + ". Henüz uygulanmadı."
                    else:
                        response = "Model yanıtı, işlem yürütülmedi: " + turn.reply_text
                    memory.record_reply(conversation_id, request.request_id, response,
                                        provider_id=turn.provider_id, model_id=turn.model_id,
                                        created_at=datetime.now(timezone.utc))
                    print("JARVIS: " + response, flush=True)
        except KeyboardInterrupt:
            record(log, session_id, "application.stopped", "cancelled", started)
            print("\nJARVIS: Kapatıldı.", flush=True)
            return 130
        except (OSError, ValueError, sqlite3.Error):
            # No raw exception text, paths, or user input in diagnostics.
            record(log, session_id, "application.failed", "error", started,
                   error_code="session_io_error")
            raise
        record(log, session_id, "application.stopped", "ok", started)
        print("JARVIS: Kapatıldı.", flush=True)
        return 0


def configure_free(profile: ProfilePaths, provider_id: str) -> int:
    # The provider does not expose a reliable free-plan check through this
    # inference API. A dedicated free account is a user-controlled condition.
    if not sys.stdin.isatty():
        print("JARVIS: Anahtar kurulumu yerel etkileşimli konsol gerektiriyor.", file=sys.stderr)
        return 1
    print(f"{provider_id}: Yalnız Free hesap anahtarını kullan. Hesap ücretli plana geçerse bu anahtarı kullanma.")
    if provider_id == "cloudflare":
        print("Cloudflare: Workers Free hesabı, AI Gateway ücretli kredi veya Paid plan kullanma. Yalnız bu hesaba bağlı Workers AI token.")
    if provider_id == "gemini":
        print("Gemini: Free Tier, faturalandırma bağlanmamış proje kullan. Ücretsiz içerik ürün geliştirmede kullanılabilir; özel veri gönderme.")
    if input("Hesabın Free ve ödeme yöntemi olmayan hesap olduğunu doğruluyor musun? (EVET): ").strip().casefold() != "evet":
        print("JARVIS: Anahtar kaydedilmedi.")
        return 1
    account = None
    if provider_id == "cloudflare":
        account = input("Cloudflare Workers Free Account ID (32 hex): ").strip().lower()
        if not valid_cloudflare_account(account):
            print("JARVIS: Account ID geçersiz.", file=sys.stderr)
            return 1
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            secret = getpass.getpass("API anahtarı (ekranda görünmez): ")
        except (getpass.GetPassWarning, EOFError, OSError):
            print("JARVIS: Güvenli anahtar girişi yapılamadı.", file=sys.stderr)
            return 1
    if not valid_bearer(secret):
        print("JARVIS: Anahtar biçimi geçersiz.", file=sys.stderr)
        return 1
    ProfileSecrets(profile).write(provider_id, secret if account is None else account + ":" + secret)
    print("JARVIS: Profil anahtarı şifreli kaydedildi. Gerçek erişim henüz doğrulanmadı.")
    return 0


def main() -> int:
    started = perf_counter()
    if sys.platform != "win32":
        print("JARVIS: Bu uygulama Windows gerektiriyor.", file=sys.stderr, flush=True)
        return 1
    hub = provider_hub()
    routes = hub.routes()
    parser = argparse.ArgumentParser(description="JARVIS — model denemesi")
    parser.add_argument("--provider", choices=sorted({route.provider_id for route in routes}))
    parser.add_argument("--model", choices=sorted({route.model_id for route in routes}))
    parser.add_argument("--task-class", choices=[item.value for item in ModelClass],
                        help="Geliştirme denemesi: güvenilir tipli model kullanım sınıfı; niyet çözmez.")
    parser.add_argument("--allow-free-alternative", action="store_true",
                        help="Kota veya geçici hata durumunda aynı isteğin katalogdaki ücretsiz "
                             "alternatiflere sırayla gönderilmesine izin ver. Özel veri kullanma.")
    parser.add_argument("--configure-free", choices=sorted({
        route.provider_id for route in routes if route.access is ModelAccess.FREE_REMOTE
    }), help="Free hesap anahtarını yerel profilde şifreli sakla.")
    parser.add_argument("--resume-conversation", help="Yerel konuşmayı kimliğiyle yeniden aç.")
    memory_action = parser.add_mutually_exclusive_group()
    memory_action.add_argument("--list-conversations", action="store_true", help="Yerel konuşma kimliklerini listele.")
    memory_action.add_argument("--show-conversation", metavar="ID", help="Seçilen yerel konuşmanın son 20 kaydını göster.")
    memory_action.add_argument("--set-preference", metavar="KEY",
                               help="Açık kişisel tercih anahtarını kaydet/düzelt; değeri stdin'den oku.")
    memory_action.add_argument("--list-preferences", action="store_true", help="Yerel kişisel tercihleri göster.")
    memory_action.add_argument("--delete-preference", metavar="KEY", help="Belirtilen yerel tercihi sil.")
    args = parser.parse_args()
    route = None
    if args.provider is not None or args.model is not None:
        route = next((item for item in routes if item.provider_id == args.provider
                      and item.model_id == args.model), None)
        if route is None:
            parser.error("Geçerli --provider ve --model çifti gerekli.")
    task_class = ModelClass(args.task_class) if args.task_class is not None else None
    if task_class is not None:
        try:
            route = hub.route_for(task_class, provider_id=args.provider, model_id=args.model)
        except ProviderError:
            parser.error("Görev sınıfı için uygun model yok.")
    managing_memory = (args.list_conversations or args.show_conversation is not None
                       or args.set_preference is not None or args.list_preferences
                       or args.delete_preference is not None)
    if managing_memory and (args.resume_conversation is not None or route is not None
                            or args.configure_free is not None or args.allow_free_alternative):
        parser.error("Yerel hafıza yönetimi ayrı işlemdir.")
    if args.configure_free is not None and (route is not None or args.allow_free_alternative
                                            or args.resume_conversation is not None):
        parser.error("Anahtar kurulumu ve model denemesi ayrı işlemlerdir.")
    if args.allow_free_alternative and (route is None or not hub.alternatives_for(route, task_class)):
        parser.error("Seçilen model için doğrulanmış ücretsiz alternatif yok.")
    try:
        profile = development_profile()
    except (RuntimeError, ValueError):
        print("JARVIS: Yerel profil yolu geçersiz.", file=sys.stderr, flush=True)
        return 1
    try:
        with profile_owner(profile):
            if args.configure_free is not None:
                return configure_free(profile, args.configure_free)
            if managing_memory:
                memory = Memory(profile)
                if args.list_conversations:
                    for conversation_id in memory.conversations():
                        print(conversation_id)
                elif args.show_conversation is not None:
                    for turn in memory.history(args.show_conversation):
                        print(json.dumps({
                            "request_id": turn.request.request_id,
                            "session_id": turn.request.session_id,
                            "source": turn.request.source.value,
                            "created_at": turn.request.created_at.isoformat(),
                            "text": turn.request.text,
                            "ui_action": None if turn.request.ui is None else turn.request.ui.action_id,
                            "reply": turn.reply,
                            "reply_provider": turn.reply_provider,
                            "reply_model": turn.reply_model,
                            "reply_at": None if turn.reply_at is None else turn.reply_at.isoformat(),
                        }, ensure_ascii=False))
                elif args.set_preference is not None:
                    # Explicit local management only. Value is not a command-line argument,
                    # provider message, log entry, or permission change.
                    value = sys.stdin.readline().removesuffix("\n")
                    entry = memory.set_preference(args.set_preference, value, updated_at=datetime.now(timezone.utc))
                    print(f"JARVIS: Tercih kaydedildi. Sürüm: {entry.version}")
                elif args.list_preferences:
                    for entry in memory.preferences():
                        print(json.dumps({"key": entry.key, "value": entry.value,
                                          "version": entry.version, "updated_at": entry.updated_at.isoformat()},
                                         ensure_ascii=False))
                elif args.delete_preference is not None:
                    if not memory.delete_preference(args.delete_preference):
                        print("JARVIS: Tercih bulunamadı.", file=sys.stderr)
                        return 1
                    print("JARVIS: Tercih silindi.")
                return 0
            return text_session(profile, started, hub=hub, route=route,
                                allow_alternative=args.allow_free_alternative, task_class=task_class,
                                conversation_id=args.resume_conversation)
    except ProfileInUse:
        print("JARVIS: Bu profil zaten açık.", file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, CredentialError, EOFError, sqlite3.Error):
        print("JARVIS: Profil, giriş veya tanılama erişimi başarısız.", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
