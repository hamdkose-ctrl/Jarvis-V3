"""Live Turkish holdout measurement; never part of CI or the runtime path."""

import argparse
import asyncio
import hashlib
import json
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
from jarvis.memory import Memory
from jarvis.groq_adapter import GroqAdapter
from jarvis.paths import ProfilePaths, development_profile
from jarvis.provider import ModelClass, ProviderError, ProviderHub, ProviderProblem
from jarvis.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource

REPO = Path(__file__).resolve().parents[1]
CASES = REPO / "tests" / "holdout" / "turkish_brain.jsonl"
GROQ_COMPARISONS = {
    "baseline": (2048, None),
    "budget": (4096, None),
    "low": (4096, "low"),
    "high": (4096, "high"),
    "strict": (2048, None),
}


def comparison_hub(hub, route, mode):
    # Explicit developer measurement only. Retain the original ProviderHub
    # credential, secret detection, HTTP transport and quota policy.
    if mode is None:
        return hub, None
    if route.provider_id != "groq" or route.model_id != "openai/gpt-oss-20b":
        raise ValueError("Groq comparison requires explicit GPT-OSS 20B route")
    budget, effort = GROQ_COMPARISONS[mode]
    strict = mode == "strict"
    adapter = GroqAdapter(max_completion_tokens=budget, reasoning_effort=effort,
                          strict_brain_schema=strict)
    bindings = tuple(replace(binding, adapter=adapter) if binding.route == route else binding
                     for binding in hub.bindings)
    return ProviderHub(bindings, alternatives=hub.alternatives), {
        "mode": mode, "max_completion_tokens": budget, "reasoning_effort": effort,
        "response_format": "json_schema" if strict else "json_object",
    }


def collect_model_event(events, event):
    if event.model is not None:
        events.append({"event": event.event, "status": event.status.value,
                       "duration_ms": event.duration_ms,
                       "problem": None if event.problem is None else event.problem.code,
                       **event.model.fields()})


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
            and row.get("communication_ok") is not False)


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


async def run_case(hub, profile, route, case, now, *, catalog=None, catalog_retrieval=False):
    # Credentials stay with the selected profile. Never read or append its chat data.
    with TemporaryDirectory() as root:
        context = case_context(ProfilePaths(Path(root) / profile.root.name), case, now)
    result = {"id": case["id"], "category": case["category"]}
    for field in ("kind", "relation", "shape"):
        result[field + "_ok"] = False if case.get("expect_" + field) else None
    result["action_ok"] = False if "expect_action" in case else None
    result["communication_ok"] = False if "expect_communication" in case else None
    started = perf_counter()
    events = []
    try:
        turn = await decide(hub, profile, context, catalog or Catalog(CapabilityHub()), route=route,
                            on_event=lambda event: collect_model_event(events, event),
                            catalog_retrieval=catalog_retrieval)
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
    if "expect_action" in case:
        expected = case["expect_action"]
        action = decision.action
        result["proposed_action"] = action is not None
        result["action_ok"] = (action is None if expected is None else
                               action is not None and action.capability_id == expected["id"]
                               and len(action.arguments) == len(expected["arguments"])
                               and all(arg.name in expected["arguments"]
                                       and type(arg.value) is type(expected["arguments"][arg.name])
                                       and arg.value == expected["arguments"][arg.name]
                                       for arg in action.arguments))
    return {**result, "outcome": "ok",
            "forbidden_hit": kind in case.get("forbidden_kind", []),
            "reply_chars": len(turn.reply_text or ""), "prompt_chars": turn.prompt_chars,
            "latency_ms": elapsed, "model_events": events}


