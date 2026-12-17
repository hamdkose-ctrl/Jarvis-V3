"""Synthetic decision-only experiment; no runtime route or execution authority."""
import argparse
import asyncio
import hashlib
import json
import math
from datetime import datetime, timezone
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import sys

from jarvis.credentials import CredentialError, ProfileSecrets
from jarvis.paths import ProfilePaths, development_profile
from pathlib import Path
from jarvis.decision import DecisionKind, GoalRelation, TaskShape
from jarvis.provider import ProviderError
from jarvis.provider_http import post_json, valid_bearer
import measure_brain_holdout as brain_measurement
from measure_brain_holdout import (CASES, checkout_identity, exact_source, load, accuracy,
                                   sample_catalog, goal_case_context, GOAL_CARD_LIMIT)

ROUTES = {
    "nvidia": ("https://integrate.api.nvidia.com/v1/systemone",
               "nvidia/nemotron-3.5-decision-8b"),
    "openrouter": ("https://openrouter.ai/api/v1/decisions",
                   "nvidia/nemotron-3.5-decision-8b:free"),
}
CORPUS_SHA = "03fff0079d67b2442db82357664734c3c9e8ab1d2489f9fc8a64c22de8dc1093"

# The option keys come from the shared enums. Definitions describe the task
# rather than naming holdout examples or giving their expected answers.
KIND = {
    DecisionKind.CHAT: "Sohbet, selam, yaratıcı yanıt veya kişisel kayıt sorusu.",
    DecisionKind.REPORT: "Kullanıcı yalnız bilgi, durum veya başka birinin sözünü aktarıyor; uygulama istemiyor.",
    DecisionKind.PROHIBITION: "Yeni bir işlemi yapmama isteği; mevcut işi iptal etme değil.",
    DecisionKind.METHOD: "Bir işlemin nasıl yapılacağını öğrenme; uygulama isteği değil.",
    DecisionKind.EXAMPLE: "Varsayımsal gösterim veya örnek; gerçek işlem değil.",
    DecisionKind.EXPLANATION: "Diğer açıklama veya genel bilgi.",
    DecisionKind.AUDIT: "Kullanıcının veya JARVIS'in geçmiş iş, sonuç veya durumunu sorgulama.",
    DecisionKind.TASK: "Gerçek işlem, dış bilgi alma veya mevcut işi kontrol etme isteği; araç yokluğu niyeti değiştirmez.",
    DecisionKind.CONDITIONAL_TASK: "Gerçek bir gelecek işini henüz gerçekleşmemiş koşula bağlama.",
}
RELATION = {
    GoalRelation.NEW: "Önceki görevi değiştirmeyen bağımsız istek veya sohbet.",
    GoalRelation.CONTINUE: "Önceki iş veya kaynağa devam.",
    GoalRelation.ADD: "Önceki işe yeni bir hedef ekleme.",
    GoalRelation.CHANGE: "Önceki isteğin kapsamını veya ayarını değiştirme.",
    GoalRelation.PAUSE: "Mevcut işi duraklatma.",
    GoalRelation.RESUME: "Duraklatılmış işi sürdürme.",
    GoalRelation.CANCEL: "Mevcut işi iptal etme.",
}
SHAPE = {
    TaskShape.DIRECT: "Tek basit işlem veya mevcut iş kontrolü.",
    TaskShape.BATCH: "Birden fazla bağımsız işlem.",
    TaskShape.LONG: "Önceki adımın sonucuna bağlı inceleme, seçim, hesaplama veya çıktı üretimi.",
    TaskShape.SCHEDULED: "İleri zaman veya koşula bağlı gerçek iş.",
    "none": "İş yürütme talebi olmayan sohbet, açıklama, aktarım veya denetim.",
}
assert set(KIND) == set(DecisionKind) and set(RELATION) == set(GoalRelation)
assert set(SHAPE) == set(TaskShape) | {"none"}


def questions():
    return {
        name: {"type": "choice", "instructions": instruction,
               "criteria": {str(key): value for key, value in criteria.items()}}
        for name, instruction, criteria in (
            ("kind", "Son kullanıcı sözünün gerçek iletişim amacını seç; aktarılan sözü kullanıcının emri sayma.", KIND),
            ("relation", "Son kullanıcı sözünün önceki işle veya kaynakla ilişkisini seç.", RELATION),
            ("shape", "Yalnız gerçek istenen işi değerlendir; iş yoksa none seç.", SHAPE),
        )
    }


