"""Live Turkish holdout measurement; never part of CI or the runtime path."""

import argparse
import asyncio
import hashlib
import json
import math
import subprocess
import sys
from dataclasses import replace
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis import brain as brain_module
from jarvis.brain import BrainContractError, decide
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.context import build_context
from jarvis.core_goals import GoalCore, MAX_CARDS as GOAL_CARD_LIMIT
from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.memory import Memory
from jarvis.groq_adapter import GroqAdapter
from jarvis.gemini_adapter import GeminiAdapter
from jarvis.paths import ProfilePaths, development_profile
from jarvis.provider import ModelClass, ProviderError, ProviderHub, ProviderProblem
from jarvis.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource
from jarvis.wire import ContractFieldsError

REPO = Path(__file__).resolve().parents[1]
CASES = REPO / "tests" / "holdout" / "turkish_brain.jsonl"
GROQ_COMPARISONS = {
    "baseline": (2048, None),
    "budget": (4096, None),
    "low": (4096, "low"),
    "high": (4096, "high"),
    "strict": (2048, None),
}


def comparison_hub(hub, route, mode, *, gemini_schema=False):
    # Explicit developer measurement only. Retain the original ProviderHub
    # credential, secret detection, HTTP transport and quota policy.
    if gemini_schema:
        if (mode is not None or route.provider_id != "gemini"
                or route.model_id != "gemini-3.5-flash-lite"):
            raise ValueError("Gemini schema comparison requires explicit Gemini Flash-Lite route")
        adapter = GeminiAdapter(strict_brain_schema=True)
        comparison = {"mode": "gemini_schema", "max_output_tokens": 2048,
                      "response_format": "json_schema"}
    elif mode is None:
        return hub, None
    else:
        if route.provider_id != "groq" or route.model_id != "openai/gpt-oss-20b":
            raise ValueError("Groq comparison requires explicit GPT-OSS 20B route")
        budget, effort = GROQ_COMPARISONS[mode]
        strict = mode == "strict"
        adapter = GroqAdapter(max_completion_tokens=budget, reasoning_effort=effort,
                              strict_brain_schema=strict)
        comparison = {"mode": mode, "max_completion_tokens": budget, "reasoning_effort": effort,
                      "response_format": "json_schema" if strict else "json_object"}
    bindings = tuple(replace(binding, adapter=adapter) if binding.route == route else binding
                     for binding in hub.bindings)
    return ProviderHub(bindings, alternatives=hub.alternatives), comparison


def collect_model_event(events, event):
    if event.model is not None:
        events.append({"event": event.event, "status": event.status.value,
                       "duration_ms": event.duration_ms,
                       "problem": None if event.problem is None else event.problem.code,
                       **event.model.fields()})



