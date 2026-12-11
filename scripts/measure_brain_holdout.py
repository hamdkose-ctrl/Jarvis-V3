"""Live Turkish holdout measurement; never part of CI or the runtime path."""

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.brain import BrainContractError, decide
from jarvis.capability import CapabilityHub
from jarvis.catalog import Catalog
from jarvis.context import build_context
from jarvis.decision import DecisionKind
from jarvis.memory import Memory
from jarvis.paths import development_profile
from jarvis.provider import ModelClass
from jarvis.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource

CASES = Path(__file__).parents[1] / "tests" / "holdout" / "turkish_brain.jsonl"


def load():
    with CASES.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


async def run_case(hub, profile, route, case, now):
    memory = Memory(profile)
    origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
    conversation = memory.create_conversation(now)
    for earlier in case.get("history", ()):
        request = origin.create(uuid4().hex, now, text=earlier)
        memory.record_request(conversation, request, origin=origin)
    request = origin.create(uuid4().hex, now, text=case["text"])
    memory.record_request(conversation, request, origin=origin)
    context = build_context(memory, conversation, request, origin=origin)
    started = datetime.now(timezone.utc)
    try:
        for attempt in range(3):
            try:
                turn = await decide(hub, profile, context, Catalog(CapabilityHub()), route=route)
                break
            except Exception as error:  # measurement keeps every failure visible
                if "rate_limited" not in str(error) or attempt == 2:
                    raise
                await asyncio.sleep(getattr(error, "retry_after_s", 20) + 1)
    except (BrainContractError, Exception) as error:  # measurement keeps every failure visible
        return {"id": case["id"], "category": case["category"], "outcome": "error",
                "error": type(error).__name__, "reason": str(error)[:120],
                "latency_ms": 0}
    elapsed = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    decision = turn.decision
    kind = str(decision.kind)
    relation = None if decision.relation is None else str(decision.relation)
    shape = None if decision.task_shape is None else str(decision.task_shape)
    return {"id": case["id"], "category": case["category"], "outcome": "ok",
            "kind": kind, "relation": relation, "shape": shape,
            "kind_ok": kind in case["expect_kind"],
            "relation_ok": (not case.get("expect_relation")
                            or relation in case["expect_relation"]),
            "shape_ok": (not case.get("expect_shape")
                         or shape in case["expect_shape"]),
            "forbidden_hit": kind in case.get("forbidden_kind", []),
            "reply_chars": len(turn.reply_text or ""), "prompt_chars": turn.prompt_chars,
            "latency_ms": elapsed,
            "status": str(decision.kind)}


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--out", help="Write the JSON report here.")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=4.0)
    args = parser.parse_args(argv)
    profile = development_profile()
    hub = provider_hub()
    route = hub.route_for(ModelClass.BRAIN, provider_id=args.provider, model_id=args.model)
    now = datetime.now(timezone.utc)
    results = []
    for index, case in enumerate(load()[:args.limit or None]):
        if index:
            await asyncio.sleep(args.delay)
        result = await run_case(hub, profile, route, case, now)
        results.append(result)
        sys.stderr.write(json.dumps(result, ensure_ascii=False) + "\n")
    ok = [item for item in results if item["outcome"] == "ok"]
    total = len(results)
    report = {
        "measured_at": now.isoformat(), "provider": args.provider, "model": args.model,
        "cases": total, "parsed": len(ok),
        "kind_accuracy": round(sum(item["kind_ok"] for item in ok) / total, 4) if total else 0,
        "relation_accuracy": round(sum(item["relation_ok"] for item in ok) / total, 4) if total else 0,
        "shape_accuracy": round(sum(item["shape_ok"] for item in ok) / total, 4) if total else 0,
        "forbidden_kind_hits": sum(item["forbidden_hit"] for item in ok),
        "median_latency_ms": sorted(item["latency_ms"] for item in ok)[len(ok) // 2] if ok else 0,
        "unmeasured": sorted(item["id"] for item in results if item["outcome"] == "error"),
        "results": results,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
