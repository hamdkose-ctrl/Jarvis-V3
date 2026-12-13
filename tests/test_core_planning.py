"""09: real persisted plan and CAS integration; no fake execution or scheduler."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from contextlib import redirect_stdout
import io
import json
from time import perf_counter
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import unittest
from uuid import uuid4

from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core_goals import GoalCore, GoalConflict, GoalResolution, describe_resolution
from jarvis.core import Authorization, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.paths import ProfilePaths
from jarvis.planning import PlanProposal, PlanStep, StepInput
from jarvis.plan_model import PlanUnavailable, propose_plan
from jarvis.provider import (ModelAccess, ModelRoute, ModelReply, OutputMode, ModelClass,
                             ProviderBinding, ProviderHub)
from jarvis.memory import Memory
from jarvis.wire import encode_message
from jarvis.request import RequestOrigin, RequestSource
from jarvis.runtime import Correlation, GoalLifecycle
from jarvis.worker import NotAuthorized, Receipt, WorkerResult, execute


from jarvis.scheduler import CanonicalScheduler, ready_candidates


class CorePlanningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = ProfilePaths(Path(directory.name) / "p")
        self.core = GoalCore(self.profile)
        self.origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.TEXT)
        self.conv = uuid4().hex
        self.hub = CapabilityHub((Capability(
            "clock.read", "system", "system", "Read clock",
            Support.SUPPORTED, (), ValueKind.TEXT, EffectKind.READ_ONLY),))

    def request(self, origin=None, text="İki saati karşılaştır"):
        return (origin or self.origin).create(uuid4().hex, datetime.now(timezone.utc),
                                              text=text)

    def new(self, shape=TaskShape.LONG):
        request = self.request()
        decision = BrainDecision(request, DecisionKind.TASK, request.text,
                                 GoalRelation.NEW, task_shape=shape)
        state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
        return request, state

    def candidate(self, request, state, steps=None):
        if steps is None:
            steps = (PlanStep(uuid4().hex, ActionProposal("clock.read"),
                              "Saati oku", "Saat sonucu gözlendi"),)
        return PlanProposal(state.identity, state.version, state.task_shape,
                            request.request_id, state.plan_version, steps)

    def change(self, state, relation=GoalRelation.CHANGE):
        origin = replace(self.origin, available_references=(state.card.reference,))
        request = self.request(origin, "Planı değiştir")
        decision = BrainDecision(request, DecisionKind.TASK, request.text,
                                 relation, task_shape=TaskShape.DIRECT,
                                 references=(state.card.reference,))
        changed = self.core.resolve(decision, self.conv, origin=origin,
                                    cards=(state.card,)).state
        return request, changed, origin

    def catalog(self):
        return Catalog(self.hub, tuple(CatalogEntry(c.capability_id, c.summary, c.summary)
                                       for c in self.hub.capabilities))

    def install(self, proposal, request, origin=None, **kwargs):
        return self.core.install_plan(proposal, request, self.conv,
                                      origin=origin or self.origin, catalog=self.catalog(), **kwargs)

    def test_plan_is_persisted_in_existing_goal_and_preview_has_no_completion(self):
        request, state = self.new()
        proposal = self.candidate(request, state)
        installed = self.install(proposal, request)
        self.assertEqual(installed.current_plan, proposal)
        self.assertEqual(installed.plan_version, state.plan_version + 1)
        self.assertEqual(installed.version, state.version + 1)
        self.assertEqual(installed.progress.completed, 0)
        self.assertEqual(installed.progress.total, 1)
        self.assertEqual(installed.lifecycle, GoalLifecycle.CREATED)
        self.assertEqual(GoalCore(self.profile).read(state.identity.goal_id, self.conv,
                                                    request, origin=self.origin), installed)
        summary = describe_resolution(GoalResolution(state=installed))
        self.assertIn("Önerilen plan: Saati oku", summary)
        self.assertNotIn("kanıtla tamamlandı", summary)
        self.assertEqual(len(self.core.cards(self.conv, request, origin=self.origin)), 1)

    def test_user_revision_invalidates_old_plan_and_rejects_old_request(self):
        request, state = self.new()
        old = self.install(self.candidate(request, state), request)
        corr = Correlation.from_request(request, goal=old.identity, plan_version=old.plan_version,
                                        step_id=old.steps[0].step_id, attempt_id=uuid4().hex)
        self.assertEqual(self.core.assert_plan_current(corr, self.conv, request,
                                                       origin=self.origin), old)
        newer_request, changed, origin = self.change(old)
        self.assertIsNone(changed.current_plan)
        with self.assertRaises(GoalConflict):
            self.core.assert_plan_current(corr, self.conv, request, origin=self.origin)
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(request, changed), request)
        fresh = self.candidate(newer_request, changed)
        revised = self.install(fresh, newer_request, origin)
        self.assertEqual(revised.current_plan, fresh)
        self.assertEqual(revised.progress.completed, 0)
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(newer_request, revised), newer_request, origin)
        with self.assertRaises(GoalConflict):
            self.core.assert_plan_current(corr, self.conv, request, origin=self.origin)

    def test_plan_candidate_for_unrelated_or_cancelled_goal_is_rejected(self):
        request, first = self.new()
        other_request, other = self.new()
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(other_request, first), other_request)
        with self.assertRaises(ValueError):
            self.install(self.candidate(request, first), request, expected_domain_id="unrelated")
        request2, cancelled, origin = self.change(first, GoalRelation.CANCEL)
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(request2, cancelled), request2, origin)
        self.assertEqual(self.core.read(other.identity.goal_id, self.conv,
                                        other_request, origin=self.origin), other)

    def test_two_concurrent_plan_candidates_have_one_cas_winner(self):
        request, state = self.new(TaskShape.BATCH)
        barrier = threading.Barrier(2)
        def install():
            candidate = self.candidate(request, state)
            barrier.wait(timeout=5)
            try:
                return GoalCore(self.profile).install_plan(candidate, request, self.conv,
                                                            origin=self.origin, catalog=self.catalog())
            except GoalConflict:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(install) for _ in range(2)]
            results = [job.result(timeout=10) for job in jobs]
        self.assertEqual(sum(result is not None for result in results), 1)
        current = self.core.read(state.identity.goal_id, self.conv, request, origin=self.origin)
        self.assertEqual(current.version, state.version + 1)
        self.assertEqual(current.plan_version, state.plan_version + 1)

    def test_model_plan_uses_existing_route_and_never_runs_direct_or_empty_catalog(self):
        request, state = self.new()
        decision = BrainDecision(request, DecisionKind.TASK, request.text,
                                 GoalRelation.NEW, task_shape=TaskShape.LONG)
        proposal = self.candidate(request, state)
        catalog = Catalog(self.hub, (CatalogEntry("clock.read", "Clock", "Read clock"),))
        route = ModelRoute("test", "test-model", ModelAccess.LOCAL)
        calls = []
        class Adapter:
            async def generate(self, call, **kwargs):
                calls.append((call, kwargs))
                return ModelReply(route.model_id, encode_message(proposal), route.provider_id)
        adapter = Adapter()
        result = asyncio.run(propose_plan(adapter, self.profile, state, decision, catalog,
                                          route=route))
        self.assertEqual(result, proposal)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].output, OutputMode.JSON)
        self.assertEqual(calls[0][1]["provider_id"], route.provider_id)
        self.assertEqual(self.core.read(state.identity.goal_id, self.conv, request,
                                        origin=self.origin), state)
        with self.assertRaises(PlanUnavailable):
            asyncio.run(propose_plan(adapter, self.profile, state, decision,
                                     Catalog(CapabilityHub()), route=route))
        with self.assertRaises(PlanUnavailable):
            asyncio.run(propose_plan(adapter, self.profile, replace(state, task_shape=TaskShape.DIRECT),
                                     decision, catalog, route=route))
        self.assertEqual(len(calls), 1)

    def test_real_read_only_worker_chain_persists_observations_and_reuses_valid_evidence(self):
        source = self.profile.root.parent / "number.txt"
        source.write_text("21", encoding="utf-8")
        capabilities = (
            Capability("test.read", "test", "test", "Read number", Support.SUPPORTED,
                       (), ValueKind.INTEGER, EffectKind.READ_ONLY),
            Capability("test.calculate", "test", "test", "Calculate", Support.SUPPORTED,
                       (ArgumentSpec("value", ValueKind.INTEGER),), ValueKind.INTEGER, EffectKind.READ_ONLY),
            Capability("test.present", "test", "test", "Present", Support.SUPPORTED,
                       (ArgumentSpec("value", ValueKind.INTEGER),), ValueKind.TEXT, EffectKind.READ_ONLY),
        )
        self.hub = CapabilityHub(capabilities)
        catalog = Catalog(self.hub, tuple(CatalogEntry(c.capability_id, c.summary, c.summary)
                                          for c in capabilities))
        request, state = self.new()
        read = PlanStep(uuid4().hex, ActionProposal("test.read"), "Oku", "Sayı okundu")
        calc = PlanStep(uuid4().hex, ActionProposal("test.calculate"), "Hesapla", "Sonuç hesaplandı",
                        (read.step_id,), (StepInput("value", read.step_id),))
        output = PlanStep(uuid4().hex, ActionProposal("test.present"), "Sun", "Metin üretildi",
                          (calc.step_id,), (StepInput("value", calc.step_id),))
        independent = replace(read, step_id=uuid4().hex, description="Bağımsız oku")
        installed = self.install(self.candidate(request, state, (read, calc, output, independent)), request)
        calls = []
        class ActualWorker:
            def verify_observation(self, authorization, observed, evidence):
                if authorization.proposal.capability_id != "test.read":
                    return False
                return bool(evidence) and int(source.read_text(encoding="utf-8")) == observed

            async def run(self, authorization):
                action = authorization.proposal
                calls.append(action.capability_id)
                if action.capability_id == "test.read":
                    observed = int(source.read_text(encoding="utf-8"))
                elif action.capability_id == "test.calculate":
                    observed = action.arguments[0].value * 2
                else:
                    observed = f"Sonuç: {action.arguments[0].value}"
                return WorkerResult(action.capability_id, authorization.request.request_id,
                                    action.arguments, observed)
        workers = {c.capability_id: ActualWorker() for c in capabilities}
        def correlation(step, current, req):
            return Correlation.from_request(req, goal=current.identity, plan_version=current.plan_version,
                                            step_id=step.step_id, attempt_id=uuid4().hex)
        def authorize_step(step, current, req, origin):
            return self.core.authorize_plan_step(correlation(step, current, req), req, self.conv,
                                                 origin=origin, catalog=catalog)
        async def run_one(current, step, req, origin):
            candidate = next(c for c in ready_candidates(current) if c.step_id == step.step_id)
            scheduler = CanonicalScheduler(self.core)
            return await scheduler.run_read_step(candidate, req, self.conv, origin=origin,
                                                  catalog=catalog, workers=workers)
        with self.assertRaises(GoalConflict):
            authorize_step(calc, installed, request, self.origin)
        read_auth = authorize_step(read, installed, request, self.origin)
        self.assertIsInstance(read_auth, Authorization)
        self.assertIsInstance(authorize_step(independent, installed, request, self.origin), Authorization)
        self.assertIsInstance(asyncio.run(execute(read_auth, workers, read_auth.scope)), NotAuthorized)
        self.assertEqual(calls, [])
        observed = asyncio.run(run_one(installed, read, request, self.origin))
        self.assertEqual(observed.steps[0].observed, 21)
        self.assertEqual(observed.progress.completed, 1)
        self.assertIsNotNone(observed.steps[0].evidence)
        stale_auth = authorize_step(calc, observed, request, self.origin)
        stale_candidate = next(c for c in ready_candidates(observed) if c.step_id == calc.step_id)
        new_request, revised, origin = self.change(observed)
        updated = self.install(self.candidate(new_request, revised, (read, calc, output, independent)),
                               new_request, origin, workers=workers)
        self.assertEqual(updated.steps[0], observed.steps[0])
        before = len(calls)
        scheduler = CanonicalScheduler(self.core)
        self.assertIsNone(asyncio.run(scheduler.run_read_step(stale_candidate, request, self.conv,
                           origin=self.origin, catalog=catalog, workers=workers)))
        self.assertIsInstance(asyncio.run(execute(stale_auth, workers, stale_auth.scope)), NotAuthorized)
        self.assertEqual(len(calls), before)
        calculated = asyncio.run(run_one(updated, calc, new_request, origin))
        self.assertEqual(calculated.steps[1].observed, 42)
        presented = asyncio.run(run_one(calculated, output, new_request, origin))
        self.assertEqual(presented.steps[2].observed, "Sonuç: 42")
        self.assertEqual(presented.lifecycle, GoalLifecycle.RUNNING)
        self.assertEqual(presented.progress.completed, 3)
        self.assertEqual(GoalCore(self.profile).read(state.identity.goal_id, self.conv, new_request,
                                                    origin=origin), presented)
        self.assertEqual(calls.count("test.read"), 1)

    def test_batch_order_and_read_only_scope_are_enforced_before_worker(self):
        request, state = self.new(TaskShape.BATCH)
        first = PlanStep(uuid4().hex, ActionProposal("clock.read"), "İlk", "Saat okundu")
        second = replace(first, step_id=uuid4().hex, description="İkinci")
        installed = self.install(self.candidate(request, state, (first, second)), request)
        catalog = Catalog(self.hub, (CatalogEntry("clock.read", "Clock", "Read"),))
        def candidate(step):
            return Correlation.from_request(request, goal=state.identity, plan_version=installed.plan_version,
                                            step_id=step.step_id, attempt_id=uuid4().hex)
        with self.assertRaises(GoalConflict):
            self.core.authorize_plan_step(candidate(second), request, self.conv,
                                          origin=self.origin, catalog=catalog)
        effect = replace(self.hub.capabilities[0], effect_kind=EffectKind.LOCAL_CHANGE)
        changed_catalog = Catalog(CapabilityHub((effect,)), catalog.entries)
        with self.assertRaises(GoalConflict):
            self.core.authorize_plan_step(candidate(first), request, self.conv,
                                          origin=self.origin, catalog=changed_catalog)

    def test_revision_drops_stale_source_and_does_not_keep_unverified_dependents(self):
        source = self.profile.root.parent / "value.txt"
        source.write_text("first", encoding="utf-8")
        catalog = self.catalog()
        request, state = self.new()
        first = PlanStep(uuid4().hex, ActionProposal("clock.read"), "Oku", "Değer okundu")
        second = PlanStep(uuid4().hex, ActionProposal("clock.read"), "Kontrol et", "Değer gözlendi",
                          dependencies=(first.step_id,))
        third = replace(first, step_id=uuid4().hex, description="Bağımsız bekleyen adım")
        installed = self.install(self.candidate(request, state, (first, second, third)), request)
        calls = []
        class Reader:
            async def run(self, auth):
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, source.read_text(encoding="utf-8"))
            def verify_observation(self, auth, observed, evidence):
                calls.append(auth.proposal.capability_id)
                return bool(evidence) and source.read_text(encoding="utf-8") == observed
        registry = {"clock.read": Reader()}
        for step in (first, second):
            candidate = next(c for c in ready_candidates(installed) if c.step_id == step.step_id)
            installed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
                candidate, request, self.conv, origin=self.origin, catalog=catalog, workers=registry))
        source.write_text("changed", encoding="utf-8")
        next_request, revised, origin = self.change(installed)
        fresh = self.install(self.candidate(next_request, revised, (first, second, third)), next_request,
                             origin, workers=registry)
        self.assertEqual(calls, ["clock.read"])
        self.assertEqual(fresh.progress.completed, 0)
        self.assertTrue(all(step.observed is None and not step.evidence for step in fresh.steps))

    def test_revision_with_only_verified_reads_completes_without_new_execution(self):
        request, state = self.new()
        first = self.candidate(request, state).steps[0]
        other = replace(first, step_id=uuid4().hex, description="Bekleyen adım")
        installed = self.install(self.candidate(request, state, (first, other)), request)
        path = self.profile.root.parent / "verified.txt"
        path.write_text("observed", encoding="utf-8")
        calls = []
        class Reader:
            async def run(self, auth):
                calls.append("run")
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, path.read_text(encoding="utf-8"))
            def verify_observation(self, auth, observed, evidence):
                calls.append("verify")
                return bool(evidence) and observed == path.read_text(encoding="utf-8")
        workers = {"clock.read": Reader()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=self.catalog(), workers=workers))
        next_request, revised, origin = self.change(observed)
        final = self.install(self.candidate(next_request, revised, (first,)), next_request,
                             origin, workers=workers)
        self.assertEqual(calls, ["run", "verify"])
        self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(final.progress.completed, 1)
        self.assertEqual(final.steps[0], observed.steps[0])
        self.assertEqual(final.evidence, observed.steps[0].evidence)
        self.assertIsNotNone(final.result_reference)
        self.assertEqual(self.core.read(final.identity.goal_id, self.conv, next_request,
                                        origin=origin), final)

    def test_persisted_local_effect_cannot_be_reclassified_as_reusable_read(self):
        original = self.hub.capabilities[0]
        self.hub = CapabilityHub((replace(original, effect_kind=EffectKind.LOCAL_CHANGE),))
        request, state = self.new()
        first = self.candidate(request, state).steps[0]
        other = replace(first, step_id=uuid4().hex, description="Bekleyen adım")
        installed = self.install(self.candidate(request, state, (first, other)), request)
        path = self.profile.root.parent / "mutated.txt"
        calls = []
        class Writer:
            async def run_guarded(self, auth, admit):
                if not admit():
                    raise RuntimeError("not admitted")
                path.write_text("saved", encoding="utf-8")
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, path.read_text(encoding="utf-8"))
            async def run(self, auth):
                raise AssertionError("effect must not be rerun as read")
            def verify_observation(self, auth, observed, evidence):
                calls.append("verify")
                return True
        workers = {"clock.read": Writer()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=self.catalog(), workers=workers, allow_local_change=True, exclusive=("file:mutation",)))
        self.assertTrue(observed.steps[0].local_effect)
        self.assertEqual(path.read_text(encoding="utf-8"), "saved")
        next_request, revised, origin = self.change(observed)
        self.hub = CapabilityHub((original,))
        with self.assertRaisesRegex(GoalConflict, "plan_revision_requires_reconciliation"):
            self.install(self.candidate(next_request, revised, (first,)), next_request,
                         origin, workers=workers)
        self.assertEqual(calls, [])
        self.assertTrue(self.core.read(revised.identity.goal_id, self.conv, next_request,
                                       origin=origin).steps[0].local_effect)

    def test_revision_verifier_cannot_commit_over_concurrent_cancel(self):
        request, state = self.new()
        proposal = self.candidate(request, state)
        step = proposal.steps[0]
        other = replace(step, step_id=uuid4().hex, description="Bekleyen adım")
        installed = self.install(self.candidate(request, state, (step, other)), request)
        catalog = self.catalog()
        class Reader:
            async def run(self, auth):
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, "12:00")
        observed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=catalog, workers={"clock.read": Reader()}))
        next_request, revised, origin = self.change(observed)
        parent = self
        class CancellingVerifier(Reader):
            def verify_observation(self, auth, observed, evidence):
                _, cancelled, _ = parent.change(revised, GoalRelation.CANCEL)
                parent.assertEqual(cancelled.lifecycle, GoalLifecycle.CANCELLED)
                return True
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(next_request, revised, (step, other)), next_request, origin,
                         workers={"clock.read": CancellingVerifier()})
        self.assertEqual(self.core.read(revised.identity.goal_id, self.conv, next_request,
                                        origin=origin).lifecycle, GoalLifecycle.CANCELLED)

    def test_text_ingress_real_provider_boundary_and_registered_observation_revision(self):
        """Controlled model, real Brain/wire/CLI, actual SQLite and file observation."""
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        source = self.profile.root.parent / "input.txt"
        source.write_text("21", encoding="utf-8")
        self.hub = CapabilityHub((
            Capability("fixture.read", "fixture", "fixture", "Read number",
                       Support.SUPPORTED, (), ValueKind.INTEGER, EffectKind.READ_ONLY),
            Capability("fixture.multiply", "fixture", "fixture", "Multiply number",
                       Support.SUPPORTED, (ArgumentSpec("value", ValueKind.INTEGER),
                                           ArgumentSpec("factor", ValueKind.INTEGER)),
                       ValueKind.INTEGER, EffectKind.READ_ONLY),
        ))
        catalog = self.catalog()
        request, state = self.new()
        read = PlanStep(uuid4().hex, ActionProposal("fixture.read"), "Oku", "Sayı okundu")
        multiply = PlanStep(uuid4().hex, ActionProposal("fixture.multiply",
                            (Argument("factor", 2),)), "İki katını al", "Hesaplandı",
                            dependencies=(read.step_id,), inputs=(StepInput("value", read.step_id),))
        installed = self.install(self.candidate(request, state, (read, multiply)), request)
        verified = []
        class Reader:
            async def run(self, auth):
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, int(source.read_text(encoding="utf-8")))
            def verify_observation(self, auth, observed, evidence):
                verified.append(auth.proposal.capability_id)
                return bool(evidence) and int(source.read_text(encoding="utf-8")) == observed
        workers = {"fixture.read": Reader()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=catalog, workers=workers))
        revised = replace(multiply, description="Üç katını al",
                          action=ActionProposal("fixture.multiply", (Argument("factor", 3),)))
        route = ModelRoute("local", "controlled-plan", ModelAccess.LOCAL)
        calls = []
        parent = self
        class Model:
            async def generate(self, route, call, *, credential):
                calls.append(call)
                if len(calls) == 1:
                    result = BrainDecision(call.request, DecisionKind.TASK, "Sayının üç katını hesapla",
                                           GoalRelation.CHANGE, "fixture", "fixture", TaskShape.DIRECT,
                                           (observed.card.reference,), reply="Düzenliyorum.")
                    raw = encode_message(result)
                elif len(calls) == 2:
                    data = json.loads(call.messages[-1].text)
                    parent.assertEqual(data["previous_steps"][0]["step_id"], read.step_id)
                    parent.assertEqual(data["previous_steps"][1]["action"]["arguments"][0]["value"], 2)
                    raw = json.dumps({"schema_version": 1, "kind": "plan_proposal",
                                      "payload": {"steps": [asdict(read), asdict(revised)]}})
                elif len(calls) == 3:
                    result = BrainDecision(call.request, DecisionKind.TASK, "Sayıyı oku",
                                           GoalRelation.NEW, "fixture", "fixture", TaskShape.DIRECT,
                                           action=ActionProposal("fixture.read"), reply="Hazırım.")
                    raw = encode_message(result)
                else:
                    parent.fail("Unexpected extra model invocation")
                return ModelReply(route.model_id, raw)
        providers = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("Önceki hesabı üç kat olarak değiştir\nSayıyı oku\n")), redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=providers, route=route,
                                conversation_id=self.conv, catalog=catalog, workers=workers)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 3)  # two decisions, exactly one plan model call
        self.assertEqual(verified, ["fixture.read"])
        current = self.core.read(state.identity.goal_id, self.conv, request, origin=self.origin)
        self.assertEqual(current.current_plan.steps, (read, revised))
        self.assertEqual(current.steps[0], observed.steps[0])
        self.assertEqual(current.progress.completed, 1)
        self.assertIn("Önerilen plan: Oku → Üç katını al", output.getvalue())
        self.assertNotIn("kanıtla tamamlandı", output.getvalue())