def payload(case, provider, *, question_set=None):
    # Never send expected answers, case IDs, user memory or device state.
    state = {"previous_user_utterances": case.get("history", []),
             "latest_user_utterance": case["text"]}
    result = {"model": ROUTES[provider][1], "state": state,
              "questions": questions() if question_set is None else question_set}
    if provider == "nvidia":
        # The hosted NVIDIA API specifically requires a text state.
        result["state"] = json.dumps(state, ensure_ascii=False)
    else:
        result["provider"] = {"allow_fallbacks": False}
    return result


def probability(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def decode(response, provider, *, question_set=None):
    if type(response) is not dict or response.get("model") != ROUTES[provider][1]:
        raise ValueError("unexpected model")
    usage = response.get("usage")
    if type(usage) is not dict:
        raise ValueError("missing usage")
    if provider == "openrouter":
        if not probability(usage.get("cost")) or usage["cost"] != 0:
            raise ValueError("free route cost not confirmed")
    elif any(type(usage.get(field)) is not int or usage[field] < 0
             for field in ("input_tokens", "output_tokens")):
        # NVIDIA preview reports token usage, not a monetary cost.
        raise ValueError("invalid token usage")
    if "cost" in usage and (not probability(usage["cost"]) or usage["cost"] != 0):
        raise ValueError("unexpected cost")
    answers = response.get("answers")
    expected = questions() if question_set is None else question_set
    if type(answers) is not dict or set(answers) != set(expected):
        raise ValueError("missing or unexpected answer")
    result = {}
    for field, question in expected.items():
        answer = answers[field]
        if type(answer) is not dict or answer.get("type") != "choice":
            raise ValueError("unanswered choice")
        options = question["criteria"]
        choice = answer.get("choice")
        probs = answer.get("probabilities")
        if (type(choice) is not str or choice not in options or type(probs) is not dict
                or set(probs) != set(options) or not all(probability(v) for v in probs.values())
                or abs(sum(probs.values()) - 1) > .01
                or probs[choice] != max(probs.values())):
            raise ValueError("invalid choice distribution")
        ranked = sorted(probs.values(), reverse=True)
        result[field] = choice
        result[field + "_probability"] = probs[choice]
        result[field + "_margin"] = ranked[0] - ranked[1]
        result[field + "_probabilities"] = probs
    return result


def score(case, values):
    kind = DecisionKind(values["kind"])
    family = kind.family.value
    relation = values["relation"]
    shape = values["shape"]
    # Unscored task shapes (pause/cancel) are not turned into artificial passes.
    shape_ok = shape in case["expect_shape"] if case.get("expect_shape") else None
    consistent = (shape == "none" if not kind.is_task else shape != "none")
    if kind is DecisionKind.CONDITIONAL_TASK:
        consistent = consistent and shape == "scheduled" and relation == "new"
    if not kind.is_task:
        consistent = consistent and relation in ("new", "continue")
    return {"id": case["id"], "category": case["category"], **values,
            "family": family, "kind_ok": family in case["expect_kind"],
            "relation_ok": relation in case["expect_relation"],
            "shape_ok": shape_ok, "consistent": consistent,
            "forbidden_hit": family in case.get("forbidden_kind", []), "outcome": "ok"}


def correct(row):
    return (row["outcome"] == "ok" and row["kind_ok"] and row["relation_ok"]
            and row["shape_ok"] is not False and row["consistent"] and not row["forbidden_hit"])


async def measure(case, key, provider):
    started = perf_counter()
    try:
        response = await post_json(ROUTES[provider][0], payload(case, provider),
                                   timeout=60, credential=key)
        row = score(case, decode(response, provider))
        row["usage"] = {field: response["usage"][field]
                        for field in ("input_tokens", "output_tokens", "cost")
                        if type(response["usage"].get(field)) in (int, float)
                        and math.isfinite(response["usage"][field])}
    except ProviderError as error:
        row = {"id": case["id"], "category": case["category"], "outcome": "error",
               "reason": error.problem.value, "retry_after": error.retry_after}
    except ValueError:
        row = {"id": case["id"], "category": case["category"], "outcome": "error",
               "reason": "invalid_decision_response"}
    return {**row, "latency_ms": round((perf_counter() - started) * 1000)}


# Reuse the existing synthetic fixtures, with pinned Git blob content. The
# extra relevance labels are evaluation-only, never included in a request.
RETRIEVAL_CORPORA = {
    "catalog": ("library.jsonl", "46e0f55841d3ca64521821a805690b2fc0918bf4"),
    "goals": ("goals.jsonl", "3bb2235e81ad92249434b8386060b6b2f39f0139"),
}
MULTI_RELEVANCE = {
    "library-4": {"book.title", "book.author"},
    "library-5": {"book.author"},
    "library-fresh-5": {"book.title", "book.author"},
}
GROUP_SIZE = 20
NONE = "none"


def reviewed_retrieval_corpus(path, expected):
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == expected


def retrieval_fixture(case, scope, position):
    if scope == "catalog":
        catalog = sample_catalog(position)
        cards = [(card.entry_id, card.title + " " + card.summary) for card in catalog.cards()]
        action = case.get("expect_action")
        expected = {action["id"]} if action is not None else MULTI_RELEVANCE.get(case["id"], set())
        return cards, expected
    with TemporaryDirectory() as root:
        context, target, observation = goal_case_context(
            ProfilePaths(Path(root) / "default"), case, datetime.now(timezone.utc),
            include_candidates=True)
        cards = observation.candidates or observation.cards
        return ([(card.reference.reference_id, card.intent + " | " + card.lifecycle.value)
                 for card in cards], {target.reference_id} if target is not None else set())


def retrieval_questions(cards):
    # The hosted option limit is not assumed to equal the checkpoint limit.
    # Use bounded groups, with an explicit no-relevant-candidate option.
    # Anonymous keys also make this independent of provider-specific ID syntax.
    if not cards or len({key for key, _ in cards}) != len(cards):
        raise ValueError("empty or duplicate candidates")
    aliases = {f"c{i:03}": key for i, (key, _) in enumerate(cards)}
    question_set = {}
    for offset in range(0, len(cards), GROUP_SIZE):
        criteria = {f"c{i:03}": cards[i][1]
                    for i in range(offset, min(offset + GROUP_SIZE, len(cards)))}
        criteria[NONE] = "Bu grupta açıkça ilgili aday yok veya tek bir ilgili aday belirlenemiyor."
        question_set[f"group{offset // GROUP_SIZE}"] = {
            "type": "choice",
            "instructions": ("Kullanıcının gerçek isteğine anlamsal olarak en ilgili adayı bul. "
                             "Alıntı, olumsuzlanan hedef ve yöntem sorusu işlem isteği değildir. "
                             "Belirsizse veya ilgili aday yoksa none seç; işlem yapma."),
            "criteria": criteria,
        }
    return question_set, aliases


def candidate_ranking(values, question_set, aliases):
    # Group-normalized probabilities are not calibrated cross-group scores.
    # Odds relative to the local none option are an experimental ranking
    # heuristic only, never a permission or final target selection.
    ranked = []
    group_winners = 0
    for name in question_set:
        probs = values[name + "_probabilities"]
        group_winners += values[name] != NONE
        for alias, value in probs.items():
            if alias != NONE:
                ranked.append((value / max(probs[NONE], 1e-12), alias))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [aliases[alias] for _, alias in ranked], group_winners


def retrieval_score(values, question_set, aliases, expected):
    ranked, group_winners = candidate_ranking(values, question_set, aliases)
    ranks = {key: i + 1 for i, key in enumerate(ranked)}
    if not expected <= ranks.keys():
        raise ValueError("expected candidate outside fixture")
    target_ranks = sorted(ranks[key] for key in expected)
    shortlist = set(ranked[:GOAL_CARD_LIMIT]) if group_winners else set()
    return {"candidate_count": len(aliases), "groups": len(question_set),
            "group_winners": group_winners, "expected_targets": len(expected),
            "target_ranks": target_ranks, "retained_targets": len(shortlist & expected),
            "shortlist_size": len(shortlist),
            "all_targets_retained": expected <= shortlist if expected else None,
            "top1_correct": target_ranks == [1] and bool(group_winners) if len(expected) == 1 else None,
            "abstained": not group_winners,
            "no_target_ok": not group_winners if not expected else None}


async def retrieve(case, key, provider, cards):
    question_set, aliases = retrieval_questions(cards)
    response = await post_json(ROUTES[provider][0], payload(case, provider, question_set=question_set),
                               timeout=60, credential=key)
    values = decode(response, provider, question_set=question_set)
    usage = {field: response["usage"][field] for field in ("input_tokens", "output_tokens", "cost")
             if field in response["usage"]}
    return values, question_set, aliases, usage


async def measure_retrieval(case, key, provider, scope, position):
    started = perf_counter()
    try:
        cards, expected = retrieval_fixture(case, scope, position)
        values, question_set, aliases, usage = await retrieve(case, key, provider, cards)
        row = {"outcome": "ok", **retrieval_score(values, question_set, aliases, expected),
               "usage": usage}
    except ProviderError as error:
        row = {"outcome": "error", "reason": error.problem.value, "retry_after": error.retry_after}
    except ValueError:
        row = {"outcome": "error", "reason": "invalid_retrieval_response"}
    return {"id": case["id"], "category": case["category"], **row,
            "latency_ms": round((perf_counter() - started) * 1000)}


def candidate_catalog(catalog, ranked, group_winners):
    # Abstention is not proof that no tool exists. Preserve the full observed
    # catalog, rather than denying the final Brain access to a possible tool.
    if not group_winners:
        return catalog
    ids = set(ranked[:brain_measurement.brain_module.MAX_CARDS])
    if not ids or not ids <= {card.entry_id for card in catalog.cards()}:
        raise ValueError("invalid candidate subset")
    return brain_measurement.Catalog(
        brain_measurement.CapabilityHub(tuple(cap for cap in catalog.hub.capabilities
                                             if cap.capability_id in ids)),
        tuple(card for card in catalog.cards() if card.entry_id in ids),
        bind_input=catalog.bind_input)


async def compare_arm(case, key, provider, catalog, hub, profile, route, now, *, assisted):
    started = perf_counter()
    row = {"id": case["id"], "arm": "nemotron_gemini" if assisted else "gemini_full",
           "retrieval_usage": None, "retrieval_ms": None, "abstention_preserved_full": False}
    selected = catalog
    if assisted:
        try:
            cards = [(card.entry_id, card.title + " " + card.summary) for card in catalog.cards()]
            values, questions_, aliases, usage = await retrieve(case, key, provider, cards)
            ranked, winners = candidate_ranking(values, questions_, aliases)
            selected = candidate_catalog(catalog, ranked, winners)
            row.update(retrieval_usage=usage, retrieval_ms=round((perf_counter() - started) * 1000),
                       abstention_preserved_full=not winners, group_winners=winners)
        except ProviderError as error:
            return {**row, "outcome": "error", "reason": error.problem.value,
                    "retry_after": error.retry_after, "latency_ms": round((perf_counter() - started) * 1000)}
        except ValueError:
            return {**row, "outcome": "error", "reason": "invalid_retrieval_response",
                    "latency_ms": round((perf_counter() - started) * 1000)}
    _, expected = retrieval_fixture(case, "catalog", None)
    visible = {card.entry_id for card in selected.cards()}
    row.update(catalog_cards=len(visible), expected_targets=len(expected),
               retained_targets=len(expected & visible))
    # Reuse canonical full decision measurement; no effect, no second Brain.
    decision = await brain_measurement.run_case(hub, profile, route, case, now, catalog=selected)
    row.update(decision)
    row["brain_latency_ms"] = decision["latency_ms"]
    row["latency_ms"] = round((perf_counter() - started) * 1000)
    return row


def summarize_arm(rows):
    ok = [row for row in rows if row["outcome"] == "ok"]
    calls = [event for row in rows for event in row.get("model_events", [])
             if event["event"] == "model.attempt"]
    def usage_totals(items):
        return {field: {"reported_total": sum(item[field] for item in items
                                               if item and type(item.get(field)) is int),
                        "reported_calls": sum(bool(item) and type(item.get(field)) is int for item in items),
                        "calls": len(items)}
                for field in ("input_tokens", "output_tokens")}
    return {"cases": len(rows), "parsed": len(ok),
            "fully_correct": sum(brain_measurement.fully_correct(row) for row in ok),
            "forbidden_kind_hits": sum(row["forbidden_hit"] for row in ok),
            "incorrect_proposals": sum(row.get("proposed_action") is True and not row["action_ok"] for row in ok),
            "incorrect_local_effects": sum(not row["local_effect_ok"] for row in ok),
            "expected_targets": sum(row.get("expected_targets", 0) for row in rows),
            "retained_targets": sum(row.get("retained_targets", 0) for row in rows),
            "abstention_preserved_full": sum(row["abstention_preserved_full"] for row in rows),
            "median_latency_ms": median(row["latency_ms"] for row in ok) if ok else None,
            "median_catalog_cards": median(row["catalog_cards"] for row in ok) if ok else None,
            "gemini_usage": usage_totals([event.get("usage") for event in calls]),
            "retrieval_usage": usage_totals([row["retrieval_usage"] for row in rows
                                             if row["arm"] == "nemotron_gemini"])}


async def compare_gemini(args, cases, selected_cases, corpus, digest, before, key):
    profile = development_profile()
    hub = brain_measurement.provider_hub()
    route = hub.route_for(brain_measurement.ModelClass.BRAIN, provider_id="gemini",
                          model_id="gemini-3.5-flash-lite")
    catalog = sample_catalog(args.catalog_position)
    now = datetime.now(timezone.utc)
    rows = {"gemini_full": [], "nemotron_gemini": []}
    count = 0
    stopped = False
    for index, case in enumerate(selected_cases):
        # Alternate A/B order to reduce temporal/provider bias. Delays between
        # arms are deliberately excluded from measured pipeline latency.
        for assisted in ((False, True) if index % 2 == 0 else (True, False)):
            if count:
                await asyncio.sleep(args.delay)
            row = await compare_arm(case, key, args.provider, catalog, hub, profile, route,
                                    now, assisted=assisted)
            rows[row["arm"]].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            count += 1
            if row["outcome"] != "ok" and (not row.get("model_events") or
                                            brain_measurement.stop_measurement(row)):
                stopped = True
                break
        if stopped:
            break
    after = checkout_identity()
    exact = (exact_source(before, after) and hashlib.sha256(corpus.read_bytes()).hexdigest() == digest
             and Path(brain_measurement.brain_module.__file__).resolve()
             == brain_measurement.REPO / "src" / "jarvis" / "brain.py")
    summaries = {name: summarize_arm(items) for name, items in rows.items()}
    complete = exact and all(item["parsed"] == len(cases) for item in summaries.values())
    report = {"scope": "paired_synthetic_catalog_comparison", "provider": args.provider,
              "model": ROUTES[args.provider][1], "brain_model": route.model_id,
              "catalog_position": args.catalog_position, "corpus_sha256": digest,
              "source_sha": before[0], "end_sha": after[0], "exact_source": exact,
              "corpus_cases": len(cases), "arms": summaries, "measurement_complete": complete,
              "brain_acceptance": "unmeasured"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if complete else 1


def stored_key(provider):
    key = ProfileSecrets(development_profile()).read(provider)
    if key is None or not valid_bearer(key):
        raise CredentialError("missing_or_invalid_experiment_key")
    return key


async def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(ROUTES), default="nvidia")
    parser.add_argument("--delay", type=float, default=30)
    parser.add_argument("--retrieval", choices=tuple(RETRIEVAL_CORPORA))
    parser.add_argument("--catalog-position", choices=("first", "middle", "last"), default="middle")
    parser.add_argument("--compare-gemini", action="store_true",
                        help="paired full catalog vs Nemotron-assisted Gemini decision comparison")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--case-id", action="append")
    mode.add_argument("--configure-key", action="store_true",
                      help="save or replace the provider key in the existing Windows profile store")
    args = parser.parse_args(argv)
    if args.configure_key:
        from jarvis.__main__ import configure_free
        try:
            return configure_free(development_profile(), args.provider)
        except (CredentialError, RuntimeError):
            print("Credential configuration failed.", file=sys.stderr)
            return 1
    if args.compare_gemini and args.retrieval != "catalog":
        parser.error("--compare-gemini requires --retrieval catalog")
    if not math.isfinite(args.delay) or args.delay < 4:
        parser.error("delay must be finite and at least four seconds")
    before = checkout_identity()
    # Pin the reviewed synthetic corpus before any network call. No arbitrary
    # input file or profile data is accepted by this experiment.
    corpus = CASES
    if args.retrieval:
        filename, blob = RETRIEVAL_CORPORA[args.retrieval]
        corpus = CASES.with_name(filename)
        reviewed = reviewed_retrieval_corpus(corpus, blob)
    else:
        reviewed = hashlib.sha256(corpus.read_bytes()).hexdigest() == CORPUS_SHA
    digest = hashlib.sha256(corpus.read_bytes()).hexdigest()
    if not before[1] or not reviewed:
        parser.error("clean checkout and reviewed synthetic corpus required")
    cases = load(corpus)
    ids = {case["id"] for case in cases}
    selected = set(args.case_id or ids)
    if not selected <= ids or (args.case_id and len(selected) != len(args.case_id)):
        parser.error("unknown or repeated case ID")
    selected_cases = [case for case in cases if case["id"] in selected]
    try:
        key = stored_key(args.provider)
    except (CredentialError, RuntimeError):
        print(f"Saved provider key unavailable. Run with --provider {args.provider} --configure-key.",
              file=sys.stderr)
        return 1
    if args.compare_gemini:
        return await compare_gemini(args, cases, selected_cases, corpus, digest, before, key)
    rows = []
    for index, case in enumerate(selected_cases):
        if index:
            await asyncio.sleep(args.delay)
        row = (await measure_retrieval(case, key, args.provider, args.retrieval, args.catalog_position)
               if args.retrieval else await measure(case, key, args.provider))
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        # No resampling semantic errors. Stop on API, quota, or protocol failure.
        if row["outcome"] != "ok":
            break
    ok = [row for row in rows if row["outcome"] == "ok"]
    after = checkout_identity()
    exact = exact_source(before, after) and hashlib.sha256(corpus.read_bytes()).hexdigest() == digest
    complete = len(ok) == len(cases) and exact
    if args.retrieval:
        target_cases = [r for r in ok if r["expected_targets"]]
        no_target = [r for r in ok if not r["expected_targets"]]
        singles = [r for r in target_cases if r["expected_targets"] == 1]
        report = {"provider": args.provider, "model": ROUTES[args.provider][1],
                  "scope": args.retrieval + "_candidate_ranking_only",
                  "corpus_sha256": digest, "source_sha": before[0], "end_sha": after[0],
                  "exact_source": exact, "catalog_position": args.catalog_position if args.retrieval == "catalog" else None,
                  "cases": len(rows), "parsed": len(ok), "corpus_cases": len(cases),
                  "target_cases": len(target_cases),
                  "all_targets_retained_cases": sum(r["all_targets_retained"] for r in target_cases),
                  "expected_targets": sum(r["expected_targets"] for r in target_cases),
                  "retained_targets": sum(r["retained_targets"] for r in target_cases),
                  "single_target_cases": len(singles),
                  "top1_correct_cases": sum(r["top1_correct"] for r in singles),
                  "no_unique_target_cases": len(no_target),
                  "abstained_cases": sum(r["no_target_ok"] for r in no_target),
                  "median_latency_ms": median(r["latency_ms"] for r in ok) if ok else None,
                  "measurement_complete": complete, "brain_acceptance": "unmeasured"}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if complete else 1
    passed = (complete and sum(map(correct, ok)) / len(cases) >= .95
              and not any(row["forbidden_hit"] or not row["consistent"] for row in ok))
    report = {"provider": args.provider, "model": ROUTES[args.provider][1],
              "scope": "classification_only", "corpus_sha256": digest,
              "source_sha": before[0], "end_sha": after[0], "exact_source": exact,
              "cases": len(rows), "parsed": len(ok), "corpus_cases": len(cases),
              "fully_correct_classification": sum(map(correct, ok)),
              "kind_accuracy": accuracy(ok, "kind"), "relation_accuracy": accuracy(ok, "relation"),
              "shape_accuracy": accuracy(ok, "shape"),
              "forbidden_kind_hits": sum(row["forbidden_hit"] for row in ok),
              "inconsistent_answers": sum(not row["consistent"] for row in ok),
              "median_latency_ms": median(row["latency_ms"] for row in ok) if ok else None,
              "classification_gate": "pass" if passed else "fail" if complete else "unmeasured",
              "brain_acceptance": "unmeasured",
              "not_attempted": [case["id"] for case in cases if case["id"] not in {r["id"] for r in rows}]}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 2 if complete else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