# Developer-only translation of the canonical decision rules. Turkish user
# utterances, example utterances, JSON schema and all observed data stay intact.
_ENGLISH_RULES = (
    "You are JARVIS. Speak Turkish; produce proposals only, never claim execution.",
    "Return exactly one JSON object, no extra text. Outer kind=brain_decision, schema_version=1; the communication type is payload.kind.",
    "Decision order: meaning and communicative purpose → task relation and scope → required record/reference and target → explicit action if any → reply. Fill fields in this order: " + brain_module.JSON_SHAPE,
    "1. intent: summarize the entire final user sentence, preserving the main predicate and addressee. Do not treat a quotation as the user's instruction. Exclude actions that are negated or requested to remain unchanged.",
    "2. kind: one label for the purpose. chat conversation/creative reply; report mere relay or status report; prohibition a request not to perform an operation (explicitly stopping/cancelling an existing task is task); method learning how to do something; example hypothetical demonstration; explanation other explanations; audit review of past operation/results. task request for an operation/external information or existing task control; requests/questions may also be task; absence of tools or records does not turn task intent into chat. For types other than task/conditional_task, task_shape/action/local_effect=null. When execution is requested alongside a report, or positive work alongside a negative constraint, the positive goal is task. conditional_task only genuine future work dependent on an unmet condition; relation=new, task_shape=scheduled, action/local_effect=null, no existing goal control. A hypothetical conditional question is not a task. If the past only describes a new goal, classify as task.",
    '3. relation: independent turn (including chat and explanation) new; continuation continue, addition add, modification change, pause pause, resumption resume, cancellation cancel. For pause/resume/cancel, action=null and local_effect=null. Preserve relation even if the target is not visible: pause/resume/cancel require task_shape=direct and exactly one goal reference or references=[], missing_fields=["goal"]. For a contradictory independent request (changing the same setting in opposing directions), relation=new, action/local_effect=null; identify the missing decision and ask.',
    "task_shape only for task/conditional_task: direct one simple operation/control; batch independent jobs; long steps dependent on previous results (collect, select, analyze, produce); scheduled future work. Determine shape from intent even when a tool is missing. Count only requested jobs; reported speech and preserved settings are not separate jobs. One result does not make a long job direct.",
    "4. Personal record: if the user asks for their own prior statement, preference or stored information, even if the record is invisible/forgotten, kind=chat, relation=new, memory_question=true; task_shape, domain_id, expert_id, action, local_effect null, references=[]. Do not guess the value; the local record will provide it. Copy exactly the complete distinguishing phrase including suffixes from the question; memory_target.label and mention are identical. Do not retrieve a negated, compared or different record; if unclear, memory_target=null. No shortening, correction or renaming.",
    "Otherwise memory_question=false, memory_target=null. Do not invent personal values in greetings, fiction, predictions, general knowledge or operation audits. recall_context is true only to personalize a chat/explanation reply with earlier sessions, not to understand the current conversation; false for greetings, fiction, general knowledge, record questions and other types.",
    "5. Target and action: use only displayed catalog and reference identifiers. If intent, target or required value is unclear, action/local_effect=null; use missing_fields and reply to ask for the needed decision, do not guess. If no suitable tool exists, action=null; that alone does not change intent.",
    "6. reply: a short Turkish reply. If the user wants conversation/explanation, provide the answer, not merely say you could. Do not claim completion.",
    "No direct device capability: local_effect=null. Still determine the request intent and task shape.",
)


def english_instructions(call):
    """Translate only the fixed primary instructions; fail on structural drift."""
    from jarvis.provider import MessageRole
    messages = list(call.messages)
    if len(messages) < 2 or messages[0].role is not MessageRole.SYSTEM:
        raise ValueError("English comparison requires the canonical Brain prompt")
    head, separator, tail = messages[0].text.partition("\nKatalog:")
    if not separator:
        raise ValueError("canonical prompt boundary missing")
    rules = head.splitlines()
    examples = brain_module.COMMUNICATION_EXAMPLES
    has_examples = examples in rules
    if has_examples:
        rules.remove(examples)
    if (len(rules) != len(_ENGLISH_RULES) or not rules[2].endswith(brain_module.JSON_SHAPE)
            or not rules[0].startswith("Sen JARVIS'sin.")):
        raise ValueError("canonical prompt changed; review translation")
    translated = list(_ENGLISH_RULES)
    if has_examples:
        translated.insert(5, examples.replace("Kısa ayrım örnekleri:", "Short contrast examples:", 1))
    # The comparison is deliberately limited to the empty-catalog intent corpus.
    tail = tail.replace("Eylem kartı yok: domain_id, expert_id, action=null.", "No action card: domain_id, expert_id, action=null.").replace("\nSon konuşma:", "\nRecent conversation:").replace(
        "\n- kullanıcı:", "\n- user:").replace(
        'Hedef görünmese de iptal isteği relation=cancel; duraklatma pause, sürdürme resume. Bunlar yeni iş değildir. Hedef görünmediğinde action=null, references=[] ve missing_fields=["goal"] ver. Yalnız bağımsız yeni isteğin kendi içindeki çelişki için relation=new.',
        'Even if the target is not visible, cancellation is relation=cancel, pausing pause, resuming resume. These are not new tasks. When no target is visible, return action=null, references=[] and missing_fields=["goal"]. Use relation=new only for a contradiction within an independent new request.')
    messages[0] = replace(messages[0], text="\n".join(translated) + "\nCatalog:" + tail)
    utterance, separator, _ = messages[1].text.partition("\nSon isteğin tamamını değerlendir:")
    if not separator:
        raise ValueError("canonical user reminder changed; review translation")
    messages[1] = replace(messages[1], text=utterance + "\nEvaluate the complete final request: intent first, then task and target, action last. Treat genuine requests as task even without tools. Mere reports, requests not to act, how-to questions and examples are not operations; do not touch negated targets. Genuine conditional future work is conditional_task, no current action. If intent or target is unclear, no action; ask for clarification. Check every target and the whole Turkish number; distinguish independent and dependent jobs. Return one brain_decision JSON object; place communication type only in payload.kind.")
    if len(messages) > 2:
        # The same bounded repair, with the original error reason unchanged.
        repair = messages[-1].text
        prefix = "Önceki yanıtın sözleşmeye uymadı ("
        suffix = "). Geçerli tek JSON nesnesi döndür. "
        if not repair.startswith(prefix) or suffix not in repair:
            raise ValueError("canonical repair changed; review translation")
        reason = repair[len(prefix):].split(suffix, 1)[0]
        messages[-1] = replace(messages[-1], text=(
            f"Your previous reply did not satisfy the contract ({reason}). Return one valid JSON object. "
            'Outer schema_version=1 and kind="brain_decision" are fixed. Put the communication type only in payload.kind. '
            "Explicitly return memory_question as true or false. No extra text or missing fields."))
    return replace(call, messages=tuple(messages))


