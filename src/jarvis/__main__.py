"""Single Windows entry point for the initial text-input slice."""

import argparse
import asyncio
import errno
import getpass
import json
import sqlite3
import sys
import warnings
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from dataclasses import replace
from functools import partial
from pathlib import Path
from time import perf_counter, sleep
from uuid import uuid4

from .analysis_worker import WEIGHTED_ANALYSIS, AnalysisWorker, render_analysis, with_weighted_analysis
from .browser_session import (
    BROWSER_CAPABILITY_IDS, BROWSER_CHECK, BROWSER_FORM_DRAFT, BROWSER_GUARDED_IDS, BROWSER_LINK, BROWSER_READ_LINK,
    BROWSER_RESEARCH_SOURCES, BROWSER_SEARCH, BROWSER_SEARCH_RESULT, BROWSER_TAB_READ,
    BrowserWorker, YOUTUBE_EFFECT_IDS, YOUTUBE_IDENTIFY, YOUTUBE_MEDIA, YOUTUBE_OPEN, YOUTUBE_SEARCH,
    render_public_search, with_browser_check,
)
from .research_meaning import propose_meaning
from .research_sources import render_sources
from .youtube import canonical_video_url
from .paths import ProfilePaths, development_profile
from .memory import HistoryTurn, Memory
from .brain import BrainContractError, decide as brain_decide, recall_allowed, task_preview
from .datapolicy import contains_secret
from .context import MAX_HISTORY, build_context, with_recall
from .document_session import (
    attached_text_context, present_attached_text, present_csv_save, present_document_export, present_document_transfer, present_selected_document,
    present_file_move, present_document_draft,
)
from .capability import EffectKind, ValueKind
from .core import Authorization, Instruction, Mismatch, Receipt, Refusal, Refused, TrustedScope, describe as core_describe
from .core_goals import (
    CONTROL_REFERENCES, TERMINAL, BrainFeedback, GoalConflict, GoalCore, GoalResolution, GoalState, GoalStorageError,
    describe_resolution,
)
from .decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from .plan_model import PlanUnavailable, propose_plan
from .planning import PlanProposal, PlanStep, StepInput
from .resource_probe import WindowsResourceProbe
from .scheduler import SchedulerSession
from .desktop_session import (DesktopAttachedText, DesktopCalculatorRead, DesktopCsvSave, DesktopDocumentExport, DesktopNewText, DesktopSavedNotepad, DesktopDocumentRead,
                              DesktopFileMove, DesktopTargetControl, DesktopWindowReturn, DesktopDocumentDraft, FIND_VISIBLE_TEXT)
from .windows_device import WindowsDevice
from .windows_worker import (CALCULATOR_DOCUMENT_SCOPE, FOREGROUND_FORM, FOREGROUND_INVOKE, FOREGROUND_SELECT, FOREGROUND_WRITE,
                             FORM_PREVIEW, MENU_EXPAND, MENU_PREVIEW,
                             INVOKE_CALCULATOR_DIGIT, OPEN_SAVED_NOTEPAD, READ_CALCULATOR_RESULT, SAVE_NEW_TEXT, SWITCH_FOCUS_REQUIRED,
                             VERIFY_CALCULATOR_DISPLAY, VERIFY_TEXT_FILE, WINDOW_ACTIVATE, WindowsWorker)
from .worker import describe as step_describe, execute
from .permission import apply as permission_apply
from .credentials import CredentialError, ProfileSecrets
from .llama_cpp_adapter import LlamaCppAdapter, select_local_model
from .provider import ModelAccess, ModelClass, ProviderError, ProviderHub, ProviderProblem
from .provider_catalog import provider_hub
from .provider_http import valid_bearer, valid_cloudflare_account
from .reflex import propose_reflex
from .request import ContextReference, RequestOrigin, RequestSource, UIInput
from .voice_input import (
    FinalSpeech, VoiceInputError, microphone_finals, request_from_final,
)
from .voice_output import VoiceOutput
from .runtime import Correlation, EventStatus, GoalLifecycle, RuntimeEvent, RuntimeProblem


_WINDOWS_WAIT_NOTICE_SECONDS = 0.5
# This is the measured stage-06 route; an untested fallback cannot enable effects.
_WINDOWS_DIRECT_ENGINE = ("gemini", "gemini-3.5-flash-lite")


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


def record(log, session_id, event, status, started, *, request=None, error_code=None, finished=None, goal=None):
    end = perf_counter() if finished is None else finished
    work = {} if goal is None else {'goal': goal.identity, 'plan_version': goal.plan_version}
    trace = Correlation(session_id) if request is None else Correlation.from_request(request, **work)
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


def core_reason(verdict) -> str:
    """Stable event code only: no argument values, no user text."""
    if isinstance(verdict, Refused):
        return "core.refused." + verdict.reason.value
    if hasattr(verdict, "risk"):
        return "core.authorized"
    return "core.pending_confirmation"


async def run_windows_step(verdict, workers, verifiers, scope, *, direct=None, request_only=False,
                           can_apply=None, level_card=None):
    # This timer only presents progress. It neither retries nor changes the effect.
    timer = asyncio.get_running_loop().call_later(
        _WINDOWS_WAIT_NOTICE_SECONDS,
        lambda: print("JARVIS: Windows yanıtını bekliyorum.", flush=True))
    started = perf_counter()
    try:
        if direct is None:
            if verdict.capability.effect_kind is not EffectKind.READ_ONLY:
                raise GoalConflict("effect_intent_required")
            step = await execute(verdict, workers, scope, verifiers=verifiers)
            return step, started, perf_counter(), None
        core, conversation_id, origin = direct
        bound = core.begin_direct(verdict, conversation_id, origin=origin, request_only=request_only,
                                  level_card=level_card)
        def admit(target):
            return ((can_apply is None or can_apply())
                    and core.admit_direct(bound, conversation_id, target)
                    and (can_apply is None or can_apply()))

        step = await execute(bound, workers, scope, verifiers=verifiers,
                             revalidate_plan=lambda auth: core.direct_current(auth, conversation_id),
                             admit_local=admit)
        state = core.finish_direct(bound, conversation_id, step)
        return step, started, perf_counter(), state
    finally:
        timer.cancel()


def report_core_verdict(log, decision, catalog, scope, received, *, workers, verifiers, instruction=None,
                        on_working=None, direct=None, can_apply=None, request_only=False, level_card=None, on_problem=None):
    verdict = permission_apply(decision, catalog, scope, instruction=instruction)
    record(log, decision.request.session_id, "core.verdict", "ok", received,
           request=decision.request, error_code=core_reason(verdict))
    receipt = state = None
    if not isinstance(verdict, Authorization):
        response = core_describe(verdict)
    else:
        waiting_started = perf_counter()
        try:
            if on_working is not None:
                on_working(True)
            step, started, finished, state = asyncio.run(run_windows_step(
                verdict, workers, verifiers, scope, direct=direct, request_only=request_only or isinstance(decision, Instruction),
                can_apply=can_apply, level_card=level_card))
        except KeyboardInterrupt:
            record(log, decision.request.session_id, "worker.cancelled", "cancelled",
                   waiting_started, request=decision.request)
            print("JARVIS: Bekleme durdu. Windows işleminin sonucu doğrulanmadı.", flush=True)
            raise
        finally:
            if on_working is not None:
                on_working(False)
        if isinstance(step, Receipt) and (state is None or state.lifecycle is GoalLifecycle.SUCCEEDED):
            receipt = step
        if on_problem is not None and isinstance(step, Mismatch) and step.result is not None:
            if step.result.problem is not None:
                on_problem(step.result.problem.code)
        record(log, decision.request.session_id, "worker.result", "ok" if receipt else "error",
               started, finished=finished, request=decision.request,
               error_code=None if receipt else "worker.unverified")
        if (isinstance(step, Mismatch) and step.result is not None and step.result.problem is not None
              and step.result.problem.code == SWITCH_FOCUS_REQUIRED):
            response = "Windows pencereyi öne almadı. Jarvis'i öne getirip geçişi oradan başlat."
        elif state is not None and state.lifecycle is GoalLifecycle.UNKNOWN:
            response = "Sonuç kabul edilmedi: etki belirsiz. İşlem tekrarlanmadı."
        elif receipt is not None and verdict.capability.capability_id == SAVE_NEW_TEXT:
            response = "Yeni metin dosyas\u0131 kaydedildi ve do\u011fruland\u0131."
        elif state is not None and isinstance(state.result_value, ContextReference):
            response = direct[0].delivery(state, workers=workers)
        elif state is not None and isinstance(step, Receipt) and receipt is None:
            response = "Sonuç kabul edilmedi: geçerli bir işlem kaydı yok."
        else:
            response = step_describe(step)
    if isinstance(verdict, Refused) and verdict.reason is Refusal.MISSING_DATA:
        response = response.rstrip(".") + ". Netleştirir misin?"
    elif not isinstance(verdict, Authorization) and isinstance(decision, BrainDecision):
        preview = task_preview(decision)
        if preview:
            response += " " + preview
    return response, receipt, state


