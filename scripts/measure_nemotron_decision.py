"""Synthetic decision-only experiment; no runtime route or execution authority."""
import argparse
import asyncio
import hashlib
import json
import math
from statistics import median
from time import perf_counter
import sys

from jarvis.credentials import CredentialError, ProfileSecrets
from jarvis.paths import development_profile
from jarvis.decision import DecisionKind, GoalRelation, TaskShape
from jarvis.provider import ProviderError
from jarvis.provider_http import post_json, valid_bearer
from measure_brain_holdout import CASES, checkout_identity, exact_source, load, accuracy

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


def payload(case, provider):
    # Never send expected answers, case IDs, user memory or device state.
    state = {"previous_user_utterances": case.get("history", []),
             "latest_user_utterance": case["text"]}
    result = {"model": ROUTES[provider][1], "state": state, "questions": questions()}
    if provider == "nvidia":
        # The hosted NVIDIA API specifically requires a text state.
        result["state"] = json.dumps(state, ensure_ascii=False)
    else:
        result["provider"] = {"allow_fallbacks": False}
    return result


def probability(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def decode(response, provider):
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
    expected = questions()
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


def stored_key(provider):
    key = ProfileSecrets(development_profile()).read(provider)
    if key is None or not valid_bearer(key):
        raise CredentialError("missing_or_invalid_experiment_key")
    return key


async def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(ROUTES), default="nvidia")
    parser.add_argument("--delay", type=float, default=30)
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
    if not math.isfinite(args.delay) or args.delay < 4:
        parser.error("delay must be finite and at least four seconds")
    before = checkout_identity()
    # Pin the reviewed synthetic corpus before any network call. No arbitrary
    # input file or profile data is accepted by this experiment.
    digest = hashlib.sha256(CASES.read_bytes()).hexdigest()
    if not before[1] or digest != CORPUS_SHA:
        parser.error("clean checkout and reviewed synthetic corpus required")
    cases = load()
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
    rows = []
    for index, case in enumerate(selected_cases):
        if index:
            await asyncio.sleep(args.delay)
        row = await measure(case, key, args.provider)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        # No resampling semantic errors. Stop on API, quota, or protocol failure.
        if row["outcome"] != "ok":
            break
    ok = [row for row in rows if row["outcome"] == "ok"]
    after = checkout_identity()
    exact = exact_source(before, after) and hashlib.sha256(CASES.read_bytes()).hexdigest() == digest
    complete = len(ok) == len(cases) and exact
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