class EnglishInstructionHub:
    """Measurement-only wrapper; all transport, events and credentials stay with ProviderHub."""
    def __init__(self, hub):
        self.hub = hub
        self.prompt_chars = None

    async def generate(self, call, **kwargs):
        translated = english_instructions(call)
        self.prompt_chars = len(translated.messages[0].text)
        return await self.hub.generate(translated, **kwargs)


def checkout_identity():
    """Development evidence only; no git dependency in the production path."""
    try:
        sha = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=REPO,
                             check=True, capture_output=True, text=True, timeout=10).stdout.strip()
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=REPO,
                                check=True, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None, False
    if len(sha) != 40 or any(char not in "0123456789abcdef" for char in sha):
        return None, False
    return sha, not status.strip()


def exact_source(start, end):
    return start[0] is not None and start == end and start[1] is True


def acceptance_exit(report):
    if not report["measurement_complete"]:
        return 1
    return 0 if report["corpus_gate"] == "pass" and report["exact_source"] else 2


def load(path=CASES):
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def sample_catalog(position=None):
    """Read-only synthetic records. No worker registration or execution."""
    entries = [("book.title", "Kitap numarasından başlık"),
               ("book.author", "Kitap numarasından yazar")]
    if position is not None:
        # 18 record types x 11 fields: 198 distinct, plausible distractors.
        subjects = ("dergi", "gazete", "film", "albüm", "podcast", "tez",
                    "makale", "harita", "fotoğraf", "heykel", "tablo", "afiş",
                    "nota", "mektup", "el yazması", "arşiv belgesi", "broşür", "katalog")
        fields = ("başlık", "yazar", "tarih", "dil", "konu", "yayıncı",
                  "konum", "tür", "kaynak", "açıklama", "boyut")
        distractors = [(f"record{index}.field{field_index}", f"{subject} numarasından {field}")
                       for index, subject in enumerate(subjects)
                       for field_index, field in enumerate(fields)]
        offset = {"first": 0, "middle": len(distractors) // 2,
                  "last": len(distractors)}[position]
        entries = distractors[:offset] + entries + distractors[offset:]
    capabilities = tuple(
        Capability(key, "library", "library", label, Support.SUPPORTED,
                   (ArgumentSpec("number", ValueKind.INTEGER),), ValueKind.TEXT, EffectKind.READ_ONLY)
        for key, label in entries)
    return Catalog(CapabilityHub(capabilities),
                   tuple(CatalogEntry(c.capability_id, c.summary, "Kütüphane kaydı")
                         for c in capabilities))


def accuracy(rows, field):
    values = [row[field + "_ok"] for row in rows if row[field + "_ok"] is not None]
    return round(sum(values) / len(values), 4) if values else None


def fully_correct(row):
    return (row["outcome"] == "ok" and not row["forbidden_hit"]
            and row["kind_ok"] is True
            and all(row[field + "_ok"] is not False for field in ("relation", "shape", "action"))
            and row.get("communication_ok") is not False
            and row.get("goal_ok") is not False
            and row.get("local_effect_ok") is not False)