def spoken_response(response, receipt):
    """Use observed values to speak normally while retaining the terminal receipt."""
    if receipt is None:
        return response
    capability = receipt.authorization.capability.capability_id
    if capability == "clock.read":
        observed = time.fromisoformat(receipt.observed)
        return f"Saat {observed.hour} {observed.minute:02d}."
    if capability == "date.read":
        observed = date.fromisoformat(receipt.observed)
        months = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
                  "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
        return f"Bugün {observed.day} {months[observed.month - 1]} {observed.year}."
    if capability in ("pc.set_volume", "pc.set_brightness"):
        subject = "Ses" if capability == "pc.set_volume" else "Ekran parlaklığı"
        return f"{subject} yüzde {receipt.observed}."
    if capability in ("pc.open_app", "pc.close_app"):
        app = receipt.authorization.proposal.arguments[0].value.capitalize()
        return f"{app} {'açık' if receipt.observed else 'kapalı'}."
    return "İşlem tamamlandı."


def control_proposal(capability_id, value):
    """Translate explicit CLI fields using the registered Windows schema, never stdin text."""
    capability = WindowsWorker.typed_catalog.hub.get(capability_id)
    if capability_id in (FOREGROUND_WRITE, FOREGROUND_FORM, FOREGROUND_INVOKE,
                         SAVE_NEW_TEXT, VERIFY_TEXT_FILE, VERIFY_CALCULATOR_DISPLAY, INVOKE_CALCULATOR_DIGIT):
        # Input text stays out of the process command line and the model path.
        fields = [Argument(capability.arguments[0].name, value)]
        for spec in capability.arguments[1:]:
            text = sys.stdin.readline(514).removesuffix("\n").removesuffix("\r")
            if not 1 <= len(text) <= 512 or not text.isprintable():
                raise ValueError("one printable input line per field required")
            fields.append(Argument(spec.name, text))
        return ActionProposal(capability_id, tuple(fields))
    if len(capability.arguments) != 1:
        raise ValueError("control requires one argument")
    spec = capability.arguments[0]
    if spec.kind is ValueKind.INTEGER:
        if not (value.isascii() and value.isdecimal() and len(value) <= 3):
            raise ValueError("invalid integer")
        value = int(value)
    elif spec.kind is not ValueKind.TEXT:
        raise ValueError("unsupported control argument")
    return ActionProposal(capability_id, (Argument(spec.name, value),))


