"""09: real persisted plan and CAS integration; no fake execution or scheduler."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import unittest
from uuid import uuid4

from jarvis.capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core_goals import GoalCore, GoalConflict, GoalResolution, describe_resolution
from jarvis.decision import ActionProposal, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.paths import ProfilePaths
from jarvis.planning import PlanProposal, PlanStep
from jarvis.plan_model import PlanUnavailable, propose_plan
from jarvis.provider import ModelAccess, ModelRoute, ModelReply, OutputMode
from jarvis.wire import encode_message
from jarvis.request import RequestOrigin, RequestSource
from jarvis.runtime import Correlation, GoalLifecycle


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

    def install(self, proposal, request, origin=None, **kwargs):
        return self.core.install_plan(proposal, request, self.conv,
                                      origin=origin or self.origin, hub=self.hub, **kwargs)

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
        with self.assertRaises(GoalConflict):
            self.install(self.candidate(request, first), request, revalidated_step_ids=(uuid4().hex,))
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
                                                            origin=self.origin, hub=self.hub)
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