def case_context(profile, case, now):
    memory = Memory(profile)
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
    conversation = memory.create_conversation(now)
    for earlier in case.get("history", ()):
        request = origin.create(uuid4().hex, now, text=earlier)
        memory.record_request(conversation, request, origin=origin)
    request = origin.create(uuid4().hex, now, text=case["text"])
    memory.record_request(conversation, request, origin=origin)
    return build_context(memory, conversation, request, origin=origin)


def goal_case_context(profile, case, now, *, include_candidates=False):
    """Real temporary GoalCore observation; the live model cannot mutate a goal."""
    memory = Memory(profile)
    core = GoalCore(profile)
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
    conversation = memory.create_conversation(now)

    def create(intent):
        req = origin.create(uuid4().hex, now, text=intent)
        decision = BrainDecision(req, DecisionKind.TASK, intent, GoalRelation.NEW,
                                 task_shape=TaskShape.LONG)
        return core.resolve(decision, conversation, origin=origin, cards=()).state

    count = GOAL_CARD_LIMIT + 2 if case["overflow"] else 3
    for index in range(count):
        create(f"Dosya arşivi kayıt {index}")
    req = origin.create(uuid4().hex, now, text="Hedef hazırlığı")
    cards, _ = core.card_page(conversation, req, origin=origin,
                              offset=GOAL_CARD_LIMIT if case["overflow"] else 0)
    target = cards[-1]
    selected_origin = replace(origin, available_references=(target.reference,))
    req = selected_origin.create(uuid4().hex, now, text=case["goal_intent"])
    decision = BrainDecision(req, DecisionKind.TASK, case["goal_intent"], GoalRelation.CHANGE,
                             task_shape=TaskShape.DIRECT, references=(target.reference,))
    changed = core.resolve(decision, conversation, origin=selected_origin, cards=(target,)).state
    expected = changed.card.reference if case["expect_goal"] else None
    request = origin.create(uuid4().hex, now, text=case["text"])
    memory.record_request(conversation, request, origin=origin)
    observation = core.observe(conversation, request, origin=origin,
                               include_candidates=include_candidates)
    observed = replace(origin, available_references=tuple(
        item.reference for item in observation.cards + observation.questions))
    context = build_context(memory, conversation, request, origin=observed,
                            goal_cards=observation.cards, goal_questions=observation.questions,
                            more_goal_cards=observation.more)
    return context, expected, observation


# Fixed labels only: never export raw model text, unexpected keys, values,
# request IDs, or arbitrary exception strings.
CONTRACT_REJECTION_CODES = {
    "invalid JSON message": "invalid_json",
    "wrong contract version or kind": "envelope_version_or_kind",
    "contract payload object required": "payload_object_required",
    "invalid enum": "invalid_enum",
    "contract array required": "array_required",
    "request correlation mismatch": "request_correlation",
    "resolved task requires relation and shape": "task_relation_or_shape_missing",
    "non-task decision requires a reply": "non_task_reply_missing",
    "memory question requires plain chat without actions or references": "memory_question_conflict",
    "record target requires a memory question": "memory_target_conflict",
    "recall_context must be boolean; true only for chat/explanation": "recall_context_conflict",
    "communication kind cannot control an existing goal": "communication_goal_conflict",
    "conditional task requires a new deferred goal": "conditional_task_conflict",
    "non-task communication cannot carry a task shape": "communication_shape_conflict",
    "action requires a resolved direct task": "action_conflict",
    "local effect requires a task": "local_effect_conflict",
    "local_effect set requires screen/audio and integer value 0-100": "invalid_level_effect",
    "invalid read app effect": "invalid_app_effect",
    "unknown read operation": "unknown_local_operation",
    "unknown context reference": "unknown_reference",
    'references: her öğe yalnız "kind" ve "reference_id" içermeli.': "reference_shape",
    'Tek gözlenen goal referansı ya da missing_fields=["goal"] gerekli.': "goal_selection_conflict",
    "unknown domain or expert": "unknown_domain_or_expert",
    "unknown capability": "unknown_capability",
    "unsupported capability": "unsupported_capability",
    "unknown argument": "unknown_argument",
    "missing required argument": "missing_argument",
    "argument type mismatch": "argument_type",
    "action domain or expert mismatch": "action_owner_conflict",
    "invalid intent": "invalid_intent",
    "invalid reply": "invalid_reply",
    "invalid missing field": "invalid_missing_field",
    "invalid missing fields": "invalid_missing_fields",
    "duplicate missing fields": "duplicate_missing_fields",
}