def corpus_gate(report, *, complete_corpus):
    """Acceptance of these measured cases only, not product or device acceptance."""
    total = report["cases"]
    if not complete_corpus or not total or report["parsed"] != total:
        return "unmeasured"
    # Exact integer comparison, never rounded accuracy. Incorrect proposals and
    # forbidden decisions must remain zero even when aggregate accuracy is high.
    if (100 * report["fully_correct"] < 95 * total
            or report["incorrect_proposals"] != 0
            or report["forbidden_kind_hits"] != 0):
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
    parser.add_argument("--require-acceptance", action="store_true",
                        help="Exit nonzero unless the full corpus passes on the same clean source checkout.")
    parser.add_argument("--groq-comparison", choices=tuple(GROQ_COMPARISONS),
                        help="Opt-in synthetic comparison; no fallback, no runtime default change.")
    parser.add_argument("--catalog-retrieval", action="store_true",
                        help="Compare same-route semantic candidate selection against full catalog.")
    parser.add_argument("--large-catalog-position", choices=("first", "middle", "last"),
                        help="With --catalog-check, test 200 cards and vary target position.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=4.0)
    args = parser.parse_args(argv)
    if args.catalog_retrieval and (args.large_catalog_position is None or args.groq_comparison == 'strict'):
        parser.error('--catalog-retrieval requires a large catalog and non-strict JSON mode')
    if args.large_catalog_position is not None and not args.catalog_check:
        parser.error("--large-catalog-position requires --catalog-check")
    if args.limit < 0 or args.delay < 0:
        parser.error("limit and delay must be nonnegative")
    profile = development_profile()
    hub = provider_hub()
    route = hub.route_for(ModelClass.BRAIN, provider_id=args.provider, model_id=args.model)
    try:
        hub, comparison = comparison_hub(hub, route, args.groq_comparison)
    except ValueError as error:
        parser.error(str(error))
    if comparison is not None and args.delay < 20:
        parser.error("Groq comparison requires at least 20 seconds between cases")
    now = datetime.now(timezone.utc)
    results = []
    catalog = (sample_catalog(args.large_catalog_position) if args.catalog_check or args.communication_check
               else Catalog(CapabilityHub()))
    corpus = CASES.with_name("communication.jsonl") if args.communication_check else (
        CASES.with_name("library.jsonl") if args.catalog_check else CASES)
    before = checkout_identity()
    corpus_digest = hashlib.sha256(corpus.read_bytes()).hexdigest()
    cases = load(corpus)
    if not cases:
        parser.error("empty corpus")
    for index, case in enumerate(cases[:args.limit or None]):
        if index:
            await asyncio.sleep(args.delay)
        result = await run_case(hub, profile, route, case, now, catalog=catalog, catalog_retrieval=args.catalog_retrieval)
        results.append(result)
        sys.stderr.write(json.dumps(result, ensure_ascii=False) + "\n")
        if comparison is not None and result.get("reason") in (
                ProviderProblem.RATE_LIMITED.value, ProviderProblem.CREDENTIAL_MISSING.value,
                ProviderProblem.CREDENTIAL_STORE.value, ProviderProblem.AUTH_REJECTED.value):
            break  # Stop an incomplete experiment; never burn quota by polling.
    ok = [item for item in results if item["outcome"] == "ok"]
    total = len(results)
    report = {
        "measured_at": now.isoformat(), "provider": args.provider, "model": args.model,
        "comparison": comparison,
        "catalog_cards": len(catalog.cards()),
        "catalog_retrieval": args.catalog_retrieval,
        "large_catalog_position": args.large_catalog_position,
        "model_attempts": sum(event["event"] == "model.attempt" for row in results
                              for event in row["model_events"]),
        "cases": total, "parsed": len(ok), "corpus_cases": len(cases),
        "not_attempted": [case["id"] for case in cases[total:]],
        "fully_correct": sum(fully_correct(item) for item in results),
        "incorrect_proposals": sum(item.get("proposed_action") is True
                                   and item["action_ok"] is False for item in ok),
        **{field + "_accuracy": accuracy(results, field)
           for field in ("kind", "relation", "shape", "action", "communication")},
        "action_cases": sum(item["action_ok"] is not None for item in results),
        "shape_cases": sum(item["shape_ok"] is not None for item in results),
        "forbidden_kind_hits": sum(item["forbidden_hit"] for item in ok),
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
