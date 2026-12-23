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
from jarvis.core import Authorization, Instruction, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.paths import ProfilePaths
from jarvis.planning import PlanProposal, PlanStep, StepInput
from jarvis.plan_model import PlanUnavailable, propose_plan
from jarvis.providers.provider import (ModelAccess, ModelRoute, ModelReply, OutputMode, ModelClass,
                             ProviderBinding, ProviderHub)
from jarvis.recall.memory import Memory
from jarvis.wire import encode_message
from jarvis.request import ContextReference, RequestOrigin, RequestSource, UIInput
from jarvis.runtime import Correlation, EffectState, GoalLifecycle, ResultStatus
from jarvis.worker import NotAuthorized, WorkerResult, execute

def fixture_read_input(request, action):
    # Only deterministic test capabilities have this synthetic data source.
    if action.capability_id in {"clock.read", "test.read", "test.calculate", "test.present",
                                "fixture.read", "fixture.multiply", "fixture.render"}:
        return Instruction(request, action)
    return None


def fixture_observation(auth, correlation, value):
    return WorkerResult(correlation, auth.capability.capability_id, ResultStatus.SUCCEEDED,
                        EffectState.NONE, value=value,
                        evidence=(ContextReference("fixture_read", correlation.attempt_id),),
                        arguments=auth.proposal.arguments)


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
                                       for c in self.hub.capabilities), bind_input=fixture_read_input)

    def install(self, proposal, request, origin=None, **kwargs):
        return self.core.install_plan(proposal, request, self.conv,
                                      origin=origin or self.origin, catalog=self.catalog(), **kwargs)


    def test_stage08_record_survives_plan_schema_upgrade(self):
        from contextlib import closing
        import sqlite3

        request, state = self.new()
        path = self.profile.data_dir / "goals.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            (raw,) = db.execute("SELECT state FROM goals WHERE id=?", (state.identity.goal_id,)).fetchone()
            payload = json.loads(raw)
            payload.pop("plan")
            payload.pop("last_request_id")
            db.execute("UPDATE goals SET state=? WHERE id=?", (json.dumps(payload), state.identity.goal_id))
            db.execute("DROP TABLE effect_journal")
            db.execute("DROP TABLE executions")
            db.execute("ALTER TABLE goals DROP COLUMN pending_delivery")
            db.execute("ALTER TABLE goals DROP COLUMN request_only")
            db.execute("PRAGMA user_version = 3")
        reopened = GoalCore(self.profile)
        self.assertEqual(reopened.read(state.identity.goal_id, self.conv, request, origin=self.origin), state)
        installed = reopened.install_plan(self.candidate(request, state), request, self.conv,
                                          origin=self.origin, catalog=self.catalog())
        self.assertEqual(installed.identity, state.identity)
        self.assertEqual(installed.original_request_id, request.request_id)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
        self.assertEqual(GoalCore(self.profile).read(state.identity.goal_id, self.conv, request,
                                                     origin=self.origin), installed)

    def test_scheduler_schema_upgrade_does_not_invent_execution_history(self):
        from contextlib import closing
        import sqlite3

        request, state = self.new()
        installed = self.install(self.candidate(request, state), request)
        path = self.profile.data_dir / "goals.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TABLE effect_journal")
            db.execute("DROP TABLE executions")
            db.execute("ALTER TABLE goals DROP COLUMN pending_delivery")
            db.execute("ALTER TABLE goals DROP COLUMN request_only")
            db.execute("PRAGMA user_version = 4")
        reopened = GoalCore(self.profile)
        self.assertEqual(reopened.recover_after_process_exit(), 0)
        args = (state.identity.goal_id, self.conv, request)
        self.assertEqual(reopened.read(*args, origin=self.origin), installed)
        self.assertEqual(reopened.execution_records(*args, origin=self.origin), ())
        self.assertEqual(reopened.effect_records(*args, origin=self.origin), ())
        self.assertEqual(reopened.pending_results(), ())

    def claim_for_test(self, installed, auth, origin, catalog):
        book = CanonicalScheduler(self.core).reservations
        lease = book.try_reserve(auth.correlation, ttl_s=30, deadline_s=30)
        self.assertIsNotNone(lease)
        candidate = next(c for c in ready_candidates(installed) if c.step_id == auth.correlation.step_id)
        self.core.claim_step(candidate, lease, book, auth, self.conv, origin=origin, catalog=catalog)
        return lease, book

    def test_plan_uses_the_same_trusted_windows_read_binding_for_text_and_voice(self):
        from jarvis.core import Refused
        from jarvis.windows_device import WindowsDevice
        from jarvis.windows_worker import WindowsWorker

        worker = WindowsWorker(WindowsDevice())
        catalog = worker.catalog
        for source, zone in ((RequestSource.TEXT, "UTC"), (RequestSource.VOICE, "local"),
                             (RequestSource.TEXT, "local")):
            with self.subTest(source=source, zone=zone):
                origin = replace(self.origin, source=source)
                request = self.request(origin)
                state = self.core.resolve(BrainDecision(request, DecisionKind.TASK, request.text,
                                                        GoalRelation.NEW, task_shape=TaskShape.LONG), self.conv,
                                          origin=origin, cards=()).state
                step = PlanStep(uuid4().hex, ActionProposal("clock.read", (Argument("zone", zone),)),
                                "Saati oku", "Saat sonucu")
                plan = self.core.install_plan(self.candidate(request, state, (step,)), request,
                                              self.conv, origin=origin, catalog=catalog)
                trace = Correlation.from_request(request, goal=plan.identity, plan_version=plan.plan_version,
                                                step_id=step.step_id, attempt_id=uuid4().hex)
                with patch.object(CapabilityHub, "validate", autospec=True,
                                  side_effect=CapabilityHub.validate) as validate:
                    verdict = self.core.authorize_plan_step(trace, request, self.conv,
                                                            origin=origin, catalog=catalog)
                    with self.subTest("single catalog validation"):
                        self.assertEqual(validate.call_count, 1)
                if zone == "UTC":
                    self.assertIsInstance(verdict, Refused)
                    with patch.object(worker, "run") as dispatch:
                        outcome = asyncio.run(execute(verdict, worker.registry, TrustedScope("p", request.session_id),
                                                      verifiers=worker.verifiers))
                    self.assertIsInstance(outcome, NotAuthorized)
                    dispatch.assert_not_called()
                else:
                    self.assertIsInstance(verdict, Authorization)
                    self.assertEqual(verdict.request.source, source)
                    unavailable = replace(catalog, bind_input=None)
                    self.assertIsInstance(self.core.authorize_plan_step(
                        trace, request, self.conv, origin=origin, catalog=unavailable), Refused)
                    lease, book = self.claim_for_test(plan, verdict, origin, catalog)
                    with patch.object(CapabilityHub, "validate", autospec=True,
                                      side_effect=CapabilityHub.validate) as validate:
                        self.assertTrue(self.core.revalidate_plan_authorization(
                            verdict, self.conv, origin=origin, catalog=catalog, lease=lease, book=book))
                    self.assertEqual(validate.call_count, 1)

    def test_plan_read_does_not_expand_phone_or_mismatched_ui_authority(self):
        from jarvis.core import Refusal, Refused
        from jarvis.windows_worker import WindowsWorker

        catalog = WindowsWorker.catalog
        for source, arguments in ((RequestSource.PHONE, {"text": "Saati oku"}),
                                  (RequestSource.UI, {"ui": UIInput("date.read")})):
            with self.subTest(source=source):
                origin = replace(self.origin, source=source)
                request = origin.create(uuid4().hex, datetime.now(timezone.utc), **arguments)
                action = ActionProposal("clock.read", (Argument("zone", "local"),))
                verdict = self.core._plan_verdict(request, action, origin, catalog)
                self.assertIsInstance(verdict, Refused)
                self.assertIs(verdict.reason, Refusal.SCOPE_MISMATCH)

    def test_integer_plan_authorization_requires_exact_argument_type(self):
        self.hub = CapabilityHub((Capability(
            "fixture.multiply", "fixture", "fixture", "Test integer",
            Support.SUPPORTED, (ArgumentSpec("factor", ValueKind.INTEGER),),
            ValueKind.INTEGER, EffectKind.READ_ONLY),))
        catalog = self.catalog()
        request, state = self.new()
        action = ActionProposal("fixture.multiply", (Argument("factor", 1),))
        step = PlanStep(uuid4().hex, action, "Calculate", "Integer result")
        plan = self.install(self.candidate(request, state, (step,)), request)
        trace = Correlation.from_request(request, goal=plan.identity, plan_version=plan.plan_version,
                                        step_id=step.step_id, attempt_id=uuid4().hex)
        auth = self.core.authorize_plan_step(trace, request, self.conv,
                                             origin=self.origin, catalog=catalog)
        self.assertIsInstance(auth, Authorization)
        lease, book = self.claim_for_test(plan, auth, self.origin, catalog)
        claimed = self.core.read(plan.identity.goal_id, self.conv, request, origin=self.origin)
        for wrong_type in (True, 1.0):
            with self.subTest(kind=type(wrong_type).__name__):
                changed = replace(auth, proposal=replace(action, arguments=(Argument("factor", wrong_type),)))
                self.assertFalse(self.core.revalidate_plan_authorization(
                    changed, self.conv, origin=self.origin, catalog=catalog, lease=lease, book=book))
        self.assertFalse(book.started(lease))
        self.assertTrue(self.core.revalidate_plan_authorization(
            auth, self.conv, origin=self.origin, catalog=catalog, lease=lease, book=book))
        self.assertEqual(self.core.read(plan.identity.goal_id, self.conv, request, origin=self.origin), claimed)

    def test_production_read_worker_and_stale_plan_fence(self):
        from jarvis.windows_device import WindowsDevice
        from jarvis.windows_worker import WindowsWorker

        worker = WindowsWorker(WindowsDevice())
        catalog = worker.catalog
        request, state = self.new()
        first = PlanStep(uuid4().hex, ActionProposal("clock.read", (Argument("zone", "local"),)),
                         "Saati oku", "Yerel saat gözlendi")
        second = PlanStep(uuid4().hex, ActionProposal("date.read", (Argument("zone", "local"),)),
                          "Tarihi oku", "Yerel tarih gözlendi", dependencies=(first.step_id,))
        installed = self.core.install_plan(self.candidate(request, state, (first, second)), request,
                                          self.conv, origin=self.origin, catalog=catalog)

        scheduler = CanonicalScheduler(self.core)
        first_candidate = next(c for c in ready_candidates(installed) if c.step_id == first.step_id)
        recorded = asyncio.run(scheduler.run_read_step(first_candidate, request, self.conv,
            origin=self.origin, catalog=catalog, workers=worker.registry, verifiers=worker.verifiers))
        self.assertRegex(recorded.steps[0].observed, r"^\d{2}:\d{2}:\d{2}$")
        self.assertTrue(any(ref.kind == "windows_observation" for ref in recorded.steps[0].evidence))
        old = next(c for c in ready_candidates(recorded) if c.step_id == second.step_id)
        self.change(recorded)
        with patch.object(worker, "run", wraps=worker.run) as dispatch:
            self.assertIsNone(asyncio.run(scheduler.run_read_step(old, request, self.conv,
                origin=self.origin, catalog=catalog, workers=worker.registry, verifiers=worker.verifiers)))
        dispatch.assert_not_called()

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
        prompt = calls[0][0].messages[0].text
        example = json.loads(prompt.split("Yalnız JSON döndür: ", 1)[1])
        for step in example["payload"]["steps"]:
            self.assertTrue({binding["source_step_id"] for binding in step["inputs"]}
                            <= set(step["dependencies"]))
        self.assertIn("source_step_id", prompt.split("Yalnız JSON döndür: ", 1)[0])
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
                                          for c in capabilities), bind_input=fixture_read_input)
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

            async def run(self, authorization, *, correlation):
                action = authorization.proposal
                calls.append(action.capability_id)
                if action.capability_id == "test.read":
                    observed = int(source.read_text(encoding="utf-8"))
                elif action.capability_id == "test.calculate":
                    observed = action.arguments[0].value * 2
                else:
                    observed = f"Sonuç: {action.arguments[0].value}"
                return fixture_observation(authorization, correlation, observed)
        workers = {c.capability_id: ActualWorker() for c in capabilities}
        def verify(auth, result):
            key = auth.capability.capability_id
            if key == "test.read":
                expected = int(source.read_text(encoding="utf-8"))
            elif key == "test.calculate":
                expected = auth.proposal.arguments[0].value * 2
            else:
                expected = f"Sonuç: {auth.proposal.arguments[0].value}"
            return result.value == expected
        verifiers = dict.fromkeys(workers, verify)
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
                                                  catalog=catalog, workers=workers, verifiers=verifiers)
        with self.assertRaises(GoalConflict):
            authorize_step(calc, installed, request, self.origin)
        read_auth = authorize_step(read, installed, request, self.origin)
        self.assertIsInstance(read_auth, Authorization)
        self.assertIsInstance(authorize_step(independent, installed, request, self.origin), Authorization)
        self.assertIsInstance(asyncio.run(execute(read_auth, workers, read_auth.scope, verifiers=verifiers)), NotAuthorized)
        self.assertEqual(calls, [])
        failed_request, failed_goal = self.new()
        failed_plan = self.install(self.candidate(failed_request, failed_goal, (read, calc, output)), failed_request)
        source.unlink()
        failed = asyncio.run(run_one(failed_plan, read, failed_request, self.origin))
        self.assertEqual(failed.lifecycle, GoalLifecycle.FAILED)
        self.assertEqual(failed.steps[0].lifecycle, GoalLifecycle.FAILED)
        self.assertFalse(failed.steps[0].evidence)
        self.assertFalse(ready_candidates(failed))
        self.assertEqual(calls, ["test.read"])
        self.assertEqual(self.core.read(installed.identity.goal_id, self.conv, request,
                                        origin=self.origin), installed)
        source.write_text("21", encoding="utf-8")
        calls.clear()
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
        catalog = Catalog(self.hub, (CatalogEntry("clock.read", "Clock", "Read"),), bind_input=fixture_read_input)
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
            async def run(self, auth, *, correlation):
                return fixture_observation(auth, correlation, source.read_text(encoding="utf-8"))
            def verify_observation(self, auth, observed, evidence):
                calls.append(auth.proposal.capability_id)
                return bool(evidence) and source.read_text(encoding="utf-8") == observed
        registry = {"clock.read": Reader()}
        for step in (first, second):
            candidate = next(c for c in ready_candidates(installed) if c.step_id == step.step_id)
            installed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
                candidate, request, self.conv, origin=self.origin, catalog=catalog, workers=registry, verifiers={"clock.read":
                    lambda auth, result: result.value == source.read_text(encoding="utf-8")}))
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
            async def run(self, auth, *, correlation):
                calls.append("run")
                return fixture_observation(auth, correlation, path.read_text(encoding="utf-8"))
            def verify_observation(self, auth, observed, evidence):
                calls.append("verify")
                return bool(evidence) and observed == path.read_text(encoding="utf-8")
        workers = {"clock.read": Reader()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=self.catalog(), workers=workers, verifiers={"clock.read":
                lambda auth, result: result.value == path.read_text(encoding="utf-8")}))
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
                from jarvis.core import effect_target
                if not admit(str(path)):
                    raise RuntimeError("not admitted")
                path.write_text("saved", encoding="utf-8")
                result = fixture_observation(auth, auth.correlation, path.read_text(encoding="utf-8"))
                return replace(result, effect=EffectState.CONFIRMED,
                               evidence=result.evidence + (effect_target(auth.proposal, str(path)),))
            async def run(self, auth):
                raise AssertionError("effect must not be rerun as read")
            def verify_observation(self, auth, observed, evidence):
                calls.append("verify")
                return True
        workers = {"clock.read": Writer()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=self.catalog(), workers=workers, allow_local_change=True, exclusive=("file:mutation",),
            verifiers={"clock.read": lambda auth, result: result.value == path.read_text(encoding="utf-8")}))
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
            async def run(self, auth, *, correlation):
                return fixture_observation(auth, correlation, "12:00")
        observed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=catalog, workers={"clock.read": Reader()},
            verifiers={"clock.read": lambda auth, result: result.value == "12:00"}))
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

    def test_desktop_plan_volume_depends_on_local_answer_and_verified_readback(self):
        from jarvis.__main__ import text_session
        from jarvis.desktop_session import DesktopSession
        from jarvis.windows_device import Level
        from jarvis.windows_worker import WindowsWorker

        parent = self
        for allow in (False, True):
            with self.subTest(allow=allow):
                writes, prompts, model_calls = [], [], []
                class Device:
                    value = 25

                    def read_level(self, key):
                        return Level("test endpoint", self.value)

                    def write_level(self, key, target, value):
                        writes.append((key, target, value))
                        self.value = value

                worker = WindowsWorker(Device())
                route = ModelRoute("local", "controlled-plan", ModelAccess.LOCAL)
                step = PlanStep(uuid4().hex,
                                ActionProposal("pc.set_volume", (Argument("level", 26),)),
                                "Windows sesini ayarla", "Düzey gözlendi")
                clock = PlanStep(uuid4().hex, ActionProposal("clock.read", (Argument("zone", "local"),)),
                                 "Saati oku", "Saat gözlendi")

                class Provider:
                    async def generate(self, route, call, *, credential):
                        model_calls.append(call)
                        if len(model_calls) == 1:
                            decision = BrainDecision(call.request, DecisionKind.TASK, "Ses ve saat",
                                GoalRelation.NEW, "pc", "pc", TaskShape.LONG, reply="Planı hazırlıyorum.")
                            raw = encode_message(decision)
                        else:
                            raw = json.dumps({"schema_version": 1, "kind": "plan_proposal",
                                              "payload": {"steps": [asdict(step), asdict(clock)]}})
                        return ModelReply(route.model_id, raw)

                class LocalDesktop(DesktopSession):
                    def configure(self, text_origin, voice_origin, *_):
                        self._text_origin = text_origin

                    def requests(self):
                        parent.assertTrue(self._submit("Önce sesi %26 yap, ardından saati söyle."))
                        yield self._requests.get_nowait()

                    def confirm_plan_volume(self, level):
                        prompts.append((level, tuple(writes)))
                        return allow

                providers = ProviderHub((ProviderBinding(route, Provider(), (ModelClass.BRAIN,)),))
                output = io.StringIO()
                # Consent variants are independent. The second case must not
                # recall the first case's synthetic request in its own prompt.
                profile = ProfilePaths(self.profile.root.parent / ("allow" if allow else "deny"))
                with redirect_stdout(output):
                    code = text_session(profile, perf_counter(), hub=providers, route=route,
                        desktop=LocalDesktop(None), catalog=worker.catalog,
                        workers=worker.registry, verifiers=worker.verifiers)
                self.assertEqual(code, 0)
                self.assertEqual(prompts, [(26, ())], output.getvalue())
                self.assertEqual(writes, [("pc.set_volume", "test endpoint", 26)] if allow else [])
                if allow:
                    self.assertIn("2/2", output.getvalue())
                else:
                    self.assertIn("izin verilmedi", output.getvalue())

    def test_text_ingress_real_provider_boundary_and_registered_observation_revision(self):
        """Controlled model, real Brain/wire, desktop text and gated voice, real SQLite."""
        from jarvis.__main__ import text_session
        from jarvis.desktop_session import DesktopSession
        from jarvis.voice_input import CaptureGate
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
            async def run(self, auth, *, correlation):
                return fixture_observation(auth, correlation, int(source.read_text(encoding="utf-8")))
            def verify_observation(self, auth, observed, evidence):
                verified.append(auth.proposal.capability_id)
                return bool(evidence) and int(source.read_text(encoding="utf-8")) == observed
        workers = {"fixture.read": Reader()}
        observed = asyncio.run(CanonicalScheduler(self.core).run_read_step(
            ready_candidates(installed)[0], request, self.conv, origin=self.origin,
            catalog=catalog, workers=workers, verifiers={"fixture.read":
                lambda auth, result: result.value == int(source.read_text(encoding="utf-8"))}))
        entered, release, second_turn = threading.Event(), threading.Event(), threading.Event()
        class Calculator:
            async def run(self, auth, *, correlation):
                entered.set()
                if not await asyncio.to_thread(release.wait, 5):
                    raise RuntimeError("test release did not arrive")
                args = {arg.name: arg.value for arg in auth.proposal.arguments}
                return fixture_observation(auth, correlation, args["value"] * args["factor"])

        workers["fixture.multiply"] = Calculator()
        verifiers = {"fixture.read": lambda auth, result: result.value == int(source.read_text(encoding="utf-8")),
                     "fixture.multiply": lambda auth, result: result.value == 63}
        revised = replace(multiply, description="Üç katını al",
                          action=ActionProposal("fixture.multiply", (Argument("factor", 3),)))
        route = ModelRoute("local", "controlled-plan", ModelAccess.LOCAL)
        calls = []
        parent = self
        reported = threading.Event()
        admitted_during_voice = []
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
                    parent.assertTrue(entered.is_set())
                    parent.assertFalse(release.is_set())
                    parent.assertIs(call.request.source, RequestSource.VOICE)
                    release.set()
                    parent.assertTrue(await asyncio.to_thread(reported.wait, 3))
                    desktop.consume_pending()
                    admitted_during_voice.append(desktop._submit("Bu sesli isteğin ortasına girme"))
                    second_turn.set()
                    result = BrainDecision(call.request, DecisionKind.TASK, "Sayıyı oku",
                                           GoalRelation.NEW, "fixture", "fixture", TaskShape.DIRECT,
                                           action=ActionProposal("fixture.read"), reply="Hazırım.")
                    raw = encode_message(result)
                else:
                    parent.fail("Unexpected extra model invocation")
                return ModelReply(route.model_id, raw)
        providers = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
        output = io.StringIO()
        class ControlledDesktop(DesktopSession):
            def configure(self, text_origin, voice_origin, *_):
                self._text_origin, self._voice_origin = text_origin, voice_origin

            def consume_pending(self):
                while not self._events.empty():
                    self._consume(*self._events.get_nowait())

            def result(self, text):
                super().result(text)
                reported.set()

            def request_status(self, text):
                super().request_status(text)
                reported.set()

            def requests(self):
                try:
                    parent.assertTrue(self._submit("Önceki hesabı üç kat olarak değiştir"))
                    yield self._requests.get_nowait()
                    self.consume_pending()
                    parent.assertTrue(entered.wait(3), "accepted plan did not start in the session")
                    gate = CaptureGate()
                    voice = self._voice_origin
                    token = gate.begin(voice.profile_id, voice.session_id)
                    parent.assertTrue(gate.release(token))
                    self._consume("final", gate.final(token, "Sayıyı oku"))
                    yield self._requests.get_nowait()
                    parent.assertTrue(second_turn.is_set())
                finally:
                    release.set()

        desktop = ControlledDesktop(None)
        with redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=providers, route=route,
                                conversation_id=self.conv, catalog=catalog, workers=workers,
                                verifiers=verifiers, desktop=desktop, voice_model_dir=Path("controlled"))
        self.assertEqual(code, 0)
        self.assertEqual(admitted_during_voice, [False],
                         'background plan status unlocked a foreground request')
        self.assertEqual(len(calls), 3)  # two decisions, exactly one plan model call
        self.assertEqual(verified, ["fixture.read"])
        current = self.core.read(state.identity.goal_id, self.conv, request, origin=self.origin)
        self.assertEqual(current.current_plan.steps, (read, revised))
        self.assertEqual(current.steps[0], observed.steps[0])
        self.assertEqual(current.progress.completed, 2)
        self.assertEqual(current.steps[1].observed, 63)
        self.assertEqual(current.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertIn("2/2 adım doğrulandı", output.getvalue())
        self.assertIn("Önerilen plan: Oku → Üç katını al", output.getvalue())
        self.assertEqual(output.getvalue().count("kanıtla tamamlandı"), 1)
        self.assertLess(output.getvalue().index("Önerilen plan:"), output.getvalue().index("kanıtla tamamlandı"))