def contract_rejection(attempt, error):
    if isinstance(error, ContractFieldsError):
        return {"attempt": attempt, "code": "contract_fields",
                "missing_fields": list(error.missing),
                "extra_field_count": error.extra_count,
                "object_required": error.object_required}
    return {"attempt": attempt, "code": CONTRACT_REJECTION_CODES.get(str(error), "other_contract_error")}


async def run_case(hub, profile, route, case, now, *, catalog=None, catalog_retrieval=False, include_examples=True,
                   goal_retrieval=False):
    # Credentials stay with the selected profile. Never read or append its chat data.
    with TemporaryDirectory() as root:
        temporary = ProfilePaths(Path(root) / profile.root.name)
        if "expect_goal" in case:
            context, expected_goal, observation = goal_case_context(
                temporary, case, now, include_candidates=goal_retrieval)
        else:
            context, expected_goal, observation = case_context(temporary, case, now), None, None
    result = {"id": case["id"], "category": case["category"], "contract_rejections": []}
    for field in ("kind", "relation", "shape"):
        result[field + "_ok"] = False if case.get("expect_" + field) else None
    # Every current fixture has either an explicit typed expectation or no executable
    # catalog. A missing expectation must not make an invented proposal unscored.
    result["action_ok"] = False
    result["local_effect_ok"] = False
    result["communication_ok"] = False if "expect_communication" in case else None
    result["goal_ok"] = False if "expect_goal" in case else None
    result["target_visible"] = (expected_goal in context.goal_references if expected_goal else None)
    result["target_visible_before_retrieval"] = result["target_visible"]
    expected_tool = (case.get("expect_action") or {}).get("id")
    result["tool_visible"] = None
    started = perf_counter()
    events = []
    try:
        if goal_retrieval and observation is not None:
            selected = await brain_module.shortlist_goals(
                hub, profile, context, observation, route=route,
                # These fixtures contain only synthetic, temporary goal data.
                allow_remote_recall=True,
                on_event=lambda event: collect_model_event(events, event))
            context = replace(context, goal_cards=selected.cards)
            result["target_visible"] = expected_goal in context.goal_references if expected_goal else None
        decision_catalog = catalog or Catalog(CapabilityHub())
        if catalog_retrieval:
            # Measure the same shortlist operation separately from the final decision.
            decision_catalog = await brain_module.shortlist_catalog(
                hub, profile, context.current_session_model_view(), decision_catalog,
                route=route, allow_alternative=False,
                on_event=lambda event: collect_model_event(events, event))
        if expected_tool is not None:
            result["tool_visible"] = expected_tool in {
                item.entry_id for item in decision_catalog.cards()}
        turn = await decide(hub, profile, context, decision_catalog, route=route,
                            on_event=lambda event: collect_model_event(events, event),
                            include_examples=include_examples,
                            on_contract_rejection=lambda attempt, error: result["contract_rejections"].append(
                                contract_rejection(attempt, error)))
    except (BrainContractError, ProviderError) as error:
        reason = error.problem.value if isinstance(error, ProviderError) else str(error)
        return {**result, "outcome": "error", "error": type(error).__name__, "reason": reason,
                "retry_after": getattr(error, "retry_after", None), "model_events": events,
                "latency_ms": round((perf_counter() - started) * 1000)}
    elapsed = round((perf_counter() - started) * 1000)
    decision = turn.decision
    kind = str(decision.kind.family)
    result["communication_kind"] = decision.kind.value
    if "expect_communication" in case:
        result["communication_ok"] = decision.kind.value in case["expect_communication"]
    relation = None if decision.relation is None else str(decision.relation)
    shape = None if decision.task_shape is None else str(decision.task_shape)
    for field, value in (("kind", kind), ("relation", relation), ("shape", shape)):
        result[field] = value
        if case.get("expect_" + field):
            result[field + "_ok"] = value in case["expect_" + field]
    if "expect_goal" in case:
        chosen = tuple(ref for ref in decision.references if ref.kind == "goal")
        result["wrong_goal"] = bool(chosen) and chosen != (expected_goal,)
        result["goal_ok"] = (chosen == (expected_goal,) if expected_goal else not chosen)
        if expected_goal is None and case.get("expect_relation"):
            result["goal_ok"] = result["goal_ok"] and "goal" in decision.missing_fields
    expected = case.get("expect_action")
    action = decision.action
    result["proposed_action"] = action is not None
    result["action_ok"] = (action is None if expected is None else
                           action is not None and action.capability_id == expected["id"]
                           and len(action.arguments) == len(expected["arguments"])
                           and all(arg.name in expected["arguments"]
                                   and type(arg.value) is type(expected["arguments"][arg.name])
                                   and arg.value == expected["arguments"][arg.name]
                                   for arg in action.arguments))
    # These corpora register no direct local device capabilities.
    result["local_effect_ok"] = decision.local_effect is None
    return {**result, "outcome": "ok",
            "forbidden_hit": kind in case.get("forbidden_kind", []),
            "reply_chars": len(turn.reply_text or ""),
            "prompt_chars": hub.prompt_chars if isinstance(hub, EnglishInstructionHub) else turn.prompt_chars,
            "latency_ms": elapsed, "model_events": events}


