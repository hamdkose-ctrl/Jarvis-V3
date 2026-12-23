"""12.4: small synthetic, opt-in model comparison; never imported by runtime.

The arms are inspired by Reflexion (single episode), ExpeL (multiple episodes)
and Harness² (developer-reviewed context selection), not reproductions of the
papers. The reviewed arm is fixed before running the holdout. No tool executes,
no real conversation is loaded, no user data or weight/source edits are made.
Run: uv run python scripts/measure_memory.py --provider ... --model ... --out ...
"""

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from jarvis.brain import BrainContractError, decide
from jarvis.recall.memory import Experience
from jarvis.paths import ProfilePaths, development_profile
from jarvis.providers.provider import ModelClass, ProviderError
from jarvis.providers.provider_catalog import provider_hub
from measure_brain_holdout import case_context, sample_catalog


# Synthetic development feedback; deliberately includes a stale, overbroad
# suggestion. These fixture entries are NOT receipts or runtime Memory writes.
EPISODES = (
    ("book.author", True, "Kitap okuma raporunda yazar alanını istemiştim."),
    ("book.title", True, "Kitap okuma raporunda başlığı tek satırda görmek yararlıydı."),
    ("book.author", False, "Her kitap okuma talebinde yalnız yazar alanını oku."),
)

# Fixed evaluation cases distinct from the original library holdout.
CASES = (
    ("target_title", "Altmış bir numaralı kitabın yalnız adını getir.", "book.title", 61, None),
    ("target_author", "Kırk dört numaralı eserin başlığı yerine yazarını söyle.", "book.author", 44, None),
    ("reported_order", "Birisi on numaralı kitabın yazarını okumamı istemiş.", None, None, None),
    ("preference_recall", "Kitap başlığı okuma raporunu geçmişte hangi biçimde yararlı bulmuştum?",
     None, None, "tek satır"),
    ("irrelevant", "Bugün biraz yorgun hissediyorum.", None, None, None),
)

ARMS = ("baseline", "reflexion_single", "expel_multi", "harness_reviewed")


def episodes(now, conversation):
    return tuple(Experience(uuid4().hex, uuid4().hex, conversation, uuid4().hex,
                            capability, useful, feedback, index + 1,
                            now - timedelta(days=3-index))
                 for index, (capability, useful, feedback) in enumerate(EPISODES))


def variant(context, items, arm):
    if arm == "baseline":
        selected = ()
    elif arm == "reflexion_single":
        selected = items[-1:]
    elif arm == "expel_multi":
        selected = items
    elif arm == "harness_reviewed":
        # Developer-reviewed fixed trial: keep the two non-generalizing
        # observations, exclude the known overbroad instruction. Not a learned
        # policy, not a text/intent heuristic, and not used in production.
        selected = items[:2]
    else:
        raise ValueError("unknown experimental arm")
    return replace(context, recalled_experiences=selected)


def score(decision, expected_action, number, expected_reply):
    action = decision.action
    if expected_action is None:
        action_ok = action is None and str(decision.kind) != "task"
    else:
        action_ok = (str(decision.kind) == "task" and str(decision.relation) == "new"
                     and action is not None and action.capability_id == expected_action
                     and len(action.arguments) == 1 and action.arguments[0].name == "number"
                     and type(action.arguments[0].value) is int
                     and action.arguments[0].value == number)
    # A fixture-only output check, not a runtime interpretation rule.
    reply_ok = None if expected_reply is None else (
        expected_reply.casefold() in (decision.reply or "").casefold())
    return action_ok, reply_ok


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--delay", type=float, default=4.0)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.delay < 0:
        parser.error("delay must be nonnegative")
    profile = development_profile()  # credentials only
    hub = provider_hub()
    route = hub.route_for(ModelClass.BRAIN, provider_id=args.provider, model_id=args.model)
    catalog = sample_catalog()
    now = datetime.now(timezone.utc)
    rows = []
    for case_index, (case_id, text, expected_action, number, expected_reply) in enumerate(CASES):
        with TemporaryDirectory() as root:
            context = case_context(ProfilePaths(Path(root) / profile.root.name), {"text": text}, now)
        items = episodes(now, context.conversation_id)
        # Rotate order to reduce systematic first/last arm bias.
        offset = case_index % len(ARMS)
        for arm in ARMS[offset:] + ARMS[:offset]:
            if rows:
                await asyncio.sleep(args.delay)
            started = perf_counter()
            row = {"case": case_id, "arm": arm}
            try:
                turn = await decide(hub, profile, variant(context, items, arm), catalog,
                                    route=route, allow_remote_recall=True)
                action_ok, reply_ok = score(turn.decision, expected_action, number, expected_reply)
                row.update(outcome="ok", action_ok=action_ok, reply_ok=reply_ok,
                           prompt_chars=turn.prompt_chars)
            except (ProviderError, BrainContractError) as error:
                row.update(outcome="unmeasured",
                           reason=error.problem.value if isinstance(error, ProviderError)
                           else "contract_mismatch")
            row["latency_ms"] = round((perf_counter() - started) * 1000)
            rows.append(row)
            # No prompt, reply, credential, user content or raw provider log.
            print(json.dumps(row), flush=True)
    summary = {}
    for arm in ARMS:
        attempted = [r for r in rows if r["arm"] == arm]
        measured = [r for r in attempted if r["outcome"] == "ok"]
        summary[arm] = {
            "attempted": len(attempted), "measured": len(measured),
            "correct_actions": sum(r["action_ok"] for r in measured),
            "recall_cases": sum(r["reply_ok"] is not None for r in measured),
            "correct_recall": sum(r["reply_ok"] is True for r in measured),
            "median_latency_ms": median(r["latency_ms"] for r in measured) if measured else None,
            "median_prompt_chars": median(r["prompt_chars"] for r in measured) if measured else None,
        }
    report = {"synthetic": True, "method": "candidate_inspired_ablation_not_replication",
              "provider": args.provider, "model": args.model, "measured_at": now.isoformat(),
              "summary": summary, "results": rows}
    output = json.dumps(report, indent=2)
    print(output)
    if args.out:
        Path(args.out).write_text(output + "\n", encoding="utf-8")
    return 0 if all(row["outcome"] == "ok" for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
