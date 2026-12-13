"""Single Windows entry point for the initial text-input slice."""

import argparse
import asyncio
import errno
import getpass
import json
import os
import sqlite3
import sys
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from .paths import ProfilePaths, development_profile
from .memory import HistoryTurn, Memory
from .brain import MAX_HISTORY, BrainContractError, decide as brain_decide, task_preview
from .candidates import Candidate, CandidateKind, CandidateSnapshot
from .catalog import Catalog
from .capability import CapabilityHub
from .context import build_context
from .core_goals import (CONTROL_REFERENCES, BrainFeedback, GoalCore, GoalResolution,
                         GoalStorageError, describe_resolution)
from .decision import DecisionKind, GoalRelation
from .core import Refused, TrustedScope, describe as core_describe
from .permission import apply as permission_apply
from .credentials import CredentialError, ProfileSecrets
from .provider import ModelAccess, ModelClass, ProviderError
from .provider_catalog import provider_hub
from .provider_http import valid_bearer, valid_cloudflare_account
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


def record(log, session_id, event, status, started, *, request=None, error_code=None, goal=None):
    work = {} if goal is None else {"goal": goal.identity, "plan_version": goal.plan_version}
    trace = Correlation(session_id) if request is None else Correlation.from_request(request, **work)
    entry = RuntimeEvent(
        correlation=trace, component="application", event=event,
        timestamp=datetime.now(timezone.utc),
        duration_ms=round((perf_counter() - started) * 1000, 3),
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


def text_session(profile: ProfilePaths, started: float, *, hub, route=None,
                 allow_alternative=False, task_class=None, conversation_id=None) -> int:
    memory = Memory(profile)
    goal_core = GoalCore(profile)
    catalog = Catalog(CapabilityHub())
    if conversation_id is not None:
        memory.require_conversation(conversation_id)
    profile.log_dir.mkdir(parents=True, exist_ok=True)
    session_id = uuid4().hex
    # The local OS user's actual profile and text adapter define ingress scope.
    origin = RequestOrigin(session_id, "local", profile.root.name, RequestSource.TEXT)
    with (profile.log_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        record(log, session_id, "application.started", "ok", started)
        print("JARVIS: Yazılı giriş açık. " + (
            "Model seçilmedi; anlama ve görev yürütme henüz bağlı değil." if route is None
            else f"Model denemesi: {route.provider_id}/{route.model_id}; görev yürütme bağlı değil."), flush=True)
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
                if not line.strip():
                    continue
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
                # Only answers that already existed when this turn was typed are observable.
                observed = observed_candidates(memory.context_data(
                    conversation_id, request)[0], request, conversation_id)
                cards, more, questions, goal_store_failed = (), False, (), False
                if route is not None:
                    try:
                        # Core may have committed a long goal before Memory closed its
                        # source question. Reconcile that exact original answer before
                        # the model sees the question again, even on an unrelated turn.
                        pending = memory.open_question(conversation_id)
                        while pending is not None:
                            committed = goal_core.committed_source_answer(
                                conversation_id, pending.request_id, request, origin=origin)
                            if committed is None:
                                break
                            memory.answer_question(conversation_id, pending.request_id,
                                                   answered_by=committed.source_answered_by)
                            pending = memory.open_question(conversation_id)
                        cards, more = goal_core.relevant_cards(conversation_id, request, origin=origin)
                        questions = goal_core.questions(conversation_id, request, origin=origin)
                    except GoalStorageError:
                        cards, more, questions, goal_store_failed = (), False, (), True
                origin = RequestOrigin(session_id, "local", profile.root.name,
                                       RequestSource.TEXT, observed.references() +
                                       tuple(card.reference for card in cards) +
                                       tuple(q.reference for q in questions))
                context = build_context(memory, conversation_id, request, origin=origin,
                                        candidates=observed, goal_cards=cards,
                                        goal_questions=questions, more_goal_cards=more)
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
                    print(f"JARVIS: Karar: {decision.kind.value}; istem={turn.prompt_chars} karakter.", flush=True)
                    source_answer = (context.open_question is not None and
                                     decision.relation is GoalRelation.CONTINUE and
                                     bool(decision.references) and not any(
                                         ref.kind in CONTROL_REFERENCES for ref in decision.references))
                    source_valid = (not source_answer or
                                    (len(decision.references) == 1 and
                                     decision.references[0] in context.question_outputs))
                    try:
                        if goal_store_failed and decision.kind is DecisionKind.TASK:
                            raise GoalStorageError("goal store unavailable")
                        goal_resolution = goal_core.resolve(decision, conversation_id, origin=origin,
                                                           cards=context.goal_cards,
                                                           source_selection_valid=source_valid,
                                                           source_question_id=(context.open_question.request_id
                                                                               if source_answer else None))
                    except GoalStorageError:
                        goal_resolution = GoalResolution(feedback=BrainFeedback(
                            request.request_id, "goal_store_unavailable", ("goal",)))
                    if goal_resolution.handled:
                        if (goal_resolution.state is not None and source_answer and source_valid
                                and not decision.missing_fields):
                            memory.answer_question(conversation_id, context.open_question.request_id,
                                                   answered_by=(goal_resolution.source_answered_by or request.request_id))
                        response = describe_resolution(goal_resolution)
                        record(log, session_id, "goal.resolved", "waiting" if goal_resolution.feedback else "ok",
                               received, request=request, goal=goal_resolution.state,
                               error_code=None if goal_resolution.feedback is None else
                               "goal." + goal_resolution.feedback.reason)
                    else:
                        pending = context.open_question
                        unresolved = False
                        if (pending and decision.relation is GoalRelation.CONTINUE and decision.references
                                and not any(ref.kind in CONTROL_REFERENCES for ref in decision.references)):
                            unresolved = (len(decision.references) != 1 or
                                          decision.references[0] not in context.question_outputs)
                            if not unresolved and not decision.missing_fields:
                                memory.answer_question(conversation_id, pending.request_id,
                                                       answered_by=request.request_id)
                        source_refs = tuple(ref for ref in decision.references if ref.kind not in CONTROL_REFERENCES)
                        if source_refs and not unresolved:
                            resolved = [context.resolve(ref).status.value for ref in source_refs]
                            print("JARVIS: Kaynak: " + ",".join(resolved), flush=True)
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
                            verdict = permission_apply(decision, catalog,
                                                       TrustedScope(profile.root.name, session_id))
                            record(log, session_id, "core.verdict", "ok", received,
                                   request=request, error_code=core_reason(verdict))
                            # This entry point has no execution receipt. A proposal is not a result.
                            if decision.missing_fields:
                                fields = ", ".join(decision.missing_fields)
                                response = f"Yürütülmedi. Şu bilgiyi netleştirir misin? {fields}"
                            else:
                                response = core_describe(verdict) + " " + task_preview(decision)
                        else:
                            # Preserve the same provenance in the transcript and subsequent context.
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