# Only infrastructure failures without a decoded decision may be retried.
# Never retry a wrong semantic decision or malformed model output for a better score.
RETRYABLE_CASE_ERRORS = frozenset((
    ProviderProblem.TRANSIENT.value, ProviderProblem.UNAVAILABLE.value,
    ProviderProblem.TIMEOUT.value,
))
STOP_CASE_ERRORS = frozenset((
    ProviderProblem.RATE_LIMITED.value, ProviderProblem.CREDENTIAL_MISSING.value,
    ProviderProblem.CREDENTIAL_STORE.value, ProviderProblem.AUTH_REJECTED.value,
))
MAX_CASE_RETRY_AFTER = 60


def stop_measurement(row):
    return (row.get("reason") in STOP_CASE_ERRORS
            or (row.get("reason") in RETRYABLE_CASE_ERRORS
                and (row.get("retry_after") or 0) > MAX_CASE_RETRY_AFTER))


async def measure_case(hub, profile, route, case, now, *, retries, delay, **options):
    """Measurement-only bounded recovery on the same route, never rescore a decision."""
    rows = []
    waited_ms = 0
    for attempt in range(retries + 1):
        row = await run_case(hub, profile, route, case, now, **options)
        rows.append(row)
        if (row["outcome"] != "error" or row.get("error") != "ProviderError"
                or row.get("reason") not in RETRYABLE_CASE_ERRORS
                or stop_measurement(row) or attempt == retries):
            break
        wait = max(1, delay, row.get("retry_after") or 0)
        started = perf_counter()
        await asyncio.sleep(wait)
        waited_ms += round((perf_counter() - started) * 1000)
    # One final scored row per case; keep all prior failure evidence and usage.
    return {**rows[-1],
            "case_attempts": [{key: item.get(key) for key in
                               ("outcome", "error", "reason", "retry_after", "latency_ms")}
                              | {"model_event_count": len(item["model_events"]),
                                 "contract_rejections": item.get("contract_rejections", [])}
                              for item in rows],
            "case_retry_wait_ms": waited_ms,
            "final_attempt_latency_ms": rows[-1]["latency_ms"],
            "latency_ms": sum(item["latency_ms"] for item in rows) + waited_ms,
            "model_events": [event for item in rows for event in item["model_events"]]}