def run_local_control(profile, started, proposal):
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.UI)
    request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                            ui=UIInput(proposal.capability_id))
    scope = TrustedScope(origin.profile_id, origin.session_id, origin.owner_id, request.request_id)
    worker = WindowsWorker(WindowsDevice())
    core = GoalCore(profile)
    core.recover_after_process_exit()
    profile.log_dir.mkdir(parents=True, exist_ok=True)
    with (profile.log_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        record(log, origin.session_id, "application.started", "ok", started)
        record(log, origin.session_id, "request.received", "ok", started, request=request)
        try:
            response, receipt, recorded = report_core_verdict(
                log, Instruction(request, proposal), worker.typed_catalog, scope, started,
                workers=worker.registry, verifiers=worker.verifiers,
                direct=(core, request.request_id, origin),
            )
        except KeyboardInterrupt:
            record(log, origin.session_id, "application.stopped", "cancelled", started)
            raise
        print("JARVIS: " + response, flush=True)
        if recorded is not None:
            core.presented(recorded)
        record(log, origin.session_id, "application.stopped", "ok" if receipt else "error", started,
               error_code=None if receipt else "control.unverified")
    return 0 if receipt else 1


def background_history(core, conversation_id, history):
    """Read-only projection: Core still owns execution, results and delivery."""
    turns = {turn.request.request_id: turn for turn in history}
    results = {}
    for state in core.presented_plan_results(conversation_id, turns):
        request_id = state.last_request_id or state.original_request_id
        message = describe_resolution(GoalResolution(state=state))
        if not (turns[request_id].reply or "").startswith(message):
            results.setdefault(request_id, []).append(message)
    return {request_id: tuple(messages) for request_id, messages in results.items()}


def desktop_history(history, pending_results, delivered=None):
    # A foreground reply may be in Memory before the first render. Let the
    # pending Core delivery recheck its output and own that one display.
    # An asynchronous plan's earlier preview is a distinct message.
    pending_replies = {
        state.last_request_id or state.original_request_id: (state.task_shape, message)
        for state, message in pending_results
    }

    def displayed_turn(turn):
        pending = pending_replies.get(turn.request.request_id)
        if pending and (pending[0] is TaskShape.DIRECT or pending[1] == turn.reply):
            return HistoryTurn(turn.request)
        results = () if delivered is None else delivered.get(turn.request.request_id, ())
        if not results:
            return turn
        text = "\n".join(part for part in (turn.reply, *results) if part)
        return replace(turn, reply=text, reply_at=turn.reply_at or turn.request.created_at)
    return tuple(displayed_turn(turn) for turn in history)


def text_session(profile: ProfilePaths, started: float, *, hub, route=None,
                 allow_alternative=False, task_class=None, conversation_id=None,
                 voice_model_dir=None, microphone=None, speech_model_dir=None, speaker=None,
                 allow_remote_recall=False, desktop=None, catalog=None, workers=None, verifiers=None,
                 allow_direct_model=False) -> int:
    memory = Memory(profile)
    goal_core = GoalCore(profile)
    local_only = route is not None and route.access is ModelAccess.LOCAL
    if conversation_id is not None:
        if route is None:
            memory.require_conversation(conversation_id)
        elif not memory.prepare_model_conversation(conversation_id, local_only=local_only):
            notice = "Bu konuşma yalnız yerel modelle açılabilir; --local-only kullan."
            print("JARVIS: " + notice, flush=True)
            if desktop is not None:
                desktop.notice(notice)
            return 1
    profile.log_dir.mkdir(parents=True, exist_ok=True)
    session_id = uuid4().hex
    # The local OS user's actual profile and text adapter define ingress scope.
    source = RequestSource.VOICE if voice_model_dir is not None else RequestSource.TEXT
    text_origin = RequestOrigin(session_id, "local", profile.root.name, RequestSource.TEXT)
    voice_origin = RequestOrigin(session_id, "local", profile.root.name, RequestSource.VOICE)
    ui_origin = replace(text_origin, source=RequestSource.UI)
    origin = voice_origin if source is RequestSource.VOICE else text_origin
    scope = TrustedScope(origin.profile_id, origin.session_id, origin.owner_id)
    worker = WindowsWorker(WindowsDevice())
    desktop_brain_catalog = (with_weighted_analysis(with_browser_check(
        worker.desktop_brain_catalog,
        confirm_youtube_effect=lambda url, operation, **details:
            desktop.confirm_youtube_effect(url, operation, **details)))
                             if desktop is not None and catalog is None else None)
    catalog = worker.catalog if catalog is None else catalog
    registered_workers = worker.registry if workers is None else workers
    registered_verifiers = (worker.verifiers if workers is None else {}) if verifiers is None else verifiers
    browser_worker = None
    if desktop_brain_catalog is not None and workers is None and verifiers is None:
        browser_worker = BrowserWorker()
        analysis_worker = AnalysisWorker()
        registered_workers = {**registered_workers, **dict.fromkeys(BROWSER_CAPABILITY_IDS, browser_worker),
                              WEIGHTED_ANALYSIS.capability_id: analysis_worker}
        registered_verifiers = {**registered_verifiers, **dict.fromkeys(BROWSER_CAPABILITY_IDS, browser_worker.verify),
                                WEIGHTED_ANALYSIS.capability_id: analysis_worker.verify}
    interactive = desktop is None and source is RequestSource.TEXT and sys.stdin is not None and sys.stdin.isatty()
    output = None
    if speech_model_dir is not None:
        def output_error():
            message = "Ses çıkışı kullanılamıyor. Yanıtlar ekranda devam edecek."
            if desktop is not None:
                desktop.notice(message)
            print("JARVIS: " + message, file=sys.stderr, flush=True)
        output = VoiceOutput.open(speech_model_dir, speaker, on_error=output_error)

    model_response_prefix = "Model yanıtı, işlem yürütülmedi: "

    def publish(request, response, receipt=None, *, turn=None, speak=True, model_text=False):
        original = None if turn is None or not model_text else turn.original_reply
        if original is not None:
            original = replace(original, text=model_response_prefix + original.text)
        memory.record_reply(conversation_id, request.request_id, response,
                            provider_id=None if turn is None else turn.provider_id,
                            model_id=None if turn is None else turn.model_id,
                            memory_sources=turn.memory_sources if turn is not None and model_text else (),
                            original=original,
                            created_at=datetime.now(timezone.utc))
        print("JARVIS: " + response, flush=True)
        if desktop is not None:
            desktop.reply(response, spoken_response(response, receipt) if speak else None)
        elif output is not None and speak:
            output.speak(spoken_response(response, receipt))

    def request_status(message):
        print("JARVIS: " + message, flush=True)
        if desktop is not None:
            desktop.request_status(message)

    def acknowledge(state):
        if desktop is None:
            goal_core.presented(state)
        else:
            desktop.after_render(lambda: goal_core.presented(state))

    def present_browser_effect(message, state):
        desktop.reply(message, None)
        if state is not None:
            acknowledge(state)

    def publish_direct(log, request, proposal, direct_catalog, request_origin, received, *, speak=True,
                       can_apply=None, success=None):
        direct = (None if direct_catalog.hub.get(proposal.capability_id).effect_kind is EffectKind.READ_ONLY
                  else (goal_core, conversation_id, request_origin))
        response, receipt, recorded = report_core_verdict(
            log, Instruction(request, proposal), direct_catalog, scope, received,
            workers=worker.registry, verifiers=worker.verifiers, on_working=on_working,
            direct=direct, can_apply=can_apply)
        publish(request, success if receipt is not None and success is not None else response,
                receipt, speak=speak)
        if recorded is not None:
            acknowledge(recorded)
        return receipt

    def transfer_calculator_result(decision, receipt, goal_origin):
        if receipt is None:
            request_status("Hesap Makinesi sonucu do\u011frulanamad\u0131. Dosya olu\u015fturulmad\u0131.")
            return
        path = desktop.choose_document_path()
        if path is None:
            request_status("Dosya se\u00e7ilmedi. Kaydetme iptal edildi.")
            return

        request = decision.request
        try:
            resolution = goal_core.resolve(replace(decision, task_shape=TaskShape.LONG, action=None),
                                           conversation_id, origin=goal_origin, cards=())
            state = resolution.state
            if state is not None and state.lifecycle not in TERMINAL:
                # The plan contains only a random text token, never the local display.
                token = uuid4().hex
                values = (Argument("path", path), Argument("text", token))
                save = PlanStep(uuid4().hex, ActionProposal(SAVE_NEW_TEXT, values),
                                "Yeni metin dosyas\u0131", "Dosya do\u011fruland\u0131")
                opening = PlanStep(uuid4().hex, ActionProposal(OPEN_SAVED_NOTEPAD, values),
                                   "Not Defteri", "Do\u011fru dosya sekmesi",
                                   dependencies=(save.step_id,), inputs=(StepInput("saved_identity", save.step_id),))
                proposal = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                                        steps=(save, opening))
                state = goal_core.install_plan(proposal, request, conversation_id,
                                               origin=goal_origin, catalog=execution_catalog)
                ticket = desktop.track_document_transfer()

                offer_recheck = partial(
                    present_document_transfer, desktop=desktop, path=path, text=receipt.observed,
                    save_id=save.step_id, open_id=opening.step_id, ticket=ticket)

                if plans.submit_document(state, request, conversation_id, origin=goal_origin,
                                         approved_path=path, approved_text=receipt.observed, document_token=token,
                                         on_terminal=offer_recheck):
                    request_status("Kaydetme ve a\u00e7ma ba\u015flat\u0131ld\u0131. Not Defteri a\u00e7\u0131ld\u0131\u011f\u0131nda "
                                   "se\u00e7ili sekmenin \u00fczerinde imleci tut.")
                    return
        except (GoalConflict, GoalStorageError, ValueError):
            pass
        request_status("Dosya i\u015flemi ba\u015flat\u0131lamad\u0131.")

    def report_selected_read(received, decision, action_catalog, local_scope, *, instruction=None):
        problems = []
        _, receipt, _ = report_core_verdict(
            log, decision, action_catalog, local_scope, received, instruction=instruction,
            workers=worker.registry, verifiers=worker.verifiers, on_working=on_working, on_problem=problems.append)
        return receipt, problems[0] if problems else None

    def show_notice(message, state=None):
        print("JARVIS: " + message, flush=True)
        if desktop is not None:
            if state is None:
                desktop.notice(message)
            else:
                desktop.result(message)
        if state is not None:
            acknowledge(state)

    def plan_notice(result):
        if isinstance(result, GoalState):
            show_notice(goal_core.delivery(result, workers=registered_workers), result)
        else:
            show_notice(result)

    execution_catalog = worker.desktop_plan_catalog if desktop_brain_catalog is not None else catalog
    plans = SchedulerSession(goal_core, catalog=execution_catalog, workers=registered_workers,
                             verifiers=registered_verifiers, report=plan_notice,
                             resource_probe=WindowsResourceProbe())
    if isinstance(hub, ProviderHub) and any(isinstance(item.adapter, LlamaCppAdapter) for item in hub.bindings):
        hub = replace(hub, bindings=tuple(
            replace(item, adapter=item.adapter.with_admission(plans.acquire_model_load))
            if isinstance(item.adapter, LlamaCppAdapter) else item for item in hub.bindings))
    on_working = None if desktop is None else desktop.working
    pending = goal_core.pending_results(conversation_id)
    # Core keeps its goal and receipt, but forgotten turns cannot receive a plan result.
    if conversation_id is None:
        visible_pending = tuple(state for state in pending if
                                desktop is None and state.task_shape is TaskShape.DIRECT)
    else:
        surviving_requests = memory.existing_turn_ids(conversation_id, tuple(
            state.last_request_id or state.original_request_id for state in pending
            if state.task_shape is not TaskShape.DIRECT))
        visible_pending = tuple(state for state in pending if state.task_shape is TaskShape.DIRECT
                                or (state.last_request_id or state.original_request_id) in surviving_requests)
    pending_results = tuple((state, goal_core.delivery(state, workers=registered_workers))
                            for state in visible_pending)
    if desktop is not None:
        history = () if conversation_id is None else memory.history(conversation_id)
        delivered = background_history(goal_core, conversation_id, history) if history else {}
        desktop.configure(text_origin, voice_origin, output, voice_model_dir, microphone,
                          desktop_history(history, pending_results, delivered), plans.set_capture_active)
        requests = desktop.requests()
    elif source is RequestSource.VOICE:
        requests = microphone_finals(origin, voice_model_dir, microphone, output=output)
    else:
        requests = (origin.create(uuid4().hex, datetime.now(timezone.utc), text=line.removesuffix("\n"))
                    for line in sys.stdin if line.strip())
    with (profile.log_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        record(log, session_id, "application.started", "ok", started)
        print(("JARVIS: Sesli giriş açık. " if source is RequestSource.VOICE else "JARVIS: Yazılı giriş açık. ") + (
            "Model seçilmedi. Kesin saat, tarih ve ses komutları etkin." if route is None
            else f"Model denemesi: {route.provider_id}/{route.model_id}. "
                 "Yalnız doğrulanabilen yerel işlemler yürütülür."), flush=True)
        if conversation_id is not None:
            print(f"JARVIS: Konuşma: {conversation_id}", flush=True)
        if route is not None:
            if route.access is ModelAccess.LOCAL:
                privacy_notice = ("Yerel model oturumu; model isteği uzak sağlayıcıya aktarılmaz. "
                                  "Bu konuşma yalnız yerel modelle tekrar açılabilir.")
            else:
                privacy_notice = (f"İstek ve etkin konuşma bağlamı {route.provider_id} sağlayıcısına "
                                  "gönderilebilir. Özel veri için --local-only ile ayrı oturum aç.")
                if conversation_id is not None:
                    privacy_notice += " Açılan konuşmanın hedef bağlamı da modele gidebilir."
                if allow_remote_recall:
                    privacy_notice += " Geniş kayıtlı hafıza paylaşımına izin verdin."
            print("JARVIS: " + privacy_notice, flush=True)
            if desktop is not None:
                desktop.notice(privacy_notice)
        if allow_alternative:
            alternatives = hub.alternatives_for(route, task_class)
            names = ", ".join(f"{item.provider_id}/{item.model_id}" for item in alternatives)
            notice = (f"Ücretsiz alternatifler sırayla izinli: {names}. "
                      "İstek içeriği bu sağlayıcıya gönderilebilir; özel veri kullanma.")
            print("JARVIS: " + notice, flush=True)
            if desktop is not None:
                desktop.notice(notice)
        try:
            for pending_result, message in pending_results:
                show_notice(message, pending_result)
            del pending_results
            for item in requests:
                received = perf_counter()
                attached = desktop is not None and type(item) is DesktopAttachedText
                captured = type(item) is FinalSpeech and voice_model_dir is not None
                desktop_control = desktop is not None and type(item) in (
                    DesktopCalculatorRead, DesktopNewText, DesktopSavedNotepad,
                    DesktopDocumentRead, DesktopCsvSave, DesktopDocumentExport, DesktopFileMove, DesktopTargetControl,
                    DesktopWindowReturn, DesktopDocumentDraft)
                if desktop_control and type(item) is DesktopTargetControl and item.target is None:
                    try:
                        operation = item.request.ui.action_id
                        selecting = operation == FOREGROUND_SELECT
                        observed = worker.device.wait_for_desktop_handoff(
                            item.source_window, item.stop, explorer_only=selecting)
                        if operation == FIND_VISIBLE_TEXT:
                            binding = item.labels[0]
                        elif operation == FOREGROUND_FORM:
                            binding = "|".join(worker.device.observe_named_form(observed.identity, item.labels))
                        else:
                            bind = worker.device.observe_search_result if selecting else worker.device.observe_named_menu
                            binding = bind(observed.identity, item.labels[0])
                    except (OSError, ValueError):
                        desktop.target_observed(item.stop)
                    else:
                        title = " ".join(observed.title.split())[:140] or observed.identity.path.name
                        choice = (item.request.ui.action_id, observed.identity, binding, item.texts)
                        if operation == FIND_VISIBLE_TEXT:
                            preview = "Yerel ekran okuması"
                        elif operation == FOREGROUND_FORM:
                            fields = "\n".join(f"{label}: {value}" for label, value
                                               in zip(item.labels, item.texts, strict=True))
                            preview = "Formu doldur:\n" + fields
                        elif operation == MENU_EXPAND:
                            preview = "Menüyü aç: " + item.labels[0]
                        else:
                            preview = " / ".join(item.labels)
                        desktop.target_observed(item.stop, choice, f"{title} · {preview}")
                    continue
                if desktop_control and type(item) is DesktopTargetControl and item.request.ui.action_id == FIND_VISIBLE_TEXT:
                    if item.stop.is_set():
                        continue
                    try:
                        worker.device.wait_for_desktop_handoff(item.source_window, item.stop, expected=item.target)
                        source = worker.device.find_visible_text(item.target, item.binding, cancelled=item.stop)
                        status = {"uia": "Metin erişilebilirlik bilgisinde bulundu.",
                                  "ocr": "Metin yerel OCR ile bulundu.",
                                  None: "Aranan satır doğrulanamadı."}[source]
                        if not item.stop.is_set():
                            desktop.request_status(status)
                    except (OSError, ValueError):
                        if not item.stop.is_set():
                            desktop.request_status("Ekran güvenli biçimde okunamadı.")
                    finally:
                        item.stop.set()
                        desktop.target_finished(item.stop)
                    continue
                if type(item) is DesktopSavedNotepad and item.verify_stop is not None:
                    desktop.notice("Not Defteri’ndeki açık sekmenin üstünde imleci tut.")
                    try:
                        worker.device.verify_open_saved_notepad(
                            item.path, item.text, cancelled=item.verify_stop, saved_identity=item.saved_identity)
                    except (OSError, ValueError):
                        status = "Açık sekmenin tam yolu doğrulanamadı. Dosya tekrar açılmadı."
                    else:
                        status = "Açık sekmenin tam yolu doğrulandı. Dosya tekrar açılmadı."
                    if not item.verify_stop.is_set():
                        desktop.request_status(status)
                    continue
                request = (item.request if desktop_control or attached else
                           request_from_final(item, voice_origin) if captured else item)
                request_origin = (ui_origin if desktop_control else
                                  voice_origin if request.source is RequestSource.VOICE else text_origin)
                if conversation_id is None:
                    conversation_id = memory.create_conversation(request.created_at, local_only=local_only)
                    print(f"JARVIS: Konuşma: {conversation_id}", flush=True)
                if not memory.record_request(conversation_id, request, origin=request_origin):
                    record(log, session_id, "request.replayed", "not_processed", received,
                           request=request, error_code="request.duplicate")
                    continue
                if desktop_control:
                    record(log, session_id, "request.received", "ok", received, request=request)
                    if type(item) in (DesktopCsvSave, DesktopDocumentExport, DesktopFileMove):
                        handler = {DesktopCsvSave: present_csv_save, DesktopDocumentExport: present_document_export,
                                   DesktopFileMove: present_file_move}[type(item)]
                        handler(item, desktop=desktop, worker=worker,
                                         publish=lambda request, proposal, catalog, **options:
                                         publish_direct(log, request, proposal, catalog, ui_origin, received, **options))
                        continue
                    if type(item) is DesktopDocumentDraft:
                        present_document_draft(item, desktop=desktop, hub=hub, route=route, profile=profile)
                        continue
                    if type(item) is DesktopDocumentRead:
                        present_selected_document(item, desktop=desktop, worker=worker, scope=scope,
                                                  report=partial(report_selected_read, received),
                                                  hub=hub, route=route, profile=profile)
                        continue
                    if type(item) is DesktopCalculatorRead:
                        proposal = control_proposal(READ_CALCULATOR_RESULT, "calculator")
                        _, receipt, _ = report_core_verdict(
                            log, Instruction(request, proposal), worker.typed_catalog, scope, received,
                            workers=worker.registry, verifiers=worker.verifiers, on_working=on_working)
                        desktop.calculator_result(None if receipt is None else receipt.observed)
                        continue
                    if type(item) is DesktopTargetControl:
                        try:
                            worker.device.wait_for_desktop_handoff(item.source_window, item.stop, expected=item.target)
                            operation = request.ui.action_id
                            if operation == FOREGROUND_FORM:
                                first_text, second_text = item.texts
                                proposal = ActionProposal(operation, (Argument(
                                    worker.typed_catalog.hub.get(operation).arguments[0].name, item.binding),
                                    Argument("text", first_text), Argument("second_text", second_text)))
                            else:
                                proposal = control_proposal(operation, item.binding)
                        except (OSError, ValueError):
                            desktop.request_status("Aynı pencere doğrulanamadı. İşlem yapılmadı.")
                        else:
                            publish_direct(
                                log, request, proposal, worker.typed_catalog, ui_origin, received, speak=False,
                                can_apply=lambda: not item.stop.is_set() and desktop.local_effect_allowed(),
                                success={MENU_EXPAND: "Menü açıldı ve doğrulandı.",
                                         FOREGROUND_SELECT: "Arama sonucu seçildi ve doğrulandı.",
                                         FOREGROUND_FORM: "İki alan dolduruldu ve doğrulandı."}[operation])
                        finally:
                            desktop.target_finished(item.stop)
                        continue
                    if type(item) is DesktopNewText:
                        proposal = ActionProposal(
                            SAVE_NEW_TEXT, (Argument("path", item.path), Argument("text", item.text)))
                        success = "Yeni metin dosyası kaydedildi ve doğrulandı."
                    elif type(item) is DesktopSavedNotepad:
                        proposal = ActionProposal(
                            OPEN_SAVED_NOTEPAD, (Argument("path", item.path), Argument("text", item.text),
                                                 Argument("saved_identity", item.saved_identity)))
                        desktop.notice("Açılan sekmenin üstünde imleci tut: Jarvis tam yolu doğrulayacak.")
                        success = "Not Defteri’nde doğru dosyanın açıldığı doğrulandı."
                    else:
                        try:
                            binding = worker.device.notepad_return_binding(item.source_window)
                        except OSError:
                            publish(request, "Not Defteri\u2019ne d\u00f6n\u00fclemedi. Jarvis \u00f6ndeyken yaln\u0131zca bir Not Defteri penceresi a\u00e7\u0131k olmal\u0131.", speak=False)
                            continue
                        proposal = control_proposal(WINDOW_ACTIVATE, binding)
                        success = "Not Defteri \u00f6ne getirildi."
                    verified = publish_direct(log, request, proposal, worker.typed_catalog, ui_origin, received,
                                              speak=False, can_apply=desktop.local_effect_allowed, success=success)
                    if verified is not None and type(item) is DesktopNewText:
                        desktop.saved_text(item.path, item.text, verified.observed)
                    continue
                # A context-free protocol command cannot consume a pending question.
                reflex_started = perf_counter()
                proposal = None if attached else propose_reflex(request)
                if proposal is not None:
                    reflex_finished = perf_counter()
                    record(log, session_id, "request.received", "ok", received, request=request)
                    record(log, session_id, "reflex.matched", "ok", reflex_started,
                           finished=reflex_finished, request=request)
                    if proposal.capability_id == "voice.mute":
                        if output is None or not output.available:
                            response = "JARVIS ses çıkışı kullanılamıyor."
                        else:
                            if desktop is None:
                                output.set_muted(True)
                            else:
                                desktop.set_muted(True)
                            response = "JARVIS sesi kapatıldı."
                        publish(request, response, speak=False)
                    else:
                        publish_direct(log, request, proposal, catalog, request_origin, received)
                    continue
                recorded = None
                cards, more, questions, goal_store_failed = (), False, (), False
                goal_observation = None
                if route is not None and not attached:
                    try:
                        # Reconcile a committed Core answer before the model sees the old question.
                        pending = memory.open_question(conversation_id)
                        while pending is not None:
                            committed = goal_core.committed_source_answer(
                                conversation_id, pending.request_id, request, origin=request_origin)
                            if committed is None:
                                break
                            memory.answer_question(conversation_id, pending.request_id,
                                                   answered_by=committed.source_answered_by)
                            pending = memory.open_question(conversation_id)
                        goal_observation = goal_core.observe(conversation_id, request, origin=request_origin)
                        cards, more, questions = (goal_observation.cards, goal_observation.more,
                                                  goal_observation.questions)
                    except GoalStorageError:
                        cards, more, questions = (), False, ()
                        goal_store_failed = True
                # GoalCore already checked this request's owner, profile and conversation.
                # Observe only its returned versioned cards/questions before Context checks them.
                goal_origin = replace(request_origin, available_references=tuple(dict.fromkeys(
                    request_origin.available_references + tuple(item.reference for item in cards + questions))))
                # Memory supplies one atomic snapshot of the observed conversation sources.
                if attached:
                    context = attached_text_context(conversation_id, request)
                else:
                    context = build_context(memory, conversation_id, request, origin=goal_origin,
                                            history_limit=MAX_HISTORY, observe_outputs=True,
                                            goal_cards=cards, goal_questions=questions, more_goal_cards=more)
                if not attached and recall_allowed(route, allow_remote_recall, allow_alternative) and not goal_store_failed:
                    try:
                        delivered = background_history(goal_core, conversation_id, context.history[-MAX_HISTORY:])
                    except GoalStorageError:
                        delivered = {}
                    results = tuple((source_id, message) for source_id, items in delivered.items()
                                    for message in items if not contains_secret(message))[-MAX_HISTORY:]
                    context = replace(context, background_results=results)
                request = context.request
                goal_origin = replace(goal_origin, available_references=tuple(dict.fromkeys(
                    goal_origin.available_references + context.available_references)))
                # Windows writes remain on the local text surface for this release.
                local_text = request.source is RequestSource.TEXT and (interactive or desktop is not None)
                ingress = Instruction(request, local_direct=True) if local_text else None
                record(log, request.session_id, "request.received",
                       "not_processed" if route is None else "ok", received, request=request)
                if route is None:
                    request_status(f"İstek alındı ({request.request_id}); henüz işlenemiyor.")
                    continue
                brain_catalog = (worker.attached_text_catalog if attached else
                                 desktop_brain_catalog if desktop_brain_catalog is not None
                                 and request.source is RequestSource.TEXT else catalog)
                level_experiment = (ingress is not None and allow_direct_model
                                    and (route.provider_id, route.model_id) == _WINDOWS_DIRECT_ENGINE)
                try:
                    turn = asyncio.run(brain_decide(
                        hub, profile, context, brain_catalog, route=route,
                        allow_alternative=allow_alternative, allow_remote_recall=allow_remote_recall and not attached,
                        **({"allow_level_slots": True} if level_experiment and not attached else {}),
                        lookup_record=None if attached else lambda target: memory.match_record(
                            conversation_id, request, label=target.label, mention=target.mention),
                        load_recall=None if attached else lambda: with_recall(memory, context, include_local_only=local_only),
                        on_event=lambda event: write_event(log, event)))
                except ProviderError as error:
                    record(log, session_id, "model.failed", "error", received,
                           request=request, error_code=error.problem.value)
                    wait = (f" Yaklaşık {error.retry_after} saniye sonra tekrar denenebilir."
                            if error.retry_after is not None else "")
                    if error.problem is ProviderProblem.LOCAL_CAPACITY:
                        request_status("Yerel model başlatılmadı: çalışma belleği doğrulanamadı, kaynak yetersiz veya kayıt sürüyor.")
                    else:
                        request_status("Model yanıtı alınamadı (" + error.problem.value + ")." + wait)
                except KeyboardInterrupt:
                    record(log, session_id, "model.cancelled", "cancelled", received, request=request)
                    raise
                except BrainContractError:
                    # One bounded repair already ran; guessing further is not a decision.
                    record(log, session_id, "brain.invalid", "not_processed", received,
                           request=request, error_code="contract_mismatch")
                    request_status("Model geçerli bir karar üretemedi. Bu istek için işlem yapılmadı.")
                else:
                    decision = turn.decision
                    if attached:
                        present_attached_text(item, decision, context, desktop=desktop, worker=worker, scope=scope,
                                              report=partial(report_selected_read, received), status=request_status)
                        continue
                    document_seed = ActionProposal(
                        READ_CALCULATOR_RESULT, (Argument("scope", CALCULATOR_DOCUMENT_SCOPE),))
                    calculator_document = decision.plan_seed is not None
                    if calculator_document:
                        if brain_catalog is not desktop_brain_catalog or decision.plan_seed != document_seed:
                            request_status("Yerel dosya planı doğrulanamadı. İşlem yapılmadı.")
                            continue
                        # Use the same verified read as the first phase, before the file picker.
                        decision = replace(decision, plan_seed=None, action=document_seed, task_shape=TaskShape.DIRECT)
                    receipt = None
                    record(log, session_id, "brain.decided", "ok", received, request=request)
                    print(f"JARVIS: Karar: {decision.kind.value}; istem={turn.prompt_chars} karakter.", flush=True)
                    pending = context.open_question
                    sources = tuple(ref for ref in decision.references if ref.kind not in CONTROL_REFERENCES)
                    source_answer = (pending is not None and decision.relation is GoalRelation.CONTINUE
                                     and bool(sources) and sources == decision.references)
                    source_valid = (not source_answer or
                                    (len(sources) == 1 and sources[0] in context.question_outputs))
                    try:
                        if goal_store_failed and decision.kind is DecisionKind.TASK:
                            raise GoalStorageError("goal store unavailable")
                        goal_resolution = goal_core.resolve(
                            decision, conversation_id, origin=goal_origin, cards=context.goal_cards,
                            source_selection_valid=source_valid,
                            source_question_id=pending.request_id if source_answer else None,
                            observation=goal_observation,
                            local_level_catalog=(catalog if level_experiment
                                and (turn.provider_id, turn.model_id) == _WINDOWS_DIRECT_ENGINE else None),
                        )
                    except GoalStorageError:
                        goal_resolution = GoalResolution(feedback=BrainFeedback(
                            request.request_id, "goal_store_unavailable", ("goal",)))
                    if goal_resolution.level_instruction is not None:
                        scoped = TrustedScope(profile.root.name, session_id, request_id=request.request_id,
                                              available_references=goal_origin.available_references)
                        try:
                            response, receipt, completed = report_core_verdict(
                                log, goal_resolution.level_instruction, catalog, scoped, received,
                                workers=registered_workers, verifiers=registered_verifiers,
                                direct=(goal_core, conversation_id, goal_origin), on_working=on_working,
                                can_apply=None if desktop is None else desktop.local_effect_allowed,
                                level_card=goal_resolution.state.card)
                        except (GoalConflict, GoalStorageError):
                            response, receipt, completed = "Hedef do\u011frulanamad\u0131; i\u015flem tekrarlanmad\u0131.", None, None
                        publish(request, response, turn=turn)
                        if completed is not None:
                            acknowledge(completed)
                        continue
                    if goal_resolution.handled:
                        if (goal_resolution.state is not None and source_answer and source_valid
                                and not decision.missing_fields):
                            memory.answer_question(conversation_id, pending.request_id,
                                                   answered_by=goal_resolution.source_answered_by or request.request_id)
                        state = goal_resolution.state
                        installed = False
                        response = describe_resolution(goal_resolution)
                        if (state is not None and state.lifecycle not in TERMINAL
                                and state.task_shape in (TaskShape.BATCH, TaskShape.LONG)
                                and state.current_plan is None and not decision.missing_fields
                                and request.request_id == (state.last_request_id or state.original_request_id)
                                and decision.relation in (GoalRelation.NEW, GoalRelation.ADD, GoalRelation.CHANGE,
                                                          GoalRelation.CONTINUE, GoalRelation.RESUME)):
                            try:
                                proposal = asyncio.run(propose_plan(
                                    hub, profile, state, decision, catalog, route=route,
                                    available_references=goal_origin.available_references,
                                    allow_alternative=allow_alternative,
                                    on_event=lambda event: write_event(log, event)))
                                state = goal_core.install_plan(
                                    proposal, request, conversation_id, origin=goal_origin,
                                    catalog=catalog, workers=registered_workers,
                                    expected_expert_id=decision.expert_id,
                                    expected_domain_id=decision.domain_id)
                                installed = True
                                response = describe_resolution(GoalResolution(state=state))
                                record(log, session_id, "plan.installed", "ok", received, request=request, goal=state)
                            except PlanUnavailable as error:
                                record(log, session_id, "plan.unavailable", "waiting", received,
                                       request=request, error_code=str(error))
                                response += " Plan henüz oluşturulmadı; uygun yetenek veya geçerli plan yok."
                            except ProviderError as error:
                                record(log, session_id, "plan.unavailable", "waiting", received,
                                       request=request, error_code=error.problem.value)
                                response += " Plan için model erişimi sağlanamadı."
                            except (GoalConflict, GoalStorageError):
                                record(log, session_id, "plan.conflict", "waiting", received,
                                       request=request, error_code="plan_conflict")
                                response = "Hedef değişti veya plan güvenle kabul edilemedi; yeni plan kurulmadı."
                        if state is not None and state.lifecycle in TERMINAL:
                            response = goal_core.delivery(state, workers=registered_workers)
                        record(log, session_id, "goal.resolved", "waiting" if goal_resolution.feedback else "ok",
                               received, request=request, goal=state,
                               error_code=None if goal_resolution.feedback is None else
                               "goal." + goal_resolution.feedback.reason)
                        publish(request, response, turn=turn)
                        if state is not None:
                            if state.lifecycle in TERMINAL:
                                acknowledge(state)
                            if state.level_draft is not None:
                                continue
                            level = plans.volume_to_confirm(state, request) if installed and desktop is not None else None
                            approved = level is not None and desktop.confirm_plan_volume(level) is True
                            if not approved or not plans.submit_approved(
                                    state, request, conversation_id, origin=goal_origin, approved=level):
                                if level is not None:
                                    plan_notice("Planlı ses değişikliğine izin verilmedi.")
                                plans.submit(state, request, conversation_id, origin=goal_origin,
                                             resumed=goal_resolution.resumed)
                        continue
                    unresolved = source_answer and not source_valid
                    if source_answer and source_valid and not decision.missing_fields:
                        memory.answer_question(conversation_id, pending.request_id, answered_by=request.request_id)
                    if sources and not unresolved:
                        resolved = [context.resolve(ref).status.value for ref in sources]
                        print("JARVIS: Kaynak: " + ",".join(resolved), flush=True)
                    model_text = False
                    if unresolved or ("reference" in decision.missing_fields
                                      and context.requires_user_question()):
                        if pending is None:
                            memory.ask(conversation_id, request.request_id,
                                       reference_kind=context.available_references[0].kind,
                                       asked_at=datetime.now(timezone.utc))
                            record(log, session_id, "reference.question", "waiting", received,
                                   request=request)
                        response = "Hangi önceki yanıtı kastediyorsun?"
                    elif decision.kind is DecisionKind.TASK:
                        if (brain_catalog is desktop_brain_catalog and decision.action is not None
                                and decision.action.capability_id in (MENU_PREVIEW, FORM_PREVIEW)):
                            proposal = decision.action
                            fields = {arg.name: arg.value for arg in proposal.arguments}
                            if (decision.relation is not GoalRelation.NEW or decision.task_shape is not TaskShape.DIRECT
                                    or decision.references or request.context or decision.missing_fields
                                    or decision.local_effect is not None
                                    or any(not value.strip() or value not in request.text or contains_secret(value)
                                           for value in fields.values())):
                                request_status("Menü veya form için etiketleri ve değerleri açıkça yaz. İşlem yapılmadı.")
                            elif proposal.capability_id == MENU_PREVIEW:
                                desktop.offer_chat_target(request.request_id, MENU_EXPAND, fields["label"], ())
                            else:
                                desktop.offer_chat_target(request.request_id, FOREGROUND_FORM,
                                                          (fields["label"], fields["second_label"]),
                                                          (fields["text"], fields["second_text"]))
                            continue
                        scoped = TrustedScope(
                            profile.root.name, session_id, request_id=request.request_id,
                            available_references=tuple(dict.fromkeys(
                                context.selected_references + context.available_references)),
                        )
                        local_display = (brain_catalog is desktop_brain_catalog
                                         and decision.action is not None
                                         and decision.action.capability_id == READ_CALCULATOR_RESULT
                                         and decision.relation is GoalRelation.NEW
                                         and decision.task_shape is TaskShape.DIRECT
                                         and not decision.references and not request.context)
                        browser_check = (brain_catalog is desktop_brain_catalog
                                         and decision.action is not None
                                         and decision.action.capability_id in BROWSER_CAPABILITY_IDS
                                         and decision.relation is GoalRelation.NEW
                                         and decision.task_shape is TaskShape.DIRECT
                                         and not decision.references and not request.context
                                         and decision.local_effect is None)
                        if (browser_worker is not None and browser_check
                                and decision.action.capability_id == BROWSER_SEARCH.capability_id):
                            browser_worker.clear_search_results()
                        browser_effect = (browser_check
                                          and decision.action.capability_id in BROWSER_GUARDED_IDS)
                        analysis_display = (brain_catalog is desktop_brain_catalog
                                            and decision.action is not None
                                            and decision.action.capability_id == WEIGHTED_ANALYSIS.capability_id
                                            and decision.relation is GoalRelation.NEW
                                            and decision.task_shape is TaskShape.DIRECT
                                            and not decision.references and not request.context
                                            and decision.local_effect is None)
                        action_catalog = brain_catalog if local_display or browser_check or analysis_display else catalog
                        instruction = (action_catalog.bind_input(request, decision.action)
                                       if action_catalog.bind_input is not None else None)
                        if (browser_effect and instruction is None
                                and decision.action.capability_id in YOUTUBE_EFFECT_IDS):
                            desktop.reply("YouTube işlemi onaylanmadı veya doğrulanamadı; işlem yapılmadı.", None)
                            continue
                        if (instruction is None and allow_direct_model
                                and (turn.provider_id, turn.model_id) == _WINDOWS_DIRECT_ENGINE):
                            instruction = ingress
                        response, receipt, recorded = report_core_verdict(
                            log, decision, action_catalog, scoped, received,
                            workers=registered_workers, verifiers=registered_verifiers,
                            instruction=instruction, on_working=on_working,
                            direct=(None if local_display or analysis_display or (browser_check and not browser_effect)
                                    else (goal_core, conversation_id, goal_origin)),
                            can_apply=desktop.local_effect_allowed if browser_effect else None,
                            request_only=browser_effect,
                        )
                        if analysis_display:
                            message = "Hesap için tüm ölçütleri, ağırlıkları ve her seçeneğin puanlarını yaz."
                            if receipt is not None:
                                message = asyncio.run(render_analysis(receipt.authorization, receipt.observed,
                                                                      hub=hub, profile=profile, route=route))
                            desktop.reply(message, None)
                            continue
                        if local_display:
                            # This display is session-local, never a persisted or model-visible result.
                            if calculator_document:
                                transfer_calculator_result(decision, receipt, goal_origin)
                            else:
                                desktop.calculator_result(None if receipt is None else receipt.observed)
                            continue
                        if browser_check and decision.action.capability_id != BROWSER_CHECK.capability_id:
                            # Page contents stay outside memory, logs and Brain. Research can use an explicit local route.
                            if decision.action.capability_id == BROWSER_RESEARCH_SOURCES.capability_id:
                                if receipt is None:
                                    message = "Kaynak incelemesi doğrulanamadı."
                                else:
                                    args = {arg.name: arg.value for arg in receipt.authorization.proposal.arguments}
                                    urls = (args["first"], args["second"])
                                    message = render_sources(receipt.observed, urls)
                                    suggestion = asyncio.run(propose_meaning(
                                        hub, profile, receipt.authorization.request, route=route,
                                        topic=args["topic"], observed=receipt.observed, urls=urls))
                                    if suggestion == "possible_conflict":
                                        message = ("Olası çelişki (yerel model yorumu; kesin değil).\n" + message)
                                desktop.reply(message, None)
                                continue
                            if decision.action.capability_id in (
                                    YOUTUBE_MEDIA.capability_id, YOUTUBE_SEARCH.capability_id):
                                if receipt is None:
                                    message = "YouTube sonucu doğrulanamadı. İşlem tekrarlanmadı."
                                elif decision.action.capability_id == YOUTUBE_SEARCH.capability_id:
                                    message = "YouTube arama sonuçları açıldı. Hiçbir video seçilmedi."
                                else:
                                    args = {arg.name: arg.value for arg in receipt.authorization.proposal.arguments}
                                    message = {"play": "Video oynuyor.", "pause": "Video duraklatıldı.",
                                               "forward": "Video 5 saniye ileri alındı."}[args["operation"]]
                                present_browser_effect(message, recorded)
                                continue
                            if decision.action.capability_id == YOUTUBE_OPEN.capability_id:
                                message = ("YouTube sayfası ayrı Chrome penceresinde açıldı. Oynatma doğrulanmadı."
                                           if receipt is not None else
                                           "YouTube sayfasının açıldığı doğrulanamadı. Yeniden denenmedi.")
                                present_browser_effect(message, recorded)
                                continue
                            if decision.action.capability_id == YOUTUBE_IDENTIFY.capability_id:
                                if receipt is None:
                                    message = "YouTube videosu doğrulanamadı. Oynatma başlatılmadı."
                                else:
                                    url = receipt.authorization.proposal.arguments[0].value
                                    message = ("YouTube videosu doğrulandı: " + receipt.observed
                                               + "\nKaynak: " + canonical_video_url(url) + "\nOynatılmadı.")
                                desktop.reply(message, None)
                                continue
                            if decision.action.capability_id == BROWSER_FORM_DRAFT.capability_id:
                                message = ("Alan yalnızca çevrimdışı kopyada dolduruldu ve doğrulandı. Form gönderilmedi."
                                           if receipt is not None else
                                           "Form alanı doğrulanamadı. Siteye form gönderilmedi.")
                                present_browser_effect(message, recorded)
                                continue
                            if decision.action.capability_id == BROWSER_SEARCH.capability_id:
                                if receipt is None:
                                    message = "Arama doğrulanamadı."
                                else:
                                    rows = render_public_search(receipt.observed)
                                    if browser_worker is not None and rows:
                                        browser_worker.offer_search_results(request, receipt.observed)
                                    message = ("Türkçe Vikipedi sonuçları (açılmadı):\n" + "\n".join(rows)
                                               if rows else "Türkçe Vikipedi sonuç döndürmedi.")
                                desktop.reply(message, None)
                                continue
                            if decision.action.capability_id == BROWSER_SEARCH_RESULT.capability_id:
                                if receipt is None:
                                    message = "Sonuç doğrulanamadı. Son listede gördüğün tam başlığı çift tırnakla yaz."
                                else:
                                    destination, _, excerpt = receipt.observed.partition("\n")
                                    message = "Sayfadan alıntı: " + excerpt + "\nKaynak: " + destination
                                desktop.reply(message, None)
                                continue
                            link = decision.action.capability_id == BROWSER_LINK.capability_id
                            follow = decision.action.capability_id == BROWSER_READ_LINK.capability_id
                            if receipt is not None:
                                args = {arg.name: arg.value for arg in receipt.authorization.proposal.arguments}
                                heading = ("Bağlantı adresi (açılmadı): " if link else "Sayfadan alıntı: ")
                                if follow:
                                    destination, _, excerpt = receipt.observed.partition("\n")
                                    message = heading + excerpt + "\nKaynak: " + destination
                                else:
                                    source_key = ("selected" if decision.action.capability_id == BROWSER_TAB_READ.capability_id
                                                  else "url")
                                    message = heading + receipt.observed + "\nKaynak: " + args[source_key]
                            else:
                                message = ("Bağlantı doğrulanamadı. Tam etiketi çift tırnakla ve kaynak adresini yaz."
                                           if link or follow else "Sayfa doğrulanamadı. Yalnız istekteki desteklenen açık adres okunabilir.")
                            desktop.reply(message, None)
                            continue
                        if browser_check:
                            response = ("Çevrimdışı Chrome oturumu doğrulandı ve kapatıldı." if receipt is not None
                                        else "Çevrimdışı Chrome oturumu doğrulanamadı.")
                        if recorded is not None:
                            record(log, session_id, "goal.receipt", "ok" if receipt else "error",
                                   received, request=request, goal=recorded,
                                   error_code=None if receipt else "worker.unverified")
                    else:
                        response = model_response_prefix + turn.reply_text
                        model_text = True
                    publish(request, response, receipt, turn=turn, model_text=model_text)
                    if recorded is not None:
                        acknowledge(recorded)
        except KeyboardInterrupt:
            record(log, session_id, "application.stopped", "cancelled", started)
            print("\nJARVIS: Kapatıldı.", flush=True)
            return 130
        except VoiceInputError as error:
            record(log, session_id, "application.failed", "error", started, error_code="voice.input_failed")
            print(f"JARVIS: {error}", file=sys.stderr, flush=True)
            return 1
        except (OSError, ValueError, sqlite3.Error):
            # No raw exception text, paths, or user input in diagnostics.
            record(log, session_id, "application.failed", "error", started,
                   error_code="session_io_error")
            raise
        finally:
            try:
                plans.close()
            finally:
                try:
                    if browser_worker is not None:
                        browser_worker.close()
                finally:
                    if output is not None:
                        output.stop()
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


def main(*, desktop_runner=None) -> int:
    started = perf_counter()
    if sys.platform != "win32":
        print("JARVIS: Bu uygulama Windows gerektiriyor.", file=sys.stderr, flush=True)
        return 1
    from .custom_provider import FLAGS, GetPassWarning, custom_args, custom_cli

    if any(arg.split("=", 1)[0] in FLAGS for arg in sys.argv[1:]):
        args = custom_args(sys.argv[1:])
        try:
            profile = development_profile()
            with profile_owner(profile):
                return custom_cli(profile, args)
        except ProfileInUse:
            print("JARVIS: Bu profil zaten açık.", file=sys.stderr, flush=True)
            return 2
        except KeyboardInterrupt:
            return 130
        except (CredentialError, OSError, ValueError, RuntimeError, EOFError, GetPassWarning):
            print("JARVIS: Özel API ayarı veya yerel profil kullanılamadı.", file=sys.stderr, flush=True)
            return 1
    hub = provider_hub()
    routes = hub.routes()
    parser = argparse.ArgumentParser(description="JARVIS — model denemesi", allow_abbrev=False)
    parser.add_argument("--provider", choices=sorted({"llama.cpp", *(route.provider_id for route in routes)}))
    parser.add_argument("--model", help="Katalog modeli veya PC'de kurulmuş yerel model kimliği.")
    parser.add_argument("--task-class", choices=[item.value for item in ModelClass],
                        help="Geliştirme denemesi: güvenilir tipli model kullanım sınıfı; niyet çözmez.")
    parser.add_argument("--local-only", action="store_true",
                        help="Özel veya çevrimdışı Brain oturumu: yalnız kayıtlı yerel model, bulut yedeği yok.")
    parser.add_argument("--allow-free-alternative", action="store_true",
                        help="Kota veya geçici hata durumunda aynı isteğin katalogdaki ücretsiz "
                             "alternatiflere sırayla gönderilmesine izin ver. Özel veri kullanma.")
    parser.add_argument("--configure-free", choices=sorted({
        route.provider_id for route in routes if route.access is ModelAccess.FREE_REMOTE
    }), help="Free hesap anahtarını yerel profilde şifreli sakla.")
    parser.add_argument("--resume-conversation", help="Yerel konuşmayı kimliğiyle yeniden aç.")
    parser.add_argument("--allow-remote-recall", action="store_true",
                        help="İlgili geçmiş hafıza ve kaynaklı bilgilerin seçilen uzak modele gönderilmesine izin ver.")
    parser.add_argument("--voice-model-dir", type=Path, help="Yerel SEDA modeliyle mikrofon girişi.")
    parser.add_argument("--microphone", type=int, help="Açıkça seçilen yerel mikrofon numarası.")
    parser.add_argument("--speech-model-dir", type=Path, help="Yanıtları seçilen yerel SEDA TTS sesiyle oku.")
    parser.add_argument("--speaker", type=int, help="Açıkça seçilen yerel çıkış aygıtı numarası.")
    parser.add_argument("--desktop", action="store_true", help="Yerel JARVIS konuşma ekranını aç.")
    memory_action = parser.add_mutually_exclusive_group()
    memory_action.add_argument("--forget-conversation", action="store_true",
                               help="stdin: konuşma kimliği. Konuşma içeriğini ve bağlı bilgileri sil; hedef kimliğini koru.")
    memory_action.add_argument("--list-conversations", action="store_true", help="Yerel konuşma kimliklerini listele.")
    memory_action.add_argument("--show-conversation", metavar="ID", help="Seçilen yerel konuşmanın son 20 kaydını göster.")
    memory_action.add_argument("--set-preference", metavar="KEY",
                               help="Açık kişisel tercih anahtarını kaydet/düzelt; değeri stdin'den oku.")
    memory_action.add_argument("--list-preferences", action="store_true", help="Yerel kişisel tercihleri göster.")
    memory_action.add_argument("--delete-preference", metavar="KEY", help="Belirtilen yerel tercihi sil.")
    memory_action.add_argument("--list-knowledge", action="store_true", help="Kaynaklı yerel bilgileri göster.")
    memory_action.add_argument("--list-experiences", action="store_true", help="Doğrulanmış işlem geri bildirimlerini göster.")
    memory_action.add_argument("--record-experience", action="store_true",
                               help="stdin JSON: conversation_id, goal_id, attempt_id, useful, feedback, expected_version (düzeltmede).")
    memory_action.add_argument("--delete-experience", action="store_true",
                               help="stdin JSON: attempt_id, expected_version.")
    memory_action.add_argument("--set-knowledge", action="store_true",
                               help="stdin JSON: key, value, source, expected_version (düzeltmede).")
    memory_action.add_argument("--delete-knowledge", action="store_true",
                               help="stdin JSON: key, expected_version.")
    memory_action.add_argument("--forget-knowledge-source", action="store_true",
                               help="stdin JSON: source. Bu kaynaktan türetilen bilgileri sil.")
    memory_action.add_argument("--control", nargs=2, metavar=("YETENEK", "DEGER"),
                               help="Açık Windows kontrolü; model veya doğal komut kullanmaz.")
    parser.epilog = ("Özel/ücretli API: --configure-custom-api veya --use-custom-api seçeneğinin "
                     "yanında --help çalıştır. Varsayılan ve yerel oturumlar değişmez.")
    args = parser.parse_args()
    control = None
    if args.control is not None:
        if args.control[0] == OPEN_SAVED_NOTEPAD:
            parser.error("Kaydedilen dosya yalnız mevcut masaüstü oturumundan açılabilir.")
        if args.control[0] == READ_CALCULATOR_RESULT:
            parser.error("Hesap sonucu yaln\u0131z yerel masa\u00fcst\u00fc ekran\u0131ndan al\u0131nabilir.")
        if any(value is not None for value in (args.provider, args.model, args.task_class,
                                               args.resume_conversation, args.configure_free)
               ) or args.allow_free_alternative or args.local_only:
            parser.error("Tipli Windows kontrolü ayrı işlemdir.")
        try:
            control = control_proposal(*args.control)
        except ValueError:
            parser.error("Windows kontrolü veya değeri geçersiz.")
    route = None
    task_class = ModelClass(args.task_class) if args.task_class is not None else None
    managing_memory = (args.list_conversations or args.show_conversation is not None
                       or args.set_preference is not None or args.list_preferences
                       or args.delete_preference is not None or args.list_knowledge
                       or args.set_knowledge or args.delete_knowledge or args.forget_knowledge_source
                       or args.forget_conversation or args.list_experiences
                       or args.record_experience or args.delete_experience)
    wants_local = args.local_only or args.provider == "llama.cpp"
    if wants_local:
        if ((args.local_only and args.provider is not None)
                or args.allow_free_alternative or args.allow_remote_recall or managing_memory
                or control is not None or args.configure_free is not None):
            parser.error("Yerel oturum ayrı model seçimidir; uzak paylaşım veya yedek kullanılamaz.")
        if task_class not in (None, ModelClass.BRAIN):
            parser.error("Görev sınıfı için onaylı yerel model yok.")
        try:
            probe = WindowsResourceProbe()
            snapshot = probe.sample()
            if snapshot.cpu_available_millicores is None:
                # First Windows CPU sample establishes only the counter baseline.
                sleep(0.1)
                snapshot = probe.sample()
            selection = select_local_model(snapshot, model_id=args.model)
            hub = provider_hub(local_selection=selection)
            route = hub.route_for(ModelClass.BRAIN, local_only=True)
        except (ProviderError, OSError, ValueError):
            parser.error("Uygun kurulu yerel model veya ölçülen kapasite yok; buluta geçilmedi.")
        print(f"JARVIS: Yerel model seçildi: {route.model_id} "
              f"({'CPU' if selection.cpu_only else 'CUDA0'}).", flush=True)
    elif args.provider is not None or args.model is not None:
        try:
            route = hub.route_for(task_class or ModelClass.BRAIN,
                                  provider_id=args.provider, model_id=args.model)
        except ProviderError:
            parser.error("Geçerli --provider ve --model çifti gerekli; görev sınıfı için uygun model yok.")
    elif task_class is not None:
        try:
            route = hub.route_for(task_class)
        except ProviderError:
            parser.error("Görev sınıfı için uygun model yok.")
    default_personal = (route is None and not managing_memory and control is None
                         and args.configure_free is None)
    if default_personal:
        route = hub.route_for(ModelClass.BRAIN)
    if route is not None and route.provider_id == "gemini" and args.allow_remote_recall:
        parser.error("Gemini geniş kayıtlı hafıza paylaşımına açık değildir; --local-only kullan.")
    # The previous explicit text-only developer experiment retains its existing
    # direct-effect authorization; a preferred provider is not an authorization.
    allow_direct_model = (
        route is not None and (args.provider, args.model) == _WINDOWS_DIRECT_ENGINE
        and task_class is ModelClass.BRAIN and not args.desktop and args.voice_model_dir is None
        and args.resume_conversation is None and not args.allow_remote_recall
    )
    # Ordinary default prompts may use Cloudflare on retryable failure. Do not
    # infer expanded recall or consent to additional destinations from role selection.
    allow_alternative = args.allow_free_alternative or (default_personal and not args.allow_remote_recall)
    if args.allow_remote_recall and (route is None or managing_memory or args.configure_free is not None):
        parser.error("Uzak hafıza izni yalnız model oturumunda geçerli.")
    if args.microphone is not None and (args.voice_model_dir is None or args.microphone < 0):
        parser.error("Mikrofon seçimi geçerli bir ses modeli dizini gerektirir.")
    if args.speaker is not None and (args.speech_model_dir is None or args.speaker < 0):
        parser.error("Hoparlör seçimi yerel TTS modeli gerektirir.")
    if args.speech_model_dir is not None and (
            args.voice_model_dir is None or not args.speech_model_dir.is_dir()):
        parser.error("Sesli yanıt için mikrofon girişi ve yerel TTS modeli gerekli.")
    if args.voice_model_dir is not None and (
            managing_memory or control is not None or args.configure_free is not None
            or route is None or not args.voice_model_dir.is_dir()
            or not (args.desktop or sys.stdin.isatty())):
        parser.error("Sesli giriş için yerel model dizini, Brain rotası ve etkileşimli terminal veya konuşma ekranı gerekli.")
    if args.desktop and (managing_memory or control is not None or args.configure_free is not None):
        parser.error("Konuşma ekranı, profil yönetimi ve tekil tipli kontrolle birlikte açılamaz.")
    if managing_memory and (args.resume_conversation is not None or route is not None
                            or args.configure_free is not None or args.allow_free_alternative):
        parser.error("Yerel hafıza yönetimi ayrı işlemdir.")
    if args.configure_free is not None and (route is not None or args.allow_free_alternative
                                            or args.resume_conversation is not None):
        parser.error("Anahtar kurulumu ve model denemesi ayrı işlemlerdir.")
    if allow_alternative and (route is None or not hub.alternatives_for(route, task_class)):
        parser.error("Seçilen model için doğrulanmış ücretsiz alternatif yok.")
    try:
        profile = development_profile()
    except (RuntimeError, ValueError):
        print("JARVIS: Yerel profil yolu geçersiz.", file=sys.stderr, flush=True)
        return 1
    try:
        with profile_owner(profile):
            if control is not None:
                return run_local_control(profile, started, control)
            if args.configure_free is not None:
                return configure_free(profile, args.configure_free)
            if managing_memory:
                memory = Memory(profile)
                if args.forget_conversation:
                    if not memory.forget_conversation(sys.stdin.readline().strip()):
                        print("JARVIS: Konuşma bulunamadı.", file=sys.stderr)
                        return 1
                    print("JARVIS: Konuşma içeriği ve bağlı bilgiler silindi; hedef kimliği korundu.")
                elif args.list_conversations:
                    for conversation_id in memory.conversations():
                        print(conversation_id)
                elif args.show_conversation is not None:
                    history = memory.history(args.show_conversation)
                    results = background_history(GoalCore(profile), args.show_conversation, history)
                    for turn in history:
                        print(json.dumps({
                            "request_id": turn.request.request_id,
                            "session_id": turn.request.session_id,
                            "source": turn.request.source.value,
                            "created_at": turn.request.created_at.isoformat(),
                            "text": turn.request.text,
                            "ui_action": None if turn.request.ui is None else turn.request.ui.action_id,
                            "reply": turn.reply,
                            "background_results": results.get(turn.request.request_id, ()),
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
                elif args.list_experiences:
                    for entry in memory.experiences(limit=1000):
                        print(json.dumps({
                            "attempt_id": entry.attempt_id, "goal_id": entry.goal_id,
                            "conversation_id": entry.conversation_id,
                            "execution_request_id": entry.execution_request_id,
                            "capability_id": entry.capability_id, "useful": entry.useful,
                            "feedback": entry.feedback, "version": entry.version,
                            "updated_at": entry.updated_at.isoformat(),
                        }, ensure_ascii=False))
                elif args.record_experience or args.delete_experience:
                    data = json.loads(sys.stdin.readline())
                    if type(data) is not dict:
                        raise ValueError("invalid experience input")
                    if args.record_experience:
                        required = {"conversation_id", "goal_id", "attempt_id", "useful", "feedback"}
                        if set(data) not in (required, required | {"expected_version"}):
                            raise ValueError("invalid experience fields")
                        origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
                        feedback_request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                                         text=data["feedback"])
                        entry = memory.record_experience(request=feedback_request, origin=origin, **data)
                        print(f"JARVIS: Geri bildirim kaydedildi. Sürüm: {entry.version}")
                    else:
                        if set(data) != {"attempt_id", "expected_version"}:
                            raise ValueError("invalid experience fields")
                        if not memory.delete_experience(**data):
                            print("JARVIS: Deneyim bulunamadı veya sürüm değişti.", file=sys.stderr)
                            return 1
                        print("JARVIS: Deneyim silindi.")
                elif args.list_knowledge:
                    for entry in memory.knowledge(limit=1000):
                        print(json.dumps({
                            "key": entry.key, "value": entry.value, "source": entry.source,
                            "version": entry.version, "updated_at": entry.updated_at.isoformat(),
                        }, ensure_ascii=False))
                elif args.set_knowledge or args.delete_knowledge or args.forget_knowledge_source:
                    data = json.loads(sys.stdin.readline())
                    if type(data) is not dict:
                        raise ValueError("invalid knowledge input")
                    if args.set_knowledge:
                        if set(data) not in ({"key", "value", "source"},
                                             {"key", "value", "source", "expected_version"}):
                            raise ValueError("invalid knowledge fields")
                        entry = memory.set_knowledge(**data, updated_at=datetime.now(timezone.utc))
                        print(f"JARVIS: Bilgi kaydedildi. Sürüm: {entry.version}")
                    elif args.delete_knowledge:
                        if set(data) != {"key", "expected_version"}:
                            raise ValueError("invalid knowledge fields")
                        if not memory.delete_knowledge(**data):
                            print("JARVIS: Bilgi bulunamadı veya sürüm değişti.", file=sys.stderr)
                            return 1
                        print("JARVIS: Bilgi silindi.")
                    else:
                        if set(data) != {"source"}:
                            raise ValueError("invalid source fields")
                        print(f"JARVIS: Silinen bilgi: {memory.delete_knowledge_source(**data)}")
                return 0
            # The OS profile lock proves that no previous profile process is live.
            GoalCore(profile).recover_after_process_exit()
            session = partial(
                text_session, profile, started, hub=hub, route=route,
                allow_alternative=allow_alternative, task_class=task_class,
                conversation_id=args.resume_conversation, voice_model_dir=args.voice_model_dir,
                microphone=args.microphone, speech_model_dir=args.speech_model_dir,
                speaker=args.speaker, allow_remote_recall=args.allow_remote_recall,
                allow_direct_model=allow_direct_model,
            )
            if args.desktop:
                import tkinter as tk
                from .desktop_session import DesktopSession

                try:
                    root = tk.Tk()
                    run_session = lambda desktop: session(desktop=desktop)
                    runner = desktop_runner
                    if runner is None:
                        from .installed_documents import installed_document_runner

                        runner = installed_document_runner(profile.root / "documents")
                    if runner is not None:
                        return runner(root, run_session)
                    return DesktopSession(root).run(run_session)
                except tk.TclError:
                    print("JARVIS: Konuşma ekranı açılamadı.", file=sys.stderr, flush=True)
                    return 1
            return session()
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
