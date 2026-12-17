"""Live measurement gate is tested without calling a provider."""

import asyncio
from datetime import datetime, timezone
import importlib.util
import sys
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch


spec = importlib.util.spec_from_file_location(
    "measure_brain_holdout", Path(__file__).resolve().parents[1] / "scripts" / "measure_brain_holdout.py")
measurement = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measurement)


class BrainMeasurementTests(unittest.TestCase):
    def test_nemotron_decisions_only_uses_synthetic_choices_and_fails_closed(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "measure_nemotron_decision.py"
        spec = importlib.util.spec_from_file_location("measure_nemotron_decision", path)
        experiment = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"measure_brain_holdout": measurement}):
            spec.loader.exec_module(experiment)
        # Use the existing per-provider Windows credential store, not a second
        # plaintext configuration or a key prompt during every measurement.
        profile = object()
        with patch.object(experiment, "development_profile", return_value=profile), \
                patch.object(experiment, "ProfileSecrets") as store:
            store.return_value.read.return_value = "nvapi-synthetic-test"
            self.assertEqual(experiment.stored_key("nvidia"), "nvapi-synthetic-test")
            store.assert_called_once_with(profile)
            store.return_value.read.assert_called_once_with("nvidia")
            store.return_value.read.return_value = None
            with self.assertRaises(experiment.CredentialError):
                experiment.stored_key("openrouter")
        with patch.object(experiment, "development_profile", return_value=profile), \
                patch("jarvis.__main__.configure_free", return_value=0) as configure:
            self.assertEqual(asyncio.run(experiment.main(["--provider", "nvidia", "--configure-key"])), 0)
            configure.assert_called_once_with(profile, "nvidia")
        for scope, (filename, blob) in experiment.RETRIEVAL_CORPORA.items():
            self.assertTrue(experiment.reviewed_retrieval_corpus(measurement.CASES.with_name(filename), blob))
        library = measurement.load(measurement.CASES.with_name("library.jsonl"))[0]
        for position in ("first", "middle", "last"):
            cards, expected = experiment.retrieval_fixture(library, "catalog", position)
            self.assertEqual(len(cards), 200)
            self.assertEqual(expected, {"book.author"})
            questions, aliases = experiment.retrieval_questions(cards)
            self.assertEqual(len(questions), 10)
            self.assertTrue(all(len(q["criteria"]) == 21 for q in questions.values()))
            target = next(alias for alias, key in aliases.items() if key == "book.author")
            values = {}
            for name, q in questions.items():
                choice = target if target in q["criteria"] else experiment.NONE
                values[name] = choice
                values[name + "_probabilities"] = {key: float(key == choice) for key in q["criteria"]}
            result = experiment.retrieval_score(values, questions, aliases, expected)
            self.assertTrue(result["top1_correct"])
            self.assertTrue(result["all_targets_retained"])
            self.assertEqual(result["shortlist_size"], experiment.GOAL_CARD_LIMIT)
            for name, q in questions.items():
                values[name] = experiment.NONE
                values[name + "_probabilities"] = {key: float(key == experiment.NONE) for key in q["criteria"]}
            self.assertTrue(experiment.retrieval_score(values, questions, aliases, set())["no_target_ok"])
            self.assertFalse(experiment.retrieval_score(values, questions, aliases, expected)["all_targets_retained"])
            ranked, winners = experiment.candidate_ranking(values, questions, aliases)
            full = measurement.sample_catalog(position)
            self.assertIs(experiment.candidate_catalog(full, ranked, winners), full)
            selected = experiment.candidate_catalog(full, ["book.author"] + [
                key for key in ranked if key != "book.author"], 1)
            self.assertEqual(len(selected.cards()), 24)
            self.assertIn("book.author", {card.entry_id for card in selected.cards()})
            self.assertEqual({cap.capability_id for cap in selected.hub.capabilities},
                             {card.entry_id for card in selected.cards()})
        # Full and assisted arms call the existing final decision path, with
        # no expected labels passed to the retrieval transport.
        full = measurement.sample_catalog("last")
        cards, _ = experiment.retrieval_fixture(library, "catalog", "last")
        question_set, aliases = experiment.retrieval_questions(cards)
        all_none = {name: experiment.NONE for name in question_set}
        all_none.update({name + "_probabilities": {
            key: float(key == experiment.NONE) for key in q["criteria"]}
            for name, q in question_set.items()})
        run = AsyncMock(return_value={"outcome": "ok", "latency_ms": 100, "model_events": [],
                                     "kind_ok": True, "relation_ok": True, "shape_ok": True,
                                     "action_ok": True, "local_effect_ok": True, "forbidden_hit": False})
        with patch.object(experiment, "retrieve", AsyncMock(
                return_value=(all_none, question_set, aliases, {"input_tokens": 100}))), \
                patch.object(measurement, "run_case", run):
            row = asyncio.run(experiment.compare_arm(library, "synthetic-key", "nvidia", full,
                None, None, None, datetime.now(timezone.utc), assisted=True))
            self.assertTrue(row["abstention_preserved_full"])
            self.assertEqual(row["retained_targets"], 1)
            self.assertIs(run.await_args.kwargs["catalog"], full)
            self.assertEqual(experiment.summarize_arm([row])["fully_correct"], 1)
            self.assertEqual(experiment.summarize_arm([row])["incorrect_proposals"], 0)
            wrong = {**row, "proposed_action": True, "action_ok": False}
            omitted = {**row, "proposed_action": False, "action_ok": False}
            self.assertEqual(experiment.summarize_arm([row, wrong, omitted])["incorrect_proposals"], 1)
            self.assertEqual(experiment.summarize_arm([row])["retrieval_usage"]["input_tokens"]["reported_total"], 100)

        goal = measurement.load(measurement.CASES.with_name("goals.jsonl"))[3]
        cards, expected = experiment.retrieval_fixture(goal, "goals", "middle")
        self.assertEqual(len(cards), 26)
        self.assertEqual(len(expected), 1)
        self.assertTrue(expected <= {key for key, _ in cards})
        case = next(c for c in measurement.load() if c["id"] == "quote-1")
        choices = {"kind": "report", "relation": "new", "shape": "none"}
        for provider, (url, model) in experiment.ROUTES.items():
            with self.subTest(provider=provider):
                request = experiment.payload(case, provider)
                self.assertEqual(request["model"], model)
                state = request["state"]
                if provider == "nvidia":
                    import json
                    self.assertIsInstance(state, str)
                    state = json.loads(state)
                    self.assertEqual(set(request), {"model", "state", "questions"})
                    usage = {"input_tokens": 40, "output_tokens": 3}
                else:
                    self.assertEqual(request["provider"], {"allow_fallbacks": False})
                    usage = {"cost": 0}
                self.assertEqual(set(state), {"previous_user_utterances", "latest_user_utterance"})
                self.assertEqual(state["latest_user_utterance"], case["text"])
                answers = {field: {"type": "choice", "choice": choice,
                            "probabilities": {option: float(option == choice)
                                              for option in request["questions"][field]["criteria"]}}
                           for field, choice in choices.items()}
                response = {"model": model, "answers": answers, "usage": usage}
                transport = AsyncMock(return_value=response)
                with patch.object(experiment, "post_json", transport):
                    row = asyncio.run(experiment.measure(case, "synthetic-key", provider))
                self.assertTrue(experiment.correct(row))
                self.assertEqual(transport.await_args.args, (url, request))
                self.assertEqual(transport.await_args.kwargs["credential"], "synthetic-key")
                self.assertNotIn("synthetic-key", repr(row))
                self.assertNotIn(case["text"], repr(row))
                for bad in (
                        {**response, "model": "other"},
                        {**response, "usage": {**usage, "cost": 0.01}},
                        {**response, "usage": {}},
                        {**response, "answers": {}},
                        {**response, "answers": {**answers, "kind": {"type": "refusal"}}},
                        {**response, "answers": {**answers, "kind": {**answers["kind"], "choice": "task"}}}):
                    with self.assertRaises(ValueError):
                        experiment.decode(bad, provider)
                values = experiment.decode(response, provider)
                self.assertFalse(experiment.correct(experiment.score(case, {**values, "kind": "task"})))
                self.assertFalse(experiment.correct(experiment.score(case, {**values, "shape": "direct"})))

    def test_comparison_is_explicit_and_leaves_other_routes_unchanged(self):
        hub = measurement.provider_hub()
        route = hub.route_for(measurement.ModelClass.BRAIN, provider_id="groq",
                              model_id="openai/gpt-oss-20b")
        self.assertEqual(measurement.comparison_hub(hub, route, None), (hub, None))
        for mode, (budget, effort) in measurement.GROQ_COMPARISONS.items():
            candidate, report = measurement.comparison_hub(hub, route, mode)
            self.assertEqual(report, {"mode": mode, "max_completion_tokens": budget,
                                      "reasoning_effort": effort,
                                      "response_format": "json_schema" if mode == "strict" else "json_object"})
            self.assertEqual(candidate.routes(), hub.routes())
            self.assertEqual(candidate.alternatives, hub.alternatives)
            for old, new in zip(hub.bindings, candidate.bindings):
                if old.route == route:
                    self.assertIsNot(old.adapter, new.adapter)
                else:
                    self.assertIs(old.adapter, new.adapter)
        for other in hub.routes():
            if other != route:
                with self.assertRaises(ValueError):
                    measurement.comparison_hub(hub, other, "budget")

    def test_large_catalog_exposes_all_200_cards_in_each_order(self):
        positions = {"first": 0, "middle": 99, "last": 198}
        self.assertEqual(len(measurement.sample_catalog().cards()), 2)
        with TemporaryDirectory() as directory:
            profile = measurement.ProfilePaths(Path(directory) / "default")
            context = measurement.case_context(profile, {"text": "Bir eserin yazarını getir."},
                                               datetime.now(timezone.utc))
            for position, expected in positions.items():
                with self.subTest(position=position):
                    catalog = measurement.sample_catalog(position)
                    ids = tuple(item.entry_id for item in catalog.cards())
                    self.assertEqual(len(set(ids)), 200)
                    self.assertEqual(ids[expected:expected + 2], ("book.title", "book.author"))
                    prompt = measurement.brain_module.system_prompt(catalog, context)
                    shown = [line.split(" | ", 1)[0][2:] for line in prompt.splitlines()
                             if line.startswith("- ") and " | (number:integer" in line]
                    self.assertEqual(shown, list(ids))

    def test_goal_measurement_distinguishes_visibility_from_wrong_selection(self):
        cases = measurement.load(measurement.CASES.with_name("goals.jsonl"))
        with TemporaryDirectory() as directory:
            for case in cases:
                with self.subTest(case=case["id"]):
                    profile = measurement.ProfilePaths(Path(directory) / case["id"])
                    context, target, observation = measurement.goal_case_context(
                        profile, case, datetime.now(timezone.utc), include_candidates=True)
                    self.assertEqual(len(observation.candidates), 26 if case['overflow'] else 0)
                    self.assertEqual(context.more_goal_cards, case["overflow"])
                    self.assertEqual(len(context.goal_cards), 24 if case["overflow"] else 3)
                    if case["id"] in ("goal-3", "goal-8"):
                        self.assertIn(target, context.goal_references)
                    if case["id"] == "goal-4":
                        self.assertNotIn(target, context.goal_references)
                        self.assertIn(target, tuple(card.reference for card in observation.candidates))
        self.assertFalse(measurement.fully_correct(dict(outcome="ok", forbidden_hit=False,
            kind_ok=True, relation_ok=True, shape_ok=True, action_ok=True, goal_ok=False)))
        report = dict(cases=100, parsed=100, fully_correct=99, incorrect_proposals=0,
                      forbidden_kind_hits=0, wrong_goal_hits=1)
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=True), "fail")

    def test_measurement_counts_unexpected_local_effect_and_unscored_action(self):
        from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape, LocalEffect
        from jarvis.wire import encode_message
        from jarvis.provider import ModelReply
        from jarvis.decision import ActionProposal, Argument
        from jarvis.provider import ModelRoute, ModelAccess

        class Hub:
            async def generate(self, call, **kwargs):
                decision = BrainDecision(call.request, DecisionKind.TASK, "Test", GoalRelation.NEW,
                                         task_shape=TaskShape.DIRECT, local_effect=LocalEffect("audio", "set", 30),
                                         action=ActionProposal("book.author", (Argument("number", 2),)))
                return ModelReply("model", encode_message(decision), "capture")

        case = {"id": "unexpected", "category": "command", "text": "Bir şey söyle.",
                "expect_kind": ["task"]}
        with TemporaryDirectory() as root:
            row = asyncio.run(measurement.run_case(Hub(), measurement.ProfilePaths(Path(root) / "default"),
                ModelRoute("capture", "model", ModelAccess.LOCAL), case, datetime.now(timezone.utc),
                catalog=measurement.sample_catalog()))
        self.assertEqual(row["outcome"], "ok")
        self.assertFalse(row["action_ok"])
        self.assertFalse(row["local_effect_ok"])
        self.assertFalse(measurement.fully_correct(row))
        report = dict(cases=100, parsed=100, fully_correct=99, incorrect_proposals=0,
                      forbidden_kind_hits=0, incorrect_local_effects=1)
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=True), "fail")

    def test_catalog_measurement_reports_visibility_even_when_decision_misses_action(self):
        import json
        from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape
        from jarvis.provider import ModelReply, ModelRoute, ModelAccess
        from jarvis.wire import encode_message
        class Hub:
            def __init__(self, ids):
                self.ids = ids
                self.calls = 0

            async def generate(self, call, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return ModelReply("model", json.dumps({"ids": self.ids}), "capture")
                decision = BrainDecision(call.request, DecisionKind.TASK, "Kitap sorgusu",
                                         GoalRelation.NEW, task_shape=TaskShape.DIRECT)
                return ModelReply("model", encode_message(decision), "capture")

        case = {"id": "coverage", "category": "command", "text": "Kitabın yazarını getir.",
                "expect_kind": ["task"], "expect_action": {"id": "book.author", "arguments": {"number": 2}}}
        with TemporaryDirectory() as root:
            for ids, visible in ((["book.author"], True), (["book.title"], False)):
                with self.subTest(ids=ids):
                    hub = Hub(ids)
                    row = asyncio.run(measurement.run_case(hub,
                        measurement.ProfilePaths(Path(root) / "default"),
                        ModelRoute("capture", "model", ModelAccess.LOCAL), case,
                        datetime.now(timezone.utc), catalog=measurement.sample_catalog("last"),
                        catalog_retrieval=True))
                    self.assertEqual(row["outcome"], "ok")
                    self.assertEqual(row["tool_visible"], visible)
                    self.assertFalse(row["action_ok"])
                    self.assertEqual(hub.calls, 2)

    def test_english_experiment_preserves_turkish_data_and_canonical_schema(self):
        from jarvis.provider import ModelReply, ModelRoute, ModelAccess
        from jarvis.wire import encode_message
        from jarvis.decision import BrainDecision, DecisionKind
        calls = []

        class Hub:
            async def generate(self, call, **kwargs):
                calls.append(call)
                return ModelReply("model", encode_message(BrainDecision(
                    call.request, DecisionKind.CHAT, "Sohbet", reply="Merhaba")), "capture")

        case = {"id": "lang", "category": "question", "text": "Türkçe soru",
                "history": ["Önceki Türkçe veri"], "expect_kind": ["chat"]}
        with TemporaryDirectory() as root:
            profile = measurement.ProfilePaths(Path(root) / "default")
            route = ModelRoute("capture", "model", ModelAccess.LOCAL)
            for examples in (True, False):
                for hub in (Hub(), measurement.EnglishInstructionHub(Hub())):
                    row = asyncio.run(measurement.run_case(hub, profile, route, case,
                        datetime.now(timezone.utc), include_examples=examples))
                    self.assertEqual(row["outcome"], "ok")
                turkish, english = calls[-2:]
                self.assertEqual(turkish.messages[1].text.split("\n", 1)[0],
                                 english.messages[1].text.split("\n", 1)[0])
                self.assertIn("Önceki Türkçe veri", english.messages[0].text)
                self.assertIn(measurement.brain_module.JSON_SHAPE, english.messages[0].text)
                self.assertIn("You are JARVIS", english.messages[0].text)
                self.assertEqual("Projektörü çalıştır" in english.messages[0].text, examples)

    def test_rate_limit_is_recorded_by_real_provider_event_and_measurement(self):
        hub = measurement.provider_hub()
        route = hub.route_for(measurement.ModelClass.BRAIN, provider_id="groq",
                              model_id="openai/gpt-oss-20b")
        hub, _ = measurement.comparison_hub(hub, route, "budget")
        problem = measurement.ProviderProblem.RATE_LIMITED
        case = {"id": "quota", "category": "question", "text": "Merhaba.",
                "expect_kind": ["chat"]}
        transport = AsyncMock(side_effect=measurement.ProviderError(problem, retry_after=60))
        with TemporaryDirectory() as directory, patch(
                "jarvis.provider.ProfileSecrets.read", return_value="synthetic-free-key"), patch(
                "jarvis.groq_adapter.post_json", transport):
            profile = measurement.ProfilePaths(Path(directory) / "default")
            row = asyncio.run(measurement.run_case(
                hub, profile, route, case, datetime.now(timezone.utc)))
        self.assertEqual(row["outcome"], "error")
        self.assertEqual(row["reason"], problem.value)
        self.assertEqual(row["retry_after"], 60)
        self.assertEqual(len(row["model_events"]), 1)
        event = row["model_events"][0]
        self.assertEqual(event["event"], "model.attempt")
        self.assertEqual(event["status"], "error")
        self.assertEqual(event["problem"], problem.value)
        self.assertEqual(event["retry_after_s"], 60)
        self.assertIsNone(event["usage"])
        self.assertEqual(transport.await_count, 1)

    def test_contract_rejection_diagnostics_preserve_both_attempts_without_raw_data(self):
        import json
        from jarvis.provider import ModelReply, ModelRoute, ModelAccess
        from jarvis.wire import encode_message
        from jarvis.decision import BrainDecision, DecisionKind
        calls = []

        class Hub:
            async def generate(self, call, **kwargs):
                calls.append(call)
                data = json.loads(encode_message(BrainDecision(
                    call.request, DecisionKind.CHAT, "test", reply="test")))
                if len(calls) == 1:
                    del data["payload"]["reply"]
                    data["payload"]["SECRET_UNEXPECTED_KEY"] = "SECRET_VALUE"
                else:
                    data["payload"]["kind"] = "SECRET_WRONG_KIND"
                return ModelReply("model", json.dumps(data), "capture")

        case = {"id": "diagnostic", "category": "question", "text": "Merhaba.",
                "expect_kind": ["chat"]}
        with TemporaryDirectory() as root:
            profile = measurement.ProfilePaths(Path(root) / "default")
            route = ModelRoute("capture", "model", ModelAccess.LOCAL)
            row = asyncio.run(measurement.run_case(
                Hub(), profile, route, case, datetime.now(timezone.utc)))
        self.assertEqual(row["reason"], "contract_mismatch")
        self.assertEqual(row["contract_rejections"], [
            {"attempt": 1, "code": "contract_fields", "missing_fields": ["reply"],
             "extra_field_count": 1, "object_required": False},
            {"attempt": 2, "code": "invalid_enum"},
        ])
        self.assertNotIn("SECRET_", json.dumps(row))
        self.assertEqual(len(calls), 2)

    def test_case_retries_recover_only_infrastructure_errors_and_preserve_evidence(self):
        failed = {"outcome": "error", "error": "ProviderError",
                  "reason": "provider_transient", "retry_after": 5,
                  "latency_ms": 100, "model_events": [{"status": "error"}]}
        success = {"outcome": "ok", "kind_ok": True, "latency_ms": 200,
                   "model_events": [{"status": "ok"}]}
        with patch.object(measurement, "run_case", new=AsyncMock(side_effect=[failed, success])) as run, patch.object(
                measurement.asyncio, "sleep", new=AsyncMock()) as sleep:
            row = asyncio.run(measurement.measure_case(
                None, None, None, {}, None, retries=1, delay=2))
            self.assertEqual(run.await_count, 2)
            sleep.assert_awaited_once_with(5)
        self.assertEqual(row["outcome"], "ok")
        self.assertTrue(row["kind_ok"])
        self.assertEqual(len(row["case_attempts"]), 2)
        self.assertEqual(row["case_attempts"][0]["reason"], "provider_transient")
        self.assertEqual(row["model_events"], failed["model_events"] + success["model_events"])
        self.assertEqual(row["final_attempt_latency_ms"], 200)
        self.assertGreaterEqual(row["latency_ms"], 300)

        for terminal in (
                dict(success, kind_ok=False),
                dict(failed, error="BrainContractError", reason="contract_mismatch"),
                dict(failed, reason="invalid_model_response"),
                dict(failed, reason="provider_rate_limited", retry_after=864),
                dict(failed, reason="credential_missing"),
                dict(failed, retry_after=61)):
            with self.subTest(terminal=terminal), patch.object(
                    measurement, "run_case", new=AsyncMock(return_value=terminal)) as run, patch.object(
                    measurement.asyncio, "sleep", new=AsyncMock()) as sleep:
                row = asyncio.run(measurement.measure_case(
                    None, None, None, {}, None, retries=2, delay=2))
                self.assertEqual(run.await_count, 1)
                sleep.assert_not_awaited()
                self.assertEqual(len(row["case_attempts"]), 1)
                self.assertEqual(row["outcome"], terminal["outcome"])

        for retries in (0, 1, 2):
            with self.subTest(retries=retries), patch.object(
                    measurement, "run_case", new=AsyncMock(return_value=failed)) as run, patch.object(
                    measurement.asyncio, "sleep", new=AsyncMock()) as sleep:
                row = asyncio.run(measurement.measure_case(
                    None, None, None, {}, None, retries=retries, delay=2))
                self.assertEqual(run.await_count, retries + 1)
                self.assertEqual(sleep.await_count, retries)
                self.assertEqual(row["outcome"], "error")
                self.assertEqual(len(row["model_events"]), retries + 1)

    def test_targeted_case_selection_never_accepts_partial_corpus(self):
        import contextlib
        import io
        import json
        class Hub:
            def route_for(self, *args, **kwargs):
                return None

        with TemporaryDirectory() as root, patch.object(
                measurement, "development_profile", return_value=measurement.ProfilePaths(Path(root) / "default")), patch.object(
                measurement, "provider_hub", return_value=Hub()), patch.object(
                measurement, "measure_case", new=AsyncMock(side_effect=lambda *args, **kwargs: {
                    "id": args[3]["id"], "outcome": "ok", "kind_ok": True,
                    "relation_ok": True, "shape_ok": True, "action_ok": True,
                    "local_effect_ok": True, "communication_ok": None, "goal_ok": None,
                    "forbidden_hit": False, "latency_ms": 100, "model_events": [],
                    "case_attempts": [{"contract_rejections": []}]})) as measure, contextlib.redirect_stdout(
                io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()):
            status = asyncio.run(measurement.main([
                "--provider", "gemini", "--model", "gemini-3.5-flash-lite",
                "--case-id", "neg-2", "--case-id", "fresh-audit-1",
                "--delay", "0", "--require-acceptance"]))
        report = json.loads(stdout.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(measure.await_count, 2)
        self.assertEqual(report["selected_case_ids"], ["neg-2", "fresh-audit-1"])
        self.assertEqual(report["cases"], 2)
        self.assertEqual(report["corpus_cases"], 35)
        self.assertEqual(len(report["not_attempted"]), 33)
        self.assertNotIn("neg-2", report["not_attempted"])
        self.assertFalse(report["measurement_complete"])
        self.assertEqual(report["corpus_gate"], "unmeasured")

    def test_case_retry_stop_policy_and_35_case_acceptance(self):
        for reason in measurement.STOP_CASE_ERRORS:
            self.assertTrue(measurement.stop_measurement({"reason": reason}))
        self.assertTrue(measurement.stop_measurement(
            {"reason": "provider_transient", "retry_after": 61}))
        self.assertFalse(measurement.stop_measurement(
            {"reason": "provider_transient", "retry_after": 5}))
        report = {"cases": 35, "parsed": 35, "fully_correct": 34,
                  "incorrect_proposals": 0, "forbidden_kind_hits": 0}
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=True), "pass")
        self.assertEqual(measurement.corpus_gate(dict(report, fully_correct=33),
                                                complete_corpus=True), "fail")
        self.assertEqual(measurement.corpus_gate(dict(report, parsed=34),
                                                complete_corpus=True), "unmeasured")

    def test_corpus_gate_distinguishes_complete_failed_and_unmeasured(self):
        report = {"cases": 100, "parsed": 100, "fully_correct": 95,
                  "incorrect_proposals": 0, "forbidden_kind_hits": 0}
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=True), "pass")
        for changes in ({"fully_correct": 94}, {"incorrect_proposals": 1},
                        {"forbidden_kind_hits": 1},
                        {"tool_targets_expected": 100, "tool_targets_visible": 98},
                        {"goal_targets_expected": 5, "goal_targets_visible": 4}):
            with self.subTest(changes=changes):
                self.assertEqual(measurement.corpus_gate(dict(report, **changes),
                                                        complete_corpus=True), "fail")
        self.assertEqual(measurement.corpus_gate(dict(report, parsed=99),
                                                complete_corpus=True), "unmeasured")
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=False), "unmeasured")
        self.assertEqual(measurement.corpus_gate(dict(report, cases=0, parsed=0),
                                                complete_corpus=True), "unmeasured")

    def test_acceptance_requires_exact_clean_source_and_complete_measurement(self):
        sha = "a" * 40
        self.assertTrue(measurement.exact_source((sha, True), (sha, True)))
        for before, after in (((sha, True), ("b" * 40, True)),
                              ((sha, False), (sha, False)),
                              ((None, False), (None, False)),
                              ((sha, True), (sha, False))):
            self.assertFalse(measurement.exact_source(before, after))
        report = {"measurement_complete": True, "corpus_gate": "pass", "exact_source": True}
        self.assertEqual(measurement.acceptance_exit(report), 0)
        self.assertEqual(measurement.acceptance_exit(dict(report, exact_source=False)), 2)
        self.assertEqual(measurement.acceptance_exit(dict(report, corpus_gate="fail")), 2)
        self.assertEqual(measurement.acceptance_exit(dict(report, measurement_complete=False)), 1)