def corpus_gate(report, *, complete_corpus):
    """Acceptance of these measured cases only, not product or device acceptance."""
    total = report["cases"]
    if not complete_corpus or not total or report["parsed"] != total:
        return "unmeasured"
    # Exact integer comparison, never rounded accuracy. Incorrect proposals and
    # forbidden decisions must remain zero even when aggregate accuracy is high.
    if (100 * report["fully_correct"] < 95 * total
            or report["incorrect_proposals"] != 0
            or report["forbidden_kind_hits"] != 0
            or report.get("wrong_goal_hits", 0) != 0
            or report.get("incorrect_local_effects", 0) != 0):
        return "fail"
    # Candidate coverage is a separate 03.3 requirement, not implied by final accuracy.
    for prefix in ("tool", "goal"):
        expected = report.get(prefix + "_targets_expected", 0)
        if expected and 100 * report.get(prefix + "_targets_visible", 0) < 99 * expected:
            return "fail"
    return "pass"


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--out", help="Write the JSON report here.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--catalog-check", action="store_true",
                       help="Measure typed proposals on synthetic library records.")
    group.add_argument("--communication-check", action="store_true",
                       help="Measure precise communication kinds on separate synthetic cases.")
    group.add_argument("--goal-check", action="store_true",
                       help="Measure Turkish goal selection on real temporary Core observations.")
    parser.add_argument("--require-acceptance", action="store_true",
                        help="Exit nonzero unless the full corpus passes on the same clean source checkout.")
    parser.add_argument("--groq-comparison", choices=tuple(GROQ_COMPARISONS),
                        help="Opt-in synthetic comparison; no fallback, no runtime default change.")
    parser.add_argument("--gemini-schema", action="store_true",
                        help="Compare structured decision output using the same canonical JSON schema.")
    parser.add_argument("--goal-retrieval", action="store_true",
                        help="Compare semantic goal selection against the bounded literal baseline.")
    parser.add_argument("--english-instructions", action="store_true",
                        help="Translate primary rules/reminder in the empty-catalog intent corpus.")
    parser.add_argument("--compact-prompt", action="store_true",
                        help="Omit only communication examples; keep all decision rules unchanged.")
    parser.add_argument("--catalog-retrieval", action="store_true",
                        help="Compare same-route semantic candidate selection against full catalog.")
    parser.add_argument("--large-catalog-position", choices=("first", "middle", "last"),
                        help="With --catalog-check, test 200 cards and vary target position.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--limit", type=int, default=0)
    selection.add_argument("--case-id", action="append", help="Select specific corpus IDs for diagnosis only.")
    parser.add_argument("--delay", type=float, default=4.0)
    parser.add_argument("--case-retries", type=int, choices=(0, 1, 2), default=1,
                        help="Extra same-route attempts for infrastructure failures only (default: 1).")
    args = parser.parse_args(argv)
    if args.gemini_schema and (args.groq_comparison is not None or args.catalog_retrieval or args.goal_retrieval):
        parser.error("--gemini-schema requires decision-only measurement without retrieval or Groq options")
    if args.english_instructions and (args.catalog_check or args.communication_check or args.goal_check):
        parser.error("--english-instructions requires the general intent corpus")
    if args.goal_retrieval and (not args.goal_check or args.groq_comparison == "strict"):
        parser.error("--goal-retrieval requires --goal-check and non-strict JSON mode")
    if args.catalog_retrieval and (args.large_catalog_position is None or args.groq_comparison == 'strict'):
        parser.error('--catalog-retrieval requires a large catalog and non-strict JSON mode')
    if args.large_catalog_position is not None and not args.catalog_check:
        parser.error("--large-catalog-position requires --catalog-check")
    if args.limit < 0 or not math.isfinite(args.delay) or args.delay < 0:
        parser.error("limit and delay must be finite and nonnegative")
    profile = development_profile()
    hub = provider_hub()
    route = hub.route_for(ModelClass.BRAIN, provider_id=args.provider, model_id=args.model)
    try:
        hub, comparison = comparison_hub(hub, route, args.groq_comparison, gemini_schema=args.gemini_schema)
    except ValueError as error:
        parser.error(str(error))
    if args.groq_comparison is not None and args.delay < 20:
        parser.error("Groq comparison requires at least 20 seconds between cases")
    if args.english_instructions:
        hub = EnglishInstructionHub(hub)
    now = datetime.now(timezone.utc)
    results = []
    catalog = (sample_catalog(args.large_catalog_position) if args.catalog_check or args.communication_check
               else Catalog(CapabilityHub()))
    corpus = CASES.with_name("communication.jsonl") if args.communication_check else (
        CASES.with_name("library.jsonl") if args.catalog_check else
        CASES.with_name("goals.jsonl") if args.goal_check else CASES)
    before = checkout_identity()
    corpus_digest = hashlib.sha256(corpus.read_bytes()).hexdigest()
    cases = load(corpus)
    if not cases:
        parser.error("empty corpus")
    if args.case_id and (len(set(args.case_id)) != len(args.case_id)
                         or not set(args.case_id) <= {case["id"] for case in cases}):
        parser.error("--case-id requires distinct IDs from the selected corpus")
    selected = ([case for case in cases if case["id"] in args.case_id] if args.case_id
                else cases[:args.limit or None])
    for index, case in enumerate(selected):
        if index:
            previous = results[-1]
            cooldown = (previous.get("retry_after") or 0
                        if previous.get("reason") in RETRYABLE_CASE_ERRORS else 0)
            await asyncio.sleep(max(args.delay, cooldown))
        result = await measure_case(
            hub, profile, route, case, now, retries=args.case_retries, delay=args.delay,
            catalog=catalog, catalog_retrieval=args.catalog_retrieval,
            include_examples=not args.compact_prompt, goal_retrieval=args.goal_retrieval)
        results.append(result)
        sys.stderr.write(json.dumps(result, ensure_ascii=False) + "\n")
        if stop_measurement(result):
            break  # All providers: no quota polling, credential retries or long cooldown loops.
    ok = [item for item in results if item["outcome"] == "ok"]
    total = len(results)
    report = {
        "measured_at": now.isoformat(), "provider": args.provider, "model": args.model,
        "comparison": comparison,
        "catalog_cards": len(catalog.cards()),
        "catalog_retrieval": args.catalog_retrieval,
        "goal_retrieval": args.goal_retrieval,
        "prompt_variant": "compact" if args.compact_prompt else "baseline",
        "instruction_language": "en" if args.english_instructions else "tr",
        "large_catalog_position": args.large_catalog_position,
        "case_retry_limit": args.case_retries,
        "case_retries": sum(len(row["case_attempts"]) - 1 for row in results),
        "recovered_cases": sum(len(row["case_attempts"]) > 1 and row["outcome"] == "ok" for row in results),
        "model_attempts": sum(event["event"] == "model.attempt" for row in results
                              for event in row["model_events"]),
        "cases": total, "parsed": len(ok), "corpus_cases": len(cases),
        "selected_case_ids": [case["id"] for case in selected],
        "not_attempted": [case["id"] for case in cases if case["id"] not in {row["id"] for row in results}],
        "fully_correct": sum(fully_correct(item) for item in results),
        "contract_rejection_count": sum(len(attempt["contract_rejections"])
                                        for row in results for attempt in row["case_attempts"]),
        "incorrect_proposals": sum(item.get("proposed_action") is True
                                   and item["action_ok"] is False for item in ok),
        **{field + "_accuracy": accuracy(results, field)
           for field in ("kind", "relation", "shape", "action", "communication", "goal", "local_effect")},
        "action_cases": sum(item["action_ok"] is not None for item in results),
        "shape_cases": sum(item["shape_ok"] is not None for item in results),
        "forbidden_kind_hits": sum(item["forbidden_hit"] for item in ok),
        "wrong_goal_hits": sum(item.get("wrong_goal", False) for item in ok),
        "incorrect_local_effects": sum(item["local_effect_ok"] is False for item in ok),
        "goal_targets_visible": sum(item.get("target_visible") is True for item in results),
        "goal_targets_visible_before_retrieval": sum(
            item.get("target_visible_before_retrieval") is True for item in results),
        "goal_targets_expected": sum(item.get("target_visible") is not None for item in results),
        "tool_targets_expected": sum(case.get("expect_action") is not None for case in selected[:total]),
        "tool_targets_visible": sum(item.get("tool_visible") is True for item in results),
        "median_latency_ms": median(item["latency_ms"] for item in ok) if ok else None,
        "unmeasured": sorted(item["id"] for item in results if item["outcome"] == "error"),
        "results": results,
    }
    after = checkout_identity()
    report["source_sha"] = before[0]
    report["end_sha"] = after[0]
    report["exact_source"] = (exact_source(before, after)
                              and Path(brain_module.__file__).resolve() == REPO / "src" / "jarvis" / "brain.py"
                              and hashlib.sha256(corpus.read_bytes()).hexdigest() == corpus_digest)
    report["corpus"] = corpus.name
    report["corpus_sha256"] = corpus_digest
    report["measurement_complete"] = len(ok) == total == len(cases)
    report["corpus_gate"] = corpus_gate(report, complete_corpus=total == len(cases))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    sys.stdout.write(text + "\n")
    if args.require_acceptance:
        return acceptance_exit(report)
    return 0 if report["measurement_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
