"""Stage 10 preparation; no claims of live Worker or device acceptance."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import subprocess
import sys
from threading import Barrier, Event
import unittest
from uuid import uuid4

from jarvis.core import Instruction, ArtifactEvidence, effect_target
from jarvis.core_goals import AttemptStatus, EffectStatus, GoalConflict, GoalResolution, describe_resolution
from jarvis.core_goals import GoalCore, GoalState, GoalStep
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import ModelAccess, ModelRoute
from jarvis.worker import WorkerResult
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.planning import PlanProposal, PlanStep, StepInput
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.device_resources import (ResourceSnapshot, WindowsResourceProbe, NvidiaResourceProbe,
                                   _available_cpu, _NvmlMemory, _NvmlUtilization)
from jarvis.runtime import Correlation, EffectState, GoalIdentity, GoalLifecycle, ResultStatus
from jarvis.scheduler import (
    CanonicalScheduler, CapacityDemand, ReservationBook, SchedulerSession, candidate_current, ready_candidates,
)


class SchedulerReadinessTests(unittest.TestCase):
    def setUp(self):
        self.goal = GoalIdentity(uuid4().hex, "owner", "profile")
        self.request_id = uuid4().hex
        self.first = PlanStep(uuid4().hex, ActionProposal("read"), "read", "evidence")
        self.independent = replace(self.first, step_id=uuid4().hex)
        self.dependent = replace(self.first, step_id=uuid4().hex,
                                 dependencies=(self.first.step_id,))

    def state(self, shape=TaskShape.LONG):
        steps = (self.first, self.independent, self.dependent) if shape is TaskShape.LONG else (
            self.first, self.independent)
        plan = PlanProposal(self.goal, 1, shape, self.request_id, steps=steps)
        return GoalState(self.goal, uuid4().hex, self.request_id, "goal", shape,
                         version=2, plan_version=2, plan=plan,
                         steps=tuple(GoalStep(s.step_id, GoalLifecycle.CREATED) for s in steps))

    def test_parallel_and_dependency_readiness(self):
        state = self.state()
        self.assertEqual([c.step_id for c in ready_candidates(state)],
                         [self.first.step_id, self.independent.step_id])
        completed = replace(state.steps[0], lifecycle=GoalLifecycle.SUCCEEDED,
                            evidence=(ContextReference("receipt", uuid4().hex),), observed=7)
        updated = replace(state, version=3, steps=(completed,) + state.steps[1:])
        self.assertEqual([c.step_id for c in ready_candidates(updated)],
                         [self.independent.step_id, self.dependent.step_id])
        failed = replace(state, steps=(replace(state.steps[0], lifecycle=GoalLifecycle.FAILED),
                                       *state.steps[1:]))
        self.assertEqual([c.step_id for c in ready_candidates(failed)], [self.independent.step_id])

    def test_batch_remains_ordered(self):
        state = self.state(TaskShape.BATCH)
        self.assertEqual([c.step_id for c in ready_candidates(state)], [self.first.step_id])
        running = replace(state, steps=(replace(state.steps[0], lifecycle=GoalLifecycle.RUNNING, attempt_id=uuid4().hex),
                                        state.steps[1]))
        self.assertEqual(ready_candidates(running), ())

    def test_cancel_pause_revision_and_stale_scan(self):
        state = self.state()
        candidate = ready_candidates(state)[0]
        self.assertTrue(candidate_current(candidate, state))
        for lifecycle in (GoalLifecycle.PAUSED, GoalLifecycle.CANCELLED, GoalLifecycle.WAITING):
            self.assertFalse(candidate_current(candidate, replace(state, lifecycle=lifecycle, version=3)))
        self.assertFalse(candidate_current(candidate, replace(state, version=3)))
        self.assertEqual(ready_candidates(replace(state, version=3, plan_version=3)), ())


class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.book = ReservationBook(clock=lambda: self.now)
        self.goal = GoalIdentity(uuid4().hex, "owner", "profile")

    def trace(self, *, goal=None, step_id=None, plan=2):
        return Correlation(uuid4().hex, uuid4().hex, "owner", "profile",
                           goal or self.goal, plan, step_id or uuid4().hex, uuid4().hex)

    def reserve(self, trace, **kwargs):
        return self.book.try_reserve(trace, ttl_s=5, deadline_s=12, **kwargs)

    def test_exclusive_resources_and_duplicate_active_step(self):
        first = self.trace()
        lease = self.reserve(first, exclusive=("desktop:session",))
        self.assertIsNotNone(lease)
        self.assertIsNone(self.reserve(self.trace(), exclusive=("desktop:session",)))
        self.assertIsNone(self.reserve(self.trace(step_id=first.step_id, plan=3)))
        other = self.reserve(self.trace(), exclusive=("file:other",))
        self.assertIsNotNone(other)
        self.assertTrue(self.book.release_after_exit(lease))
        self.assertIsNotNone(self.reserve(self.trace(), exclusive=("desktop:session",)))

    def test_start_token_is_single_use(self):
        lease = self.reserve(self.trace())
        self.assertTrue(self.book.start_once(lease))
        self.assertTrue(self.book.started(lease))
        self.assertFalse(self.book.start_once(lease))
        self.assertFalse(self.book.start_once(replace(lease, token=uuid4().hex)))
        self.assertTrue(self.book.release_after_exit(lease))
        self.assertFalse(self.book.start_once(lease))

    def test_heartbeat_deadline_and_late_result_holds_resource(self):
        trace = self.trace()
        lease = self.reserve(trace, exclusive=("desktop:session",))
        self.now = 104
        self.assertTrue(self.book.heartbeat(lease, ttl_s=100))
        self.now = 111
        self.assertTrue(self.book.result_matches(lease, trace))
        self.now = 112
        self.assertFalse(self.book.heartbeat(lease, ttl_s=10))
        self.assertFalse(self.book.result_matches(lease, trace))
        self.assertIsNone(self.reserve(self.trace(), exclusive=("desktop:session",)))
        self.assertTrue(self.book.release_after_exit(lease))
        self.assertIsNotNone(self.reserve(self.trace(), exclusive=("desktop:session",)))

    def test_revocation_wrong_token_and_other_goal(self):
        trace = self.trace()
        lease = self.reserve(trace, exclusive=("desktop:session",))
        unrelated = self.reserve(self.trace(goal=GoalIdentity(uuid4().hex, "owner", "profile")))
        self.assertFalse(self.book.result_matches(lease, self.trace()))
        forged = replace(lease, token=uuid4().hex)
        self.assertFalse(self.book.valid(forged))
        self.assertFalse(self.book.release_after_exit(forged))
        self.book.revoke_goal(self.goal, plan_version=1)
        self.assertTrue(self.book.valid(lease))
        self.book.revoke_goal(self.goal)
        self.assertFalse(self.book.valid(lease))
        self.assertTrue(self.book.valid(unrelated))
        self.assertIsNone(self.reserve(self.trace(), exclusive=("desktop:session",)))
        self.assertTrue(self.book.release_after_exit(lease))
        self.assertFalse(self.book.release_after_exit(lease))

    def test_dynamic_capacity_and_unknown_demand(self):
        demand = (CapacityDemand("ram_bytes", 6),)
        self.assertIsNone(self.reserve(self.trace(), demands=demand))
        first = self.reserve(self.trace(), demands=demand, capacity=(CapacityDemand("ram_bytes", 10),))
        self.assertIsNotNone(first)
        self.assertIsNone(self.reserve(self.trace(), demands=demand,
                                       capacity=(CapacityDemand("ram_bytes", 10),)))
        second = self.reserve(self.trace(), demands=demand,
                              capacity=(CapacityDemand("ram_bytes", 12),))
        self.assertIsNotNone(second)
        self.assertTrue(self.book.release_after_exit(first))
        self.assertIsNotNone(self.reserve(self.trace(), demands=(CapacityDemand("ram_bytes", 2),),
                                           capacity=(CapacityDemand("ram_bytes", 8),)))

    def test_two_threads_contend_without_double_reservation(self):
        barrier = Barrier(2)
        def reserve(trace):
            barrier.wait(timeout=5)
            return self.reserve(trace, exclusive=("desktop:session",))
        with ThreadPoolExecutor(max_workers=2) as pool:
            leases = list(pool.map(reserve, (self.trace(), self.trace())))
        self.assertEqual(sum(lease is not None for lease in leases), 1)

    def test_two_independent_threads_reserve_concurrently(self):
        barrier = Barrier(2)
        def reserve(key):
            lease = self.reserve(self.trace(), exclusive=(key,))
            barrier.wait(timeout=5)
            self.assertTrue(self.book.valid(lease))
            return lease
        with ThreadPoolExecutor(max_workers=2) as pool:
            leases = list(pool.map(reserve, ("file:a", "file:b")))
        self.assertEqual(len(leases), 2)
        self.assertNotEqual(leases[0], leases[1])


def fixture_binding(request, action):
    if action is None or action.capability_id not in {"read_a", "read_b", "fixture.local"}:
        return None
    return Instruction(request, ActionProposal(action.capability_id))


def fixture_result(auth, correlation, value):
    success = value is not None
    return WorkerResult(
        correlation, auth.capability.capability_id,
        ResultStatus.SUCCEEDED if success else ResultStatus.FAILED,
        EffectState.CONFIRMED if success and auth.capability.effect_kind is EffectKind.LOCAL_CHANGE else EffectState.NONE,
        value=value, evidence=(ContextReference("test_file_observation", correlation.attempt_id),) if success else (),
        arguments=auth.proposal.arguments,
    )


def file_verifier(path):
    def verify(auth, result):
        return path.exists() and result.value == path.read_text(encoding="utf-8")
    return verify


class SchedulerExecutionTests(unittest.IsolatedAsyncioTestCase):
    """Real SQLite CAS and file observations; controllable async Worker timing."""

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.core = GoalCore(ProfilePaths(self.root / "p"))
        self.origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.TEXT)
        self.conv = uuid4().hex
        self.catalog = Catalog(CapabilityHub(tuple(
            Capability(key, "files", "files", key, Support.SUPPORTED, (),
                       ValueKind.TEXT, EffectKind.READ_ONLY) for key in ("read_a", "read_b")
        )), tuple(CatalogEntry(key, key, "Read a fixture") for key in ("read_a", "read_b")), bind_input=fixture_binding)
        self.scheduler = CanonicalScheduler(self.core)
        self.addAsyncCleanup(self.scheduler.drain)
        self.gate = asyncio.Event()
        async def release_gate():
            self.gate.set()
        self.addAsyncCleanup(release_gate)
        self.started = {key: asyncio.Event() for key in ("read_a", "read_b")}
        self.count = {key: 0 for key in self.started}
        test = self

        class Reader:
            async def run(self, auth, *, correlation):
                key = auth.capability.capability_id
                test.count[key] += 1
                test.started[key].set()
                await test.gate.wait()
                value = await asyncio.to_thread((test.root / key).read_text, encoding="utf-8")
                return fixture_result(auth, correlation, value)

        for key in self.started:
            (self.root / key).write_text(key, encoding="utf-8")
        self.workers = {key: Reader() for key in self.started}
        self.verifiers = {key: file_verifier(self.root / key) for key in self.started}

    def plan(self, *keys):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Dosyaları oku")
        decision = BrainDecision(request, DecisionKind.TASK, "Oku", GoalRelation.NEW,
                                 task_shape=TaskShape.LONG)
        state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
        plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                            steps=tuple(PlanStep(uuid4().hex, ActionProposal(key), key, "observed")
                                        for key in keys))
        state = self.core.install_plan(plan, request, self.conv, origin=self.origin,
                                       catalog=self.catalog)
        return request, state

    def current(self, request, state):
        return self.core.read(state.identity.goal_id, self.conv, request, origin=self.origin)

    def run_step(self, request, candidate, key, **kw):
        return self.scheduler.run_read_step(candidate, request, self.conv,
                   origin=self.origin, catalog=self.catalog, workers=self.workers, verifiers=self.verifiers, **kw)

    async def wait_started(self, key):
        await asyncio.wait_for(self.started[key].wait(), 5)

    async def test_independent_real_reads_and_duplicate_start(self):
        request, state = self.plan("read_a", "read_b")
        first = ready_candidates(state)[0]
        a = asyncio.create_task(self.run_step(request, first, "read_a", exclusive=("file:a",)))
        try:
            await self.wait_started("read_a")
            self.assertIsNone(await self.run_step(request, first, "read_a"))
            live = self.current(request, state)
            second = ready_candidates(live)[0]
            b = asyncio.create_task(self.run_step(request, second, "read_b", exclusive=("file:b",)))
            await self.wait_started("read_b")
            self.assertFalse(a.done())
            self.assertFalse(b.done())
        finally:
            self.gate.set()
        await asyncio.gather(a, b)
        current = self.current(request, state)
        self.assertEqual(current.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual([s.observed for s in current.steps], ["read_a", "read_b"])
        self.assertEqual(self.count, {"read_a": 1, "read_b": 1})

    async def test_conflicting_resource_waits_and_ui_await_can_end(self):
        req1, first = self.plan("read_a")
        req2, second = self.plan("read_b")
        a = asyncio.create_task(self.run_step(req1, ready_candidates(first)[0], "read_a",
                                             exclusive=("desktop:session",)))
        try:
            await self.wait_started("read_a")
            a.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await a
            self.assertIsNone(await self.run_step(req2, ready_candidates(second)[0], "read_b",
                                                 exclusive=("desktop:session",)))
            self.assertEqual(self.count["read_b"], 0)
        finally:
            self.gate.set()
        await self.scheduler.drain()
        self.assertEqual(self.current(req1, first).lifecycle, GoalLifecycle.SUCCEEDED)
        await self.run_step(req2, ready_candidates(second)[0], "read_b",
                            exclusive=("desktop:session",))
        self.assertEqual(self.current(req2, second).lifecycle, GoalLifecycle.SUCCEEDED)

    def control(self, state, relation):
        origin = replace(self.origin, available_references=(state.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Hedef kontrolü")
        decision = BrainDecision(request, DecisionKind.TASK, "Kontrol", relation,
                                 task_shape=TaskShape.DIRECT, references=(state.card.reference,))
        result = self.core.resolve(decision, self.conv, origin=origin, cards=(state.card,))
        self.assertIsNotNone(result.state)
        return result.state

    def cancel(self, state):
        return self.control(state, GoalRelation.CANCEL)

    async def test_cancel_after_scan_and_late_result_rejected(self):
        request, state = self.plan("read_a")
        candidate = ready_candidates(state)[0]
        self.cancel(state)
        self.assertIsNone(await self.run_step(request, candidate, "read_a"))
        self.assertEqual(self.count["read_a"], 0)
        request, state = self.plan("read_a")
        a = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a"))
        try:
            await self.wait_started("read_a")
            self.cancel(self.current(request, state))
        finally:
            self.gate.set()
        self.assertIsNone(await a)
        result = self.current(request, state)
        self.assertEqual(result.lifecycle, GoalLifecycle.CANCELLED)
        self.assertFalse(result.steps[0].evidence)
        self.assertEqual(self.count["read_a"], 1)

    async def test_expired_result_does_not_free_resource_until_exit(self):
        request, state = self.plan("read_a")
        req2, second = self.plan("read_b")
        a = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a",
                                             exclusive=("desktop:session",), deadline_s=1))
        try:
            await self.wait_started("read_a")
            async def expired():
                while self.current(request, state).lifecycle is GoalLifecycle.RUNNING:
                    await asyncio.sleep(0.02)
            await asyncio.wait_for(expired(), 5)
            self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.FAILED)
            self.assertFalse(a.done())  # physical worker is still gated
            self.assertIsNone(await self.run_step(req2, ready_candidates(second)[0], "read_b",
                                                 exclusive=("desktop:session",)))
            self.assertEqual(self.count["read_b"], 0)
        finally:
            self.gate.set()
        await a
        self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.FAILED)
        self.assertFalse(self.current(request, state).steps[0].evidence)

    async def test_execution_record_survives_reopen_and_matches_receipt(self):
        request, state = self.plan("read_a")
        task = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a"))
        try:
            await self.wait_started("read_a")
            reopened = GoalCore(ProfilePaths(self.root / "p"))
            records = reopened.execution_records(state.identity.goal_id, self.conv,
                                                  request, origin=self.origin)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].status, AttemptStatus.STARTED)
            self.assertIsNone(records[0].evidence)
            with self.assertRaises(GoalConflict):
                reopened.execution_records(state.identity.goal_id, uuid4().hex,
                                           request, origin=self.origin)
        finally:
            self.gate.set()
        result = await task
        records = reopened.execution_records(state.identity.goal_id, self.conv,
                                               request, origin=self.origin)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, AttemptStatus.ACCEPTED)
        self.assertEqual(records[0].evidence, result.steps[0].evidence[0])
        self.assertEqual(records[0].observed, "read_a")
        self.assertIsNone(records[0].problem)
        self.assertEqual(self.count["read_a"], 1)

    async def test_execution_record_interrupted_not_late_success(self):
        request, state = self.plan("read_a")
        task = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a"))
        try:
            await self.wait_started("read_a")
            self.cancel(self.current(request, state))
        finally:
            self.gate.set()
        self.assertIsNone(await task)
        records = self.core.execution_records(state.identity.goal_id, self.conv,
                                                request, origin=self.origin)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, AttemptStatus.INTERRUPTED)
        self.assertIsNone(records[0].evidence)
        self.assertEqual(records[0].problem, "attempt_interrupted")
        self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.CANCELLED)

    async def test_process_exit_before_receipt_never_retries_and_after_receipt_stays_done(self):
        # A real child process uses the same Core, Scheduler and Worker boundary.
        # No synthetic SQL state injection; exit bypasses normal asyncio cleanup.
        child = """
import asyncio, os, sys
from pathlib import Path
from datetime import datetime, timezone
from jarvis.core_goals import GoalCore
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.scheduler import CanonicalScheduler, ready_candidates
from jarvis.capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import Instruction
from jarvis.runtime import ResultStatus, EffectState
from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape, ActionProposal
from jarvis.worker import WorkerResult

root, conv, session, req, goal, phase = sys.argv[1:]
core = GoalCore(ProfilePaths(Path(root) / "p"))
origin = RequestOrigin(session, "local", "p", RequestSource.TEXT)
request = origin.create(req, datetime.now(timezone.utc), text="Dosyalari oku")
catalog = Catalog(CapabilityHub(tuple(
    Capability(key, "files", "files", key, Support.SUPPORTED, (),
               ValueKind.TEXT, EffectKind.READ_ONLY) for key in ("read_a", "read_b")
)), tuple(CatalogEntry(key, key, "Read a fixture") for key in ("read_a", "read_b")), bind_input=Instruction)
state = core.read(goal, conv, request, origin=origin)
class Reader:
    async def run(self, auth, *, correlation):
        value = (Path(root) / "read_a").read_text(encoding="utf-8")
        if phase == "before_receipt":
            os._exit(42)
        return WorkerResult(correlation, "read_a", ResultStatus.SUCCEEDED, EffectState.NONE, value,
                            (ContextReference("file", correlation.attempt_id),))
async def work():
    result = await CanonicalScheduler(core).run_read_step(
        ready_candidates(state)[0], request, conv, origin=origin, catalog=catalog,
        workers={"read_a": Reader()}, verifiers={"read_a": lambda a,r: r.value == (Path(root) / "read_a").read_text()})
    assert result is not None and result.lifecycle.value == "succeeded"
    os._exit(42)
asyncio.run(work())
"""
        for phase, expected in (("before_receipt", GoalLifecycle.UNKNOWN),
                                ("after_receipt", GoalLifecycle.SUCCEEDED)):
            request, state = self.plan("read_a")
            proc = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-c", child, str(self.root), self.conv,
                                 request.session_id, request.request_id,
                                 state.identity.goal_id, phase],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 42, proc.stderr)
            reopened = GoalCore(ProfilePaths(self.root / "p"))
            self.assertEqual(reopened.recover_after_process_exit(),
                             1 if phase == "before_receipt" else 0)
            recovered = reopened.read(state.identity.goal_id, self.conv, request,
                                      origin=self.origin)
            self.assertEqual(recovered.lifecycle, expected)
            self.assertEqual(ready_candidates(recovered), ())
            records = reopened.execution_records(state.identity.goal_id, self.conv,
                                                 request, origin=self.origin)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].status, AttemptStatus.INTERRUPTED
                             if phase == "before_receipt" else AttemptStatus.ACCEPTED)
            self.assertEqual(bool(records[0].evidence), phase == "after_receipt")
            self.assertEqual(records[0].observed, "read_a" if phase == "after_receipt" else None)
            summary = describe_resolution(GoalResolution(state=recovered))
            if phase == "before_receipt":
                self.assertIn("1 belirsiz", summary)
                self.assertIn("uzlaştırma olmadan tekrarlanmaz", summary)
                self.assertNotIn("kanıtla tamamlandı", summary)
            else:
                self.assertIn("1 kanıtlı", summary)
            self.assertEqual(reopened.recover_after_process_exit(), 0)
            self.assertEqual(reopened.read(state.identity.goal_id, self.conv, request,
                                           origin=self.origin), recovered)

    async def test_artifact_dependency_is_bound_only_after_verified_read(self):
        reference = ContextReference("artifact", uuid4().hex)
        source = self.root / "read_a"
        producer = replace(self.catalog.hub.get("read_a"), result_kind=ValueKind.REFERENCE)
        consumer = replace(self.catalog.hub.get("read_b"),
                           arguments=(ArgumentSpec("document", ValueKind.REFERENCE),))
        def bind(request, action):
            if action.capability_id == "read_b":
                expected = (Argument("document", reference),)
                return Instruction(request, action) if action.arguments == expected else None
            return fixture_binding(request, action)

        self.catalog = replace(self.catalog, hub=CapabilityHub((producer, consumer)), bind_input=bind)

        for verified in (True, False):
            with self.subTest(verified=verified):
                consumed = []
                class Produce:
                    async def run(self, auth, *, correlation):
                        return fixture_result(auth, correlation, reference)
                class Consume:
                    async def run(self, auth, *, correlation):
                        self_ref = auth.proposal.arguments[0].value
                        consumed.append((self_ref, auth.scope.available_references))
                        return fixture_result(auth, correlation, "checked")

                def verify(auth, result):
                    if not verified:
                        return False
                    return ArtifactEvidence(result.value, auth.request.owner_id, auth.request.profile_id,
                                            auth.request.request_id, str(source), "fixture-version")

                self.workers = {"read_a": Produce(), "read_b": Consume()}
                self.verifiers = {"read_a": verify, "read_b": lambda auth, result: result.value == "checked"}
                request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Test dosyasini dogrula")
                decision = BrainDecision(request, DecisionKind.TASK, "Oku", GoalRelation.NEW, task_shape=TaskShape.LONG)
                state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
                first = PlanStep(uuid4().hex, ActionProposal("read_a"), "Read", "Verified")
                second = PlanStep(uuid4().hex, ActionProposal("read_b"), "Verify", "Checked",
                                  dependencies=(first.step_id,), inputs=(StepInput("document", first.step_id),))
                plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                                    steps=(first, second))
                literal = replace(second, inputs=(), action=ActionProposal(
                    "read_b", (Argument("document", reference),)))
                with self.assertRaises(ValueError):
                    self.core.install_plan(replace(plan, steps=(first, literal)), request, self.conv,
                                           origin=self.origin, catalog=self.catalog)
                state = self.core.install_plan(plan, request, self.conv, origin=self.origin, catalog=self.catalog)
                final = await self.scheduler.run_ready_reads(state.identity, request, self.conv, origin=self.origin, requirements=lambda _: ((), ()),
                    catalog=self.catalog, workers=self.workers, verifiers=self.verifiers)
                self.assertEqual(consumed, [(reference, (reference,))] if verified else [])
                self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED if verified else GoalLifecycle.FAILED)
                self.assertEqual(self.origin.available_references, ())

    async def test_verified_artifact_is_persisted_with_goal_and_provenance(self):
        from hashlib import sha256
        ref = ContextReference("artifact", uuid4().hex)
        path = self.root / "read_a"
        old = self.catalog.hub.get("read_a")
        capability = replace(old, result_kind=ValueKind.REFERENCE)
        self.catalog = Catalog(CapabilityHub((capability,)), (self.catalog.entries[0],), bind_input=fixture_binding)

        class Reader:
            async def run(self, auth, *, correlation):
                return fixture_result(auth, correlation, ref)

            def inspect_artifact(self, reference):
                if reference == ref:
                    return str(path), sha256(path.read_bytes()).hexdigest()
                return None

        def verify(auth, result):
            return ArtifactEvidence(result.value, auth.request.owner_id, auth.request.profile_id,
                                    auth.request.request_id, *self.workers["read_a"].inspect_artifact(result.value))

        self.verifiers = {"read_a": verify}
        self.workers = {"read_a": Reader()}
        request, state = self.plan("read_a")
        result = await self.run_step(request, ready_candidates(state)[0], "read_a")
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        reopened = GoalCore(ProfilePaths(self.root / "p"))
        records = reopened.execution_records(state.identity.goal_id, self.conv,
                                             request, origin=self.origin)
        self.assertEqual(records[0].observed, ref)
        self.assertEqual(records[0].artifact.reference, ref)
        self.assertEqual(records[0].artifact.profile_id, "p")
        self.assertEqual(records[0].artifact.request_id, request.request_id)
        self.assertEqual(records[0].artifact.version, sha256(path.read_bytes()).hexdigest())
        self.assertEqual(reopened.read(state.identity.goal_id, self.conv, request,
                                       origin=self.origin).steps[0].observed, ref)
        self.assertIn(str(path), reopened.delivery(result, workers=self.workers))
        path.write_text("changed", encoding="utf-8")
        message = reopened.delivery(result, workers=self.workers)
        self.assertIn("açılamıyor", message)
        self.assertNotIn(str(path), message)
        path.unlink()
        message = reopened.delivery(result, workers=self.workers)
        self.assertIn("açılamıyor", message)
        self.assertNotIn(str(path), message)
        request, state = self.plan("read_a")
        failed = await self.run_step(request, ready_candidates(state)[0], "read_a")
        self.assertEqual(failed.lifecycle, GoalLifecycle.FAILED)
        records = reopened.execution_records(state.identity.goal_id, self.conv,
                                             request, origin=self.origin)
        self.assertEqual(records[0].status, AttemptStatus.REJECTED)
        self.assertIsNone(records[0].artifact)

    async def test_effect_admission_crash_never_retries_uncertain_operation(self):
        # Run the real admission, Worker, verifier and SQLite CAS in a separate process.
        child = r"""
import asyncio, os, sys
from datetime import datetime, timezone
from pathlib import Path
from jarvis.capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import Instruction, effect_target
from jarvis.core_goals import GoalCore
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.runtime import EffectState, ResultStatus, WorkerResult
from jarvis.scheduler import CanonicalScheduler, ready_candidates
from jarvis.__main__ import profile_owner

root, conv, session, req, goal, phase = sys.argv[1:]
profile = ProfilePaths(Path(root) / "p")
path = Path(root) / phase
origin = RequestOrigin(session, "local", "p", RequestSource.TEXT)
request = origin.create(req, datetime.now(timezone.utc), text="Dosyalari oku")
key = "fixture.local"
cap = Capability(key, "files", "files", "Write fixture", Support.SUPPORTED, (),
                 ValueKind.TEXT, EffectKind.LOCAL_CHANGE)
catalog = Catalog(CapabilityHub((cap,)), (CatalogEntry(key, "Write", "Write fixture"),),
                  bind_input=Instruction)

class Writer:
    async def run_guarded(self, auth, admit):
        op = auth.correlation.attempt_id
        assert admit(str(path))
        if phase == "before_effect":
            os._exit(42)
        with path.open("a", encoding="utf-8") as output:
            output.write(op + "\n")
            output.flush()
            os.fsync(output.fileno())
        if phase == "after_effect":
            os._exit(42)
        return WorkerResult(auth.correlation, key, ResultStatus.SUCCEEDED, EffectState.CONFIRMED,
                            op, (ContextReference("file", op), effect_target(auth.proposal, str(path))),
                            arguments=auth.proposal.arguments)

def verify(auth, result):
    return (result.value == auth.correlation.attempt_id
            and path.read_text().splitlines() == [result.value])

with profile_owner(profile):
    core = GoalCore(profile)
    state = core.read(goal, conv, request, origin=origin)
    if phase == "before_commit":
        original = core._write_state
        def crash(db, old, new):
            original(db, old, new)
            if new.lifecycle.value == "succeeded":
                assert db.execute("SELECT status FROM effect_journal WHERE goal_id=?", (goal,)).fetchone() == ("confirmed",)
                os._exit(42)
        core._write_state = crash
    result = asyncio.run(CanonicalScheduler(core).run_step(
        ready_candidates(state)[0], request, conv, origin=origin, catalog=catalog,
        workers={key: Writer()}, verifiers={key: verify}, exclusive=(str(path),), allow_local_change=True))
    assert result.lifecycle.value == "succeeded" and phase == "after_receipt"
    os._exit(42)
"""
        for phase in ("before_effect", "after_effect", "before_commit", "after_receipt"):
            request, state = self.local_plan()
            path = self.root / phase
            proc = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-c", child, str(self.root), self.conv,
                                 request.session_id, request.request_id,
                                 state.identity.goal_id, phase],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 42, proc.stderr)
            reopened = GoalCore(ProfilePaths(self.root / "p"))
            before, = reopened.effect_records(state.identity.goal_id, self.conv, request,
                                              origin=self.origin)
            confirmed = phase == "after_receipt"
            self.assertEqual(before.status, EffectStatus.CONFIRMED if confirmed else EffectStatus.INTENT)
            self.assertEqual(reopened.recover_after_process_exit(), 0 if confirmed else 1)
            row, = reopened.effect_records(state.identity.goal_id, self.conv, request,
                                          origin=self.origin)
            self.assertEqual(row.operation_id, before.operation_id)
            self.assertEqual(row.target_digest, before.target_digest)
            self.assertEqual(row.operation_id, row.attempt_id)
            self.assertEqual(row.status, EffectStatus.CONFIRMED if confirmed else EffectStatus.UNKNOWN)
            self.assertEqual(bool(row.receipt), confirmed)
            recovered = reopened.read(state.identity.goal_id, self.conv, request, origin=self.origin)
            self.assertEqual(ready_candidates(recovered), ())
            self.assertEqual(recovered.lifecycle, GoalLifecycle.SUCCEEDED if confirmed
                             else GoalLifecycle.UNKNOWN)
            attempt, = reopened.execution_records(state.identity.goal_id, self.conv, request,
                                                 origin=self.origin)
            self.assertEqual(attempt.status, AttemptStatus.ACCEPTED if confirmed
                             else AttemptStatus.INTERRUPTED)
            self.assertEqual(bool(attempt.evidence), confirmed)
            self.assertEqual(reopened.recover_after_process_exit(), 0)
            with self.assertRaises(GoalConflict):
                reopened.effect_records(state.identity.goal_id, uuid4().hex, request,
                                        origin=self.origin)
            class Observer:
                def observe_effect(self, operation, capability):
                    if path.read_text().splitlines() == [operation]:
                        return ActionProposal(capability), str(path)
                    return None

            self.assertEqual(reopened.reconcile(recovered, workers={"fixture.local": Observer()}),
                             (row.operation_id,) if phase in ("after_effect", "before_commit") else ())
            self.assertEqual(reopened.read(state.identity.goal_id, self.conv, request, origin=self.origin), recovered)
            self.assertIsNone(await self.scheduler.run_step(
                ready_candidates(state)[0], request, self.conv, origin=self.origin, catalog=self.catalog,
                workers={}, exclusive=(str(path),), allow_local_change=True))
            if phase == "before_effect":
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_text(encoding="utf-8").splitlines(), [row.operation_id])

    async def test_timeout_storage_error_retains_resource_until_exit(self):
        from unittest.mock import patch
        request, state = self.plan("read_a")
        req2, second = self.plan("read_b")
        broken = asyncio.Event()
        loop = asyncio.get_running_loop()
        def fail(*args, **kwargs):
            loop.call_soon_threadsafe(broken.set)
            raise RuntimeError("storage unavailable")
        with patch.object(self.core, "abandon_step", side_effect=fail):
            task = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a",
                                                      exclusive=("desktop:session",), deadline_s=1))
            try:
                await self.wait_started("read_a")
                await asyncio.wait_for(broken.wait(), 5)
                self.assertFalse(task.done())
                self.assertIsNone(await self.run_step(req2, ready_candidates(second)[0], "read_b",
                                                      exclusive=("desktop:session",)))
            finally:
                self.gate.set()
            with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
                await task

    async def test_worker_self_cancel_does_not_leave_running_state(self):
        request, state = self.plan("read_a")
        class Reader:
            async def run(self, auth, *, correlation):
                raise asyncio.CancelledError()
        result = await self.scheduler.run_step(ready_candidates(state)[0], request, self.conv,
            origin=self.origin, catalog=self.catalog, workers={"read_a": Reader()}, verifiers=self.verifiers)
        self.assertEqual(result.lifecycle, GoalLifecycle.FAILED)
        self.assertFalse(result.steps[0].evidence)

    async def test_manual_dispatch_respects_accepted_plan_deadline(self):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Oku")
        decision = BrainDecision(request, DecisionKind.TASK, "Oku", GoalRelation.NEW,
                                 task_shape=TaskShape.LONG)
        state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
        plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                            steps=(PlanStep(uuid4().hex, ActionProposal("read_a"),
                                            "Oku", "observed", wait_limit_s=1),))
        state = self.core.install_plan(plan, request, self.conv, origin=self.origin, catalog=self.catalog)
        task = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a",
                                                  deadline_s=60))
        try:
            await self.wait_started("read_a")
            async def expired():
                while self.current(request, state).lifecycle is GoalLifecycle.RUNNING:
                    await asyncio.sleep(0.02)
            await asyncio.wait_for(expired(), 5)
            self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.FAILED)
            self.assertFalse(task.done())
        finally:
            self.gate.set()
        await task

    def local_plan(self):
        capability = Capability("fixture.local", "files", "files", "Write fixture",
                                Support.SUPPORTED, (), ValueKind.TEXT, EffectKind.LOCAL_CHANGE)
        self.catalog = Catalog(CapabilityHub((capability,)),
                               (CatalogEntry("fixture.local", "Write", "Write fixture"),), bind_input=fixture_binding)
        request, state = self.plan("fixture.local")
        return request, state

    async def test_voice_foreground_read_waits_behind_planned_desktop_effect(self):
        from unittest.mock import Mock
        from jarvis.__main__ import run_windows_step
        from jarvis.core import Receipt, TrustedScope, authorize
        from jarvis.windows_device import WindowsDevice
        from jarvis.windows_worker import WindowsWorker

        request, state = self.local_plan()
        entered, finish = asyncio.Event(), asyncio.Event()
        path = self.root / "planned-effect.txt"

        class PlannedDesktop:
            async def run_guarded(self, auth, admit):
                assert admit(str(path))
                entered.set()
                await finish.wait()
                path.write_text("saved", encoding="utf-8")
                result = fixture_result(auth, auth.correlation, "saved")
                return replace(result, evidence=result.evidence + (effect_target(auth.proposal, str(path)),))

        source = replace(self.origin, source=RequestSource.VOICE)
        spoken = source.create(uuid4().hex, datetime.now(timezone.utc), text="Ön plandaki pencerenin kontrollerini say.")
        action = ActionProposal("pc.read_foreground_controls", (Argument("scope", "foreground"),))
        scope = TrustedScope(spoken.profile_id, spoken.session_id, spoken.owner_id, spoken.request_id)
        device = Mock(spec=WindowsDevice)
        device.observe_foreground_controls.return_value = Mock(complete=True, controls=[object()])
        worker = WindowsWorker(device)
        decision = BrainDecision(spoken, DecisionKind.TASK, "Count", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT, action=action)
        verdict = authorize(decision, worker.catalog, scope,
                            instruction=worker.catalog.bind_input(spoken, action))
        plan = asyncio.create_task(self.scheduler.run_step(
            ready_candidates(state)[0], request, self.conv, origin=self.origin, catalog=self.catalog,
            workers={"fixture.local": PlannedDesktop()}, verifiers={"fixture.local": file_verifier(path)},
            allow_local_change=True, exclusive=("windows:desktop",)))
        read = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            read = asyncio.create_task(run_windows_step(
                verdict, worker.registry, worker.verifiers, scope,
                direct=(self.core, self.conv, source), can_apply=lambda: True, plans=self.scheduler))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(read), 0.15)
            device.observe_foreground_controls.assert_not_called()
        finally:
            finish.set()
            result = await plan
            if read is not None:
                receipt, _, _, recorded = await read

        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertIsInstance(receipt, Receipt)
        self.assertEqual(receipt.observed, 0)
        self.assertEqual(recorded.lifecycle, GoalLifecycle.SUCCEEDED)
        device.observe_foreground_controls.assert_called_once()

    async def test_contended_short_desktop_shares_plan_reservation(self):
        for short_first in (False, True):
            request, plan = self.plan("read_a")
            short_request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Local fixture")
            entered, release = asyncio.Event(), asyncio.Event()
            order = []
            self.gate.set()

            async def hold_or_write(label):
                if not order:
                    order.append(label)
                    entered.set()
                    await release.wait()
                else:
                    order.append(label)

            class Planned:
                async def run(self, auth, *, correlation):
                    await hold_or_write("plan")
                    return fixture_result(auth, correlation, "read_a")

            async def planned():
                return await self.scheduler.run_ready_reads(
                    plan.identity, request, self.conv, origin=self.origin, catalog=self.catalog,
                    workers={"read_a": Planned()}, verifiers=self.verifiers,
                    requirements=lambda auth: (("windows:desktop",), ()))

            async def short():
                async def dispatch(live):
                    self.assertTrue(live())
                    await hold_or_write("short")
                    return "finished"
                return await self.scheduler.run_desktop(short_request, dispatch, lambda: True)

            one, two = (short, planned) if short_first else (planned, short)
            first = asyncio.create_task(one())
            second = None
            try:
                await asyncio.wait_for(entered.wait(), 2)
                second = asyncio.create_task(two())
                # Give the competing plan time to run its real SQLite authorization.
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(second), 0.20)
                self.assertEqual(len(order), 1)
            finally:
                release.set()
                await first
                if second is not None:
                    await second
            self.assertEqual(order, ["short", "plan"] if short_first else ["plan", "short"])
            self.assertEqual(self.current(request, plan).lifecycle, GoalLifecycle.SUCCEEDED)

    async def test_short_desktop_keeps_lease_after_cancel_until_native_exit(self):
        first_req, _ = self.plan("read_a")
        second_req, _ = self.plan("read_a")
        entered, release, successor = asyncio.Event(), asyncio.Event(), asyncio.Event()
        admitted = []

        async def worker(live):
            entered.set()
            await release.wait()
            admitted.append(live())

        async def next_worker(live):
            self.assertTrue(live())
            successor.set()
            return "finished"

        one = asyncio.create_task(self.scheduler.run_desktop(first_req, worker, lambda: True))
        two = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            one.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await one
            two = asyncio.create_task(self.scheduler.run_desktop(second_req, next_worker, lambda: True))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(successor.wait(), 0.10)
        finally:
            release.set()
            if two is not None:
                self.assertEqual(await asyncio.wait_for(two, 2), "finished")
        self.assertEqual(admitted, [False])

    async def test_short_desktop_cancelled_waiter_and_failed_worker_release_next(self):
        first_req, _ = self.plan("read_a")
        second_req, _ = self.plan("read_a")
        third_req, _ = self.plan("read_a")
        entered, release = asyncio.Event(), asyncio.Event()

        async def worker(live):
            entered.set()
            await release.wait()
            raise RuntimeError("fixture failure")

        async def uninvoked(live):
            self.fail("cancelled waiting operation acquired desktop")

        allowed = True
        one = asyncio.create_task(self.scheduler.run_desktop(first_req, worker, lambda: True))
        two = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            two = asyncio.create_task(self.scheduler.run_desktop(second_req, uninvoked, lambda: allowed))
            await asyncio.sleep(0)
            self.assertFalse(two.done())
            allowed = False
        finally:
            release.set()
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                await one

        async def next_worker(live):
            return live()

        self.assertIsNone(await two)
        self.assertTrue(await self.scheduler.run_desktop(third_req, next_worker, lambda: True))

    async def test_short_windows_effect_waits_before_core_claim_and_never_replays(self):
        from unittest.mock import Mock
        from jarvis.__main__ import control_proposal, run_windows_step
        from jarvis.core import Receipt, TrustedScope, authorize
        from jarvis.request import UIInput
        from jarvis.windows_device import WindowsDevice
        from jarvis.windows_worker import WindowsWorker

        device = Mock(spec=WindowsDevice)
        worker = WindowsWorker(device)
        key = "pc.minimize_window"
        origin = replace(self.origin, source=RequestSource.UI)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), ui=UIInput(key))
        action = control_proposal(key, "notepad|1000.101." + "a" * 64)
        scope = TrustedScope(request.profile_id, request.session_id, request.owner_id, request.request_id)
        verdict = authorize(Instruction(request, action), worker.typed_catalog, scope)
        entered, release = Event(), Event()

        def minimize(binding, minimizing, *, admit):
            self.assertTrue(admit("fixture-window"))
            self.assertFalse(admit("fixture-window"))
            return "fixture-window"

        device.set_packaged_window_state.side_effect = minimize
        plans = SchedulerSession(self.core, catalog=worker.typed_catalog, workers=worker.registry,
                                 verifiers=worker.verifiers, report=lambda _: None)
        self.addAsyncCleanup(asyncio.to_thread, plans.close)

        async def occupying(live):
            self.assertTrue(live())
            entered.set()
            self.assertTrue(await asyncio.to_thread(release.wait, 5))

        async def effect():
            return await run_windows_step(verdict, worker.registry, worker.verifiers, scope,
                                          direct=(self.core, self.conv, origin), plans=plans)

        first = asyncio.create_task(plans.run_desktop(request, occupying, None))
        second = None
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            second = asyncio.create_task(effect())
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(second), 0.10)
            device.set_packaged_window_state.assert_not_called()
            self.assertFalse(self.core.pending_results(self.conv))
        finally:
            release.set()
            await first
        receipt, _, _, state = await second
        self.assertIsInstance(receipt, Receipt)
        self.assertEqual(state.lifecycle, GoalLifecycle.SUCCEEDED)
        with self.assertRaisesRegex(GoalConflict, "duplicate_request"):
            await effect()
        device.set_packaged_window_state.assert_called_once()

    async def test_direct_volume_waits_for_plan_in_another_worker_instance(self):
        from jarvis.__main__ import run_windows_step
        from jarvis.core import authorize, TrustedScope
        from jarvis.decision import Argument
        from jarvis.windows_device import Level
        from jarvis.windows_worker import WindowsWorker

        observed, release, direct_started, direct_read=Event(),Event(),Event(),Event()
        class Device:
            value=25
            writes=[]
            reads=0
            def read_level(self,cap):
                self.reads+=1
                if self.reads==1:
                    observed.set()
                    if not release.wait(6): raise RuntimeError("fixture timed out")
                if self.reads>=3: direct_read.set()
                return Level("fixture-output",self.value)
            def write_level(self,cap,target,val):
                self.writes.append(val)
                self.value=val
        dev=Device()
        worker=WindowsWorker(dev)
        direct_worker=WindowsWorker(dev)
        cap="pc.set_volume"
        req=self.origin.create(uuid4().hex,datetime.now(timezone.utc),text="Sesi %26 yap")
        other=self.origin.create(uuid4().hex,datetime.now(timezone.utc),text="Sesi %27 yap")
        prior=direct_worker.run_guarded
        async def traced(authorization,admit):
            if authorization.request==other: direct_started.set()
            return await prior(authorization,admit)
        direct_worker.run_guarded=traced
        state=self.core.resolve(BrainDecision(req,DecisionKind.TASK,"Ses",GoalRelation.NEW,
                        task_shape=TaskShape.LONG),self.conv,origin=self.origin,cards=()).state
        act=ActionProposal(cap,(Argument("level",26),))
        plan=PlanProposal(state.identity,state.version,TaskShape.LONG,req.request_id,
                          steps=(PlanStep(uuid4().hex,act,"Ses","observed"),))
        state=self.core.install_plan(plan,req,self.conv,origin=self.origin,catalog=worker.catalog)
        direct_ins=Instruction(other,ActionProposal(cap,(Argument("level",27),)))
        scope=TrustedScope(other.profile_id,other.session_id,other.owner_id,request_id=other.request_id)
        verdict=authorize(direct_ins,worker.catalog,scope)
        sched=SchedulerSession(self.core,catalog=worker.catalog,workers=worker.registry,
                              verifiers=worker.verifiers,report=lambda _:None)
        task=None
        try:
            sched.submit_approved(state,req,self.conv,origin=self.origin,approved=26)
            self.assertTrue(await asyncio.to_thread(observed.wait,4))
            task=asyncio.create_task(run_windows_step(verdict,direct_worker.registry,direct_worker.verifiers,scope,
                                                      direct=(self.core,self.conv,self.origin)))
            self.assertTrue(await asyncio.to_thread(direct_started.wait,3))
            self.assertFalse(await asyncio.to_thread(direct_read.wait,.18))
            self.assertEqual(dev.writes,[])
        finally:
            release.set()
            if task: await task
            await asyncio.to_thread(sched.close)
        self.assertEqual(dev.writes,[26,27])
        self.assertEqual(self.current(req,state).lifecycle.value,"succeeded")
    async def test_windows_volume_uses_live_effect_fence_after_reading_target(self):
        from jarvis.decision import Argument
        from jarvis.windows_device import Level
        from jarvis.windows_worker import WindowsWorker

        class Device:
            value = 25
            writes = []

            def read_level(self, key):
                first_read.set()
                if not proceed.wait(4):
                    raise RuntimeError("test device did not release")
                return Level("test endpoint", self.value)

            def write_level(self, key, target, value):
                self.writes.append((key, target, value))
                self.value = value

        first_read, proceed = Event(), Event()
        device = Device()
        worker = WindowsWorker(device)

        def setup():
            request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Sesi %26 yap")
            decision = BrainDecision(request, DecisionKind.TASK, "Ses", GoalRelation.NEW,
                                     task_shape=TaskShape.LONG)
            state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
            action = ActionProposal("pc.set_volume", (Argument("level", 26),))
            plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                                steps=(PlanStep(uuid4().hex, action, "Ses", "observed"),))
            # Test-owned independently bound input; do not trust a model plan as its own proof.
            catalog = replace(worker.catalog, bind_input=lambda req, _: Instruction(req, action))
            state = self.core.install_plan(plan, request, self.conv, origin=self.origin, catalog=catalog)
            return request, state, catalog

        async def drive(request, state, catalog):
            return await self.scheduler.run_ready(state.identity, request, self.conv,
                origin=self.origin, catalog=catalog, workers=worker.registry, verifiers=worker.verifiers,
                requirements=lambda auth: (("windows:output-volume",), ()), allow_local_change=True)

        request, state, catalog = setup()
        cancelled = asyncio.create_task(drive(request, state, catalog))
        try:
            # Bound fixture startup, not production latency: CI may schedule SQLite/executor work later.
            self.assertTrue(await asyncio.to_thread(first_read.wait, 5),
                            "guarded plan did not reach Windows observation")
            self.cancel(self.current(request, state))
        finally:
            proceed.set()
            await cancelled
        self.assertEqual(device.writes, [])
        request, state, catalog = setup()
        finished = await drive(request, state, catalog)
        self.assertEqual(device.writes, [("pc.set_volume", "test endpoint", 26)])
        self.assertEqual(finished.steps[0].observed, 26)
        self.assertEqual(finished.lifecycle, GoalLifecycle.SUCCEEDED)
        request, state, catalog = setup()
        already_set = await drive(request, state, catalog)
        self.assertEqual(already_set.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(already_set.steps[0].observed, 26)
        self.assertEqual(len(device.writes), 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows file API")
    async def test_windows_document_plan_opens_only_the_file_chosen_for_save(self):
        from unittest.mock import patch
        from jarvis.windows_device import WindowsDevice
        from jarvis.windows_worker import SAVE_NEW_TEXT, OPEN_SAVED_NOTEPAD, WindowsWorker

        for mode in ("chosen", "unapproved", "substituted", "literal_identity", "no_approval", "wrong_token"):
            with self.subTest(mode=mode):
                dest = self.root.resolve() / (mode + ".txt")
                chosen = self.root.resolve() / "different.txt" if mode == "unapproved" else dest
                display = "Synthetic document 481529"
                request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Save and open the test file")
                state = self.core.resolve(BrainDecision(request, DecisionKind.TASK, "Save and open",
                    GoalRelation.NEW, task_shape=TaskShape.LONG), self.conv, origin=self.origin, cards=()).state
                token = uuid4().hex
                values = (Argument("path", str(dest)), Argument("text", token))
                save = PlanStep(uuid4().hex, ActionProposal(SAVE_NEW_TEXT, values), "Save", "Verified file")
                requested_open = ((Argument("path", str(dest.with_name("wrong.txt"))), values[1])
                                  if mode == "substituted" else values)
                identity_input = (StepInput("saved_identity", save.step_id),)
                if mode == "literal_identity":
                    requested_open += (Argument("saved_identity", "a" * 64),)
                    identity_input = ()
                opening = PlanStep(uuid4().hex, ActionProposal(OPEN_SAVED_NOTEPAD, requested_open), "Open", "Verified tab",
                                   dependencies=(save.step_id,), inputs=identity_input)
                plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id, steps=(save, opening))
                device = WindowsDevice()
                worker = WindowsWorker(device)

                catalog = worker.typed_catalog
                state = self.core.install_plan(plan, request, self.conv, origin=self.origin, catalog=catalog)
                session = SchedulerSession(self.core, catalog=catalog, workers=worker.registry,
                                           verifiers=worker.verifiers, report=lambda _: None)
                with (patch("jarvis.windows_device._handoff_notepad", return_value=True) as handoff,
                      patch.object(device, "_verify_notepad_path") as proof):
                    if mode == "no_approval":
                        session.submit(state, request, self.conv, origin=self.origin)
                        submitted = False
                    else:
                        submitted = session.submit_document(state, request, self.conv, origin=self.origin,
                            approved_path=str(chosen), approved_text=display,
                            document_token=uuid4().hex if mode == "wrong_token" else token)
                    await asyncio.to_thread(session.close)
                final = self.current(request, state)
                self.assertEqual(submitted, mode == "chosen")
                self.assertEqual(handoff.call_count, int(mode == "chosen"))
                self.assertEqual(proof.call_count, int(mode == "chosen"))
                self.assertEqual(dest.exists(), mode == "chosen")
                self.assertFalse(worker._document_inputs)
                self.assertNotIn(display, tuple(arg.value for step in final.current_plan.steps for arg in step.action.arguments))
                if mode == "chosen":
                    self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
                    self.assertEqual(dest.read_bytes(), display.encode("utf-8"))
                    self.assertEqual(final.steps[0].observed, device._saved_file_identity(dest.stat()))
                    handoff.assert_called_once_with(dest)
                self.assertFalse(dest.with_name("wrong.txt").exists())

    async def test_desktop_session_applies_only_an_approved_current_volume_step(self):
        from jarvis.decision import Argument
        from jarvis.windows_device import Level
        from jarvis.windows_worker import WindowsWorker

        class Device:
            value = 25
            writes = []

            def read_level(self, key):
                return Level("test endpoint", self.value)

            def write_level(self, key, target, value):
                self.writes.append(value)
                self.value = value

        device = Device()
        worker = WindowsWorker(device)

        def plan():
            req = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Sesi %26 yap")
            state = self.core.resolve(BrainDecision(req, DecisionKind.TASK, "Ses", GoalRelation.NEW,
                task_shape=TaskShape.LONG), self.conv, origin=self.origin, cards=()).state
            step = PlanStep(uuid4().hex, ActionProposal("pc.set_volume", (Argument("level", 26),)),
                            "Ses", "observed")
            plan = PlanProposal(state.identity, state.version, TaskShape.LONG, req.request_id,
                                steps=(step,))
            return req, self.core.install_plan(plan, req, self.conv, origin=self.origin, catalog=worker.catalog)

        async def drive(req, state, approved=None):
            session = SchedulerSession(self.core, catalog=worker.catalog, workers=worker.registry,
                                       verifiers=worker.verifiers, report=lambda _: None)
            if approved is not None:
                session.submit_approved(state, req, self.conv, origin=self.origin, approved=approved)
            else:
                session.submit(state, req, self.conv, origin=self.origin)
            await asyncio.to_thread(session.close)

        request, unapproved = plan()
        await drive(request, unapproved)
        self.assertEqual(device.writes, [])
        request, old = plan()
        self.cancel(old)
        await drive(request, old, approved=26)
        self.assertEqual(device.writes, [])
        request, older = plan()
        paused = self.control(older, GoalRelation.PAUSE)
        self.control(paused, GoalRelation.RESUME)
        await drive(request, older, approved=26)
        self.assertEqual(device.writes, [])
        request, current = plan()
        await drive(request, current, approved=27)
        self.assertEqual(device.writes, [])
        await drive(request, current, approved=26)
        self.assertEqual(device.writes, [26])
        self.assertEqual(self.current(request, current).lifecycle, GoalLifecycle.SUCCEEDED)

    async def test_guarded_local_worker_checks_effect_once_and_observes_real_file(self):
        request, state = self.local_plan()
        path = self.root / "local-effect.txt"
        calls = []
        class Writer:
            async def run_guarded(self, auth, admit):
                calls.append(admit(str(path)))
                if calls[-1] is not True:
                    raise RuntimeError("not admitted")
                path.write_text("observed", encoding="utf-8")
                calls.append(admit(str(path)))
                result = fixture_result(auth, auth.correlation, path.read_text(encoding="utf-8"))
                return replace(result, evidence=result.evidence + (effect_target(auth.proposal, str(path)),))
        workers = {"fixture.local": Writer()}
        candidate = ready_candidates(state)[0]
        kwargs = dict(origin=self.origin, catalog=self.catalog, workers=workers, verifiers={"fixture.local": file_verifier(path)},
                      allow_local_change=True)
        self.assertIsNone(await self.scheduler.run_step(candidate, request, self.conv, **kwargs))
        self.assertFalse(path.exists())
        result = await self.scheduler.run_step(candidate, request, self.conv,
                                                exclusive=("file:fixture",), **kwargs)
        self.assertEqual(calls, [True, False])
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(result.steps[0].observed, "observed")

    async def test_revised_unknown_step_keeps_original_operation_for_read_only_probe(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from time import perf_counter
        from types import SimpleNamespace
        from unittest.mock import patch
        from jarvis.__main__ import text_session
        from jarvis.brain import BrainTurn
        from jarvis.recall.memory import Memory

        profile = ProfilePaths(self.root / "p")
        self.conv = Memory(profile).create_conversation(datetime.now(timezone.utc))
        request, state = self.local_plan()
        path = self.root / "original"
        entered, release = asyncio.Event(), asyncio.Event()

        class Writer:
            async def run_guarded(self, auth, admit):
                if not admit(str(path)):
                    raise RuntimeError("not admitted")
                path.write_text(auth.correlation.attempt_id)
                entered.set()
                await release.wait()
                result = fixture_result(auth, auth.correlation, path.read_text())
                return replace(result, evidence=result.evidence + (effect_target(auth.proposal, str(path)),))

            def observe_effect(self, operation, capability):
                if path.read_text() == operation:
                    return ActionProposal(capability), str(path)
                return None

        workers = {"fixture.local": Writer()}
        task = asyncio.create_task(self.scheduler.run_step(
            ready_candidates(state)[0], request, self.conv, origin=self.origin, catalog=self.catalog,
            workers=workers, verifiers={"fixture.local": file_verifier(path)},
            allow_local_change=True, exclusive=("file:fixture",)))
        try:
            await asyncio.wait_for(entered.wait(), 4)
            async def change(_hub, _profile, context, _catalog, **kwargs):
                card, = context.goal_cards
                return BrainTurn(BrainDecision(context.request, DecisionKind.TASK, "Değiştir",
                                 GoalRelation.CHANGE, task_shape=TaskShape.DIRECT,
                                 references=(card.reference,)), 0, "test", "controlled")

            output = StringIO()
            with patch("sys.stdin", StringIO("Önceki hedefi değiştir\n")), redirect_stdout(output), \
                    patch("jarvis.__main__.brain_decide", change):
                self.assertEqual(await asyncio.to_thread(
                    text_session, profile, perf_counter(), hub=object(), conversation_id=self.conv,
                    route=ModelRoute("test", "controlled", ModelAccess.FREE_REMOTE),
                    workers=workers, catalog=self.catalog), 0)
            self.assertEqual(output.getvalue().count("eşleşen güncel durum"), 1)
            self.assertNotIn("kanıtla tamamlandı", output.getvalue())
            revised = self.current(request, state)
        finally:
            release.set()
        self.assertIsNone(await task)
        self.assertEqual(revised.lifecycle, GoalLifecycle.UNKNOWN)
        self.assertGreater(revised.plan_version, state.plan_version)
        self.assertFalse(self.core.pending_results(self.conv))
        self.assertEqual(self.current(request, state), revised)

    async def test_wrong_effect_target_cannot_confirm_an_admitted_operation(self):
        request, state = self.local_plan()
        path = self.root / "effect"
        class Writer:
            async def run_guarded(self, auth, admit):
                if not admit(str(path)):
                    raise RuntimeError("not admitted")
                path.write_text("actual")
                result = fixture_result(auth, auth.correlation, path.read_text())
                return replace(result, evidence=result.evidence + (ContextReference("effect_target", "0" * 64),))
        result = await self.scheduler.run_step(
            ready_candidates(state)[0], request, self.conv, origin=self.origin, catalog=self.catalog,
            workers={"fixture.local": Writer()}, verifiers={"fixture.local": file_verifier(path)},
            allow_local_change=True, exclusive=("file:fixture",))
        self.assertEqual(result.lifecycle, GoalLifecycle.UNKNOWN)
        row, = self.core.effect_records(state.identity.goal_id, self.conv, request, origin=self.origin)
        self.assertEqual(row.status, EffectStatus.UNKNOWN)
        self.assertIsNone(row.receipt)
        self.assertFalse(ready_candidates(result))

    async def test_cancel_before_local_effect_prevents_real_write(self):
        request, state = self.local_plan()
        path = self.root / "local-effect.txt"
        started, proceed = asyncio.Event(), asyncio.Event()
        calls = []
        class Writer:
            async def run_guarded(self, auth, admit):
                started.set()
                await proceed.wait()
                calls.append(admit(str(path)))
                if calls[-1]:
                    path.write_text("unexpected", encoding="utf-8")
                return fixture_result(auth, auth.correlation, None)
        task = asyncio.create_task(self.scheduler.run_step(
            ready_candidates(state)[0], request, self.conv, origin=self.origin,
            catalog=self.catalog, workers={"fixture.local": Writer()}, verifiers={"fixture.local": file_verifier(path)},
            allow_local_change=True, exclusive=("file:fixture",)))
        try:
            await asyncio.wait_for(started.wait(), 5)
            self.cancel(self.current(request, state))
        finally:
            proceed.set()
        self.assertIsNone(await task)
        self.assertEqual(calls, [False])
        self.assertFalse(path.exists())
        self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.UNKNOWN)

    async def test_ready_driver_runs_guarded_local_worker(self):
        request, state = self.local_plan()
        path = self.root / "auto-local.txt"
        class Writer:
            async def run_guarded(self, auth, admit):
                if not admit(str(path)):
                    raise RuntimeError("not admitted")
                path.write_text("saved", encoding="utf-8")
                result = fixture_result(auth, auth.correlation, path.read_text(encoding="utf-8"))
                return replace(result, evidence=result.evidence + (effect_target(auth.proposal, str(path)),))
        kwargs = dict(origin=self.origin, catalog=self.catalog,
                      workers={"fixture.local": Writer()}, verifiers={"fixture.local": file_verifier(path)}, requirements=lambda auth: (("file:auto",), ()))
        blocked = await self.scheduler.run_ready_reads(state.identity, request, self.conv, **kwargs)
        self.assertEqual(blocked, state)
        self.assertFalse(path.exists())
        finished = await self.scheduler.run_ready(state.identity, request, self.conv,
                                                   allow_local_change=True, **kwargs)
        self.assertEqual(finished.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(path.read_text(encoding="utf-8"), "saved")

    async def test_worker_heartbeat_extends_ttl_but_not_deadline(self):
        now = [100.0]
        book = ReservationBook(clock=lambda: now[0])
        scheduler = CanonicalScheduler(self.core, reservations=book)
        self.addAsyncCleanup(scheduler.drain)
        request, state = self.plan("read_a")
        reports = []
        class Reader:
            async def run_with_heartbeat(self, auth, heartbeat):
                now[0] = 102.0
                reports.append(await heartbeat())
                now[0] = 104.0
                reports.append(await heartbeat())
                return fixture_result(auth, auth.correlation, "read_a")
        result = await scheduler.run_step(ready_candidates(state)[0], request, self.conv,
             origin=self.origin, catalog=self.catalog, workers={"read_a": Reader()}, verifiers=self.verifiers,
             heartbeat_ttl_s=3, deadline_s=5)
        self.assertEqual(reports, [True, True])
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)

    async def test_expired_heartbeat_rejects_late_observation(self):
        now = [100.0]
        scheduler = CanonicalScheduler(self.core, reservations=ReservationBook(clock=lambda: now[0]))
        self.addAsyncCleanup(scheduler.drain)
        request, state = self.plan("read_a")
        reports = []
        class Reader:
            async def run_with_heartbeat(self, auth, heartbeat):
                now[0] = 103.0
                reports.append(await heartbeat())
                return fixture_result(auth, auth.correlation, "read_a")
        result = await scheduler.run_step(ready_candidates(state)[0], request, self.conv,
             origin=self.origin, catalog=self.catalog, workers={"read_a": Reader()}, verifiers=self.verifiers,
             heartbeat_ttl_s=3, deadline_s=10)
        self.assertEqual(reports, [False])
        self.assertEqual(result.lifecycle, GoalLifecycle.FAILED)
        self.assertFalse(result.steps[0].evidence)

    async def test_revised_plan_admits_independent_work_while_old_worker_drains(self):
        await self._independent_revision_while_old_worker_drains(GoalRelation.CHANGE)

    async def test_continue_with_new_source_replans_while_old_worker_drains(self):
        await self._independent_revision_while_old_worker_drains(GoalRelation.CONTINUE)

    async def _independent_revision_while_old_worker_drains(self, relation):
        request, state = self.plan("read_a")
        kwargs = dict(catalog=self.catalog, workers=self.workers, verifiers=self.verifiers,
                      requirements=lambda auth: (("file:" + auth.capability.capability_id,), ()))
        old = asyncio.create_task(self.scheduler.run_ready(state.identity, request, self.conv,
                                                           origin=self.origin, **kwargs))
        try:
            await self.wait_started("read_a")
            live = self.current(request, state)
            if relation is GoalRelation.CONTINUE:
                unchanged = self.control(live, GoalRelation.CONTINUE)
                self.assertEqual(unchanged.plan_version, live.plan_version)
                self.assertIsNotNone(live.steps[0].attempt_id)
                self.assertEqual(unchanged.steps[0], live.steps[0])
                live = unchanged
            source = ContextReference("receipt", uuid4().hex)
            references = (live.card.reference, source) if relation is GoalRelation.CONTINUE else (live.card.reference,)
            origin = replace(self.origin, available_references=references)
            revision = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Diğer dosyayı oku")
            decision = BrainDecision(revision, DecisionKind.TASK, "Diğer dosyayı oku",
                                     relation, task_shape=TaskShape.DIRECT, references=references)
            changed = self.core.resolve(decision, self.conv, origin=origin, cards=(live.card,)).state
            if relation is GoalRelation.CONTINUE:
                self.assertEqual(changed.source_references, (source,))
                self.assertEqual(changed.steps[0].lifecycle, GoalLifecycle.CREATED)
                self.assertIsNone(changed.steps[0].attempt_id)
            proposal = PlanProposal(changed.identity, changed.version, TaskShape.LONG,
                                    revision.request_id, changed.plan_version,
                                    (PlanStep(uuid4().hex, ActionProposal("read_b"), "Oku", "observed"),))
            revised = self.core.install_plan(proposal, revision, self.conv, origin=origin,
                                             catalog=self.catalog)
            new = asyncio.create_task(self.scheduler.run_ready(revised.identity, revision, self.conv,
                                                               origin=origin, **kwargs))
            await self.wait_started("read_b")
            self.assertFalse(old.done())
            self.assertEqual(self.count, {"read_a": 1, "read_b": 1})
        finally:
            self.gate.set()
        await asyncio.wait_for(old, 5)
        result = await asyncio.wait_for(new, 5)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(result.steps[0].observed, "read_b")

    async def test_driver_rescans_after_concurrent_continue_changes_version(self):
        request, state = self.plan("read_a")
        original = self.scheduler._authorize
        changed = False
        async def authorize(*args, **kwargs):
            nonlocal changed
            result = await original(*args, **kwargs)
            if not changed:
                changed = True
                self.control(self.current(request, state), GoalRelation.CONTINUE)
            return result
        self.scheduler._authorize = authorize
        self.gate.set()
        final = await asyncio.wait_for(self.scheduler.run_ready(
            state.identity, request, self.conv, origin=self.origin, catalog=self.catalog,
            workers=self.workers, verifiers=self.verifiers, requirements=lambda auth: ((), ())), 5)
        self.assertTrue(changed)
        self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(self.count["read_a"], 1)

    async def test_session_defers_plan_during_capture_then_starts_once_without_resubmit(self):
        await self._session_defers_plan_until_capture_returns(close=False)

    async def test_session_shutdown_does_not_admit_plan_until_capture_returns(self):
        await self._session_defers_plan_until_capture_returns(close=True)

    async def _session_defers_plan_until_capture_returns(self, *, close):
        request, state = self.plan("read_a")
        scan_started, finished, early_start = Event(), Event(), Event()
        session = SchedulerSession(self.core, catalog=self.catalog, workers=self.workers,
                                   verifiers=self.verifiers, report=lambda _: finished.set())
        run = session._scheduler.run_ready_reads
        authorize = session._scheduler._authorize

        async def entered(*args, **kwargs):
            scan_started.set()
            return await run(*args, **kwargs)

        async def attempted(*args, **kwargs):
            early_start.set()
            return await authorize(*args, **kwargs)

        session._scheduler.run_ready_reads = entered
        session._scheduler._authorize = attempted
        capture = session.set_capture_active
        self.gate.set()
        capture(True)
        closing = None
        try:
            session.submit(state, request, self.conv, origin=self.origin)
            self.assertTrue(await asyncio.to_thread(scan_started.wait, 3))
            self.assertFalse(await asyncio.to_thread(early_start.wait, 0.2),
                             "plan scanned for a new admission during microphone capture")
            self.assertFalse(finished.is_set())
            if close:
                closing = asyncio.create_task(asyncio.to_thread(session.close))
                self.assertFalse(await asyncio.to_thread(early_start.wait, 0.2),
                                 "draining the session bypassed physical capture")
            capture(False)
            self.assertTrue(await asyncio.to_thread(finished.wait, 3))
        finally:
            capture(False)
            if closing is None:
                await asyncio.to_thread(session.close)
            else:
                await asyncio.wait_for(closing, 5)
        self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(self.count["read_a"], 1)

    async def test_session_retires_finished_goals_without_waiting_for_another_submit(self):
        request, state = self.plan("read_a")
        session = SchedulerSession(self.core, catalog=self.catalog, workers=self.workers,
                                   verifiers=self.verifiers, report=lambda _: None)
        self.gate.set()
        try:
            session.submit(state, request, self.conv, origin=self.origin)
            async def wait_for_retirement():
                while session._bindings or session._pending:
                    await asyncio.sleep(0.01)
            try:
                await asyncio.wait_for(wait_for_retirement(), 2)
            except TimeoutError:
                self.fail(f"Finished runtime records retained: {len(session._bindings)}, {len(session._pending)}")
            final = self.current(request, state)
            self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
            self.assertEqual(final.steps[0].observed, "read_a")
            self.assertEqual(self.count["read_a"], 1)
        finally:
            await asyncio.to_thread(session.close)

    async def test_session_duplicate_terminal_submission_does_not_replay_notice_or_worker(self):
        request, state = self.plan("read_a")
        reports, drive_count = [], []
        done, replay_done = Event(), Event()
        session = SchedulerSession(self.core, catalog=self.catalog, workers=self.workers,
                                   verifiers=self.verifiers, report=reports.append)
        drive = session._drive
        async def observed(*args, **kwargs):
            try:
                return await drive(*args, **kwargs)
            finally:
                drive_count.append(1)
                (done if len(drive_count) == 1 else replay_done).set()
        session._drive = observed
        self.gate.set()
        try:
            session.submit(state, request, self.conv, origin=self.origin)
            self.assertTrue(await asyncio.to_thread(done.wait, 3))
            session.submit(state, request, self.conv, origin=self.origin)
            await asyncio.to_thread(replay_done.wait, 0.3)
        finally:
            await asyncio.to_thread(session.close)
        self.assertEqual(self.count["read_a"], 1)
        self.assertEqual(len(reports), 1)

    async def test_session_discards_replayed_binding_after_newer_plan_finishes(self):
        old_request, old = self.plan("read_a")
        old_started, release_old, new_started, release_new, new_finished = (Event() for _ in range(5))
        calls, reports = [], []
        fixture_root = self.root

        class Reader:
            async def run(self, auth, *, correlation):
                key = auth.capability.capability_id
                calls.append(key)
                if key == "read_a":
                    old_started.set()
                    if not await asyncio.to_thread(release_old.wait, 5):
                        raise RuntimeError("test did not release the old worker")
                else:
                    new_started.set()
                    if not await asyncio.to_thread(release_new.wait, 5):
                        raise RuntimeError("test did not release the new worker")
                return fixture_result(auth, correlation, (fixture_root / key).read_text(encoding="utf-8"))

        def report(result):
            reports.append(result)
            if isinstance(result, GoalState) and result.steps[0].observed == "read_b":
                new_finished.set()

        async def idle(session):
            while session._pending:
                await asyncio.sleep(0.01)

        session = SchedulerSession(self.core, catalog=self.catalog,
                                   workers={key: Reader() for key in self.workers},
                                   verifiers=self.verifiers, report=report)
        try:
            session.submit(old, old_request, self.conv, origin=self.origin)
            self.assertTrue(await asyncio.to_thread(old_started.wait, 5))
            live = self.current(old_request, old)
            ref = live.card.reference
            origin = replace(self.origin, available_references=(ref,))
            request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                    text="Diğer dosyayı oku", context=(ref,))
            decision = BrainDecision(request, DecisionKind.TASK, "Diğer dosyayı oku", GoalRelation.CHANGE,
                                     task_shape=TaskShape.DIRECT, references=(ref,))
            revised = self.core.resolve(decision, self.conv, origin=origin, cards=(live.card,)).state
            proposal = PlanProposal(revised.identity, revised.version, TaskShape.LONG,
                                    request.request_id, revised.plan_version,
                                    (PlanStep(uuid4().hex, ActionProposal("read_b"), "Oku", "observed"),))
            installed = self.core.install_plan(proposal, request, self.conv, origin=origin,
                                               catalog=self.catalog)
            session.submit(installed, request, self.conv, origin=origin)
            self.assertTrue(await asyncio.to_thread(new_started.wait, 5))
            current_binding = session._bindings[old.identity]
            session.submit(old, old_request, self.conv, origin=self.origin)
            self.assertIs(session._bindings[old.identity], current_binding)
            self.assertFalse(current_binding.revoked.is_set())
            release_new.set()
            self.assertTrue(await asyncio.to_thread(new_finished.wait, 5))
            new_key = (installed.identity, installed.plan_version)
            async def newer_driver_retired():
                while new_key in session._pending:
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(newer_driver_retired(), 5)
            self.assertIn((old.identity, old.plan_version), session._pending)
            session.submit(old, old_request, self.conv, origin=self.origin)
            release_old.set()
            await asyncio.wait_for(idle(session), 5)
            self.assertFalse(session._bindings)
            final = self.current(old_request, old)
            self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
            self.assertEqual(final.steps[0].observed, "read_b")

            session.submit(old, old_request, self.conv, origin=self.origin)
            await asyncio.wait_for(idle(session), 5)
            self.assertEqual(calls, ["read_a", "read_b"])
            self.assertEqual(reports, [final])
            self.assertFalse(session._bindings, "Rejected old plan kept a runtime binding")
        finally:
            release_new.set()
            release_old.set()
            await asyncio.to_thread(session.close)

    async def test_session_keeps_resume_sent_during_paused_driver_exit(self):
        request, state = self.plan("read_a")
        reports = []
        session = SchedulerSession(self.core, catalog=self.catalog, workers=self.workers,
                                   verifiers=self.verifiers, report=reports.append)
        entered, inspect_paused, returning_paused, retire = (Event() for _ in range(4))
        run = session._scheduler.run_ready_reads

        async def hold_paused_return(*args, **kwargs):
            entered.set()
            if not await asyncio.to_thread(inspect_paused.wait, 3):
                raise AssertionError("test did not allow the scheduler to inspect Core")
            result = await run(*args, **kwargs)
            if result.lifecycle is GoalLifecycle.PAUSED:
                returning_paused.set()
                if not await asyncio.to_thread(retire.wait, 3):
                    raise AssertionError("test did not retire the paused driver")
            return result

        session._scheduler.run_ready_reads = hold_paused_return
        self.gate.set()
        try:
            session.submit(state, request, self.conv, origin=self.origin)
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            paused = self.control(state, GoalRelation.PAUSE)
            session.submit(paused, request, self.conv, origin=self.origin)
            inspect_paused.set()
            self.assertTrue(await asyncio.to_thread(returning_paused.wait, 3))
            resumed = self.control(paused, GoalRelation.RESUME)
            resume_request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Devam")
            session.submit(resumed, resume_request, self.conv, origin=self.origin)
            session.submit(resumed, resume_request, self.conv, origin=self.origin)
        finally:
            inspect_paused.set()
            retire.set()
            await asyncio.to_thread(session.close)
        final = self.current(request, state)
        self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(final.steps[0].observed, "read_a")
        self.assertEqual(self.count["read_a"], 1)
        self.assertEqual(len(reports), 1)

    async def test_fresh_session_resumes_only_the_read_plan_on_a_new_request(self):
        original, state = self.plan("read_a")
        paused = self.control(state, GoalRelation.PAUSE)
        reopened = GoalCore(ProfilePaths(self.root / "p"))
        origin = replace(self.origin, session_id=uuid4().hex, available_references=(paused.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="İşe devam et")
        resolution = reopened.resolve(
            BrainDecision(request, DecisionKind.TASK, "Sürdür", GoalRelation.RESUME,
                          task_shape=TaskShape.DIRECT, references=(paused.card.reference,)),
            self.conv, origin=origin, cards=(paused.card,))
        reports = []
        session = SchedulerSession(reopened, catalog=self.catalog, workers=self.workers,
                                   verifiers=self.verifiers, report=reports.append)
        self.gate.set()
        try:
            session.submit(resolution.state, request, self.conv, origin=origin,
                           resumed=resolution.resumed)
        finally:
            await asyncio.to_thread(session.close)
        current = self.current(original, state)
        self.assertEqual(current.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertGreater(current.plan_version, state.plan_version)
        self.assertEqual(current.current_plan.request_id, request.request_id)
        self.assertEqual(self.count["read_a"], 1)
        self.assertEqual(len(reports), 1)

    async def test_fresh_session_never_reuses_a_planned_write_permission(self):
        original, state = self.local_plan()
        paused = self.control(state, GoalRelation.PAUSE)
        reopened = GoalCore(ProfilePaths(self.root / "p"))
        origin = replace(self.origin, session_id=uuid4().hex, available_references=(paused.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="İşe devam et")
        resolution = reopened.resolve(
            BrainDecision(request, DecisionKind.TASK, "Sürdür", GoalRelation.RESUME,
                          task_shape=TaskShape.DIRECT, references=(paused.card.reference,)),
            self.conv, origin=origin, cards=(paused.card,))
        reports = []
        session = SchedulerSession(reopened, catalog=self.catalog, workers={}, verifiers={},
                                   report=reports.append)
        try:
            session.submit(resolution.state, request, self.conv, origin=origin,
                           resumed=resolution.resumed)
        finally:
            await asyncio.to_thread(session.close)
        current = self.current(original, state)
        self.assertEqual(current.lifecycle, GoalLifecycle.CREATED)
        self.assertEqual(current.plan_version, state.plan_version)
        self.assertEqual(current.current_plan.request_id, original.request_id)
        self.assertIn("yeni onay", reports[0])
        self.assertFalse(reopened.execution_records(current.identity.goal_id, self.conv, original,
                                                    origin=self.origin))

    async def test_missing_worker_leaves_plan_unstarted_with_a_notice(self):
        request, state = self.plan("read_a")
        reports = []
        session = SchedulerSession(self.core, catalog=self.catalog, workers={}, verifiers={},
                                   report=reports.append)
        try:
            session.submit(state, request, self.conv, origin=self.origin)
        finally:
            await asyncio.to_thread(session.close)
        self.assertEqual(self.current(request, state).lifecycle, GoalLifecycle.CREATED)
        self.assertEqual(self.count["read_a"], 0)
        self.assertEqual(len(reports), 1)
        self.assertIn("yürütücü", reports[0])

    async def test_delivered_background_result_is_available_after_reopening_only_its_history(self):
        from jarvis.__main__ import background_history
        from jarvis.recall.memory import Memory
        profile = ProfilePaths(self.root / "p")
        memory = Memory(profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        request, state = self.plan("read_a")
        memory.record_request(self.conv, request, origin=self.origin)
        memory.record_reply(self.conv, request.request_id, "PLAN_PREVIEW",
                            provider_id=None, model_id=None, created_at=datetime.now(timezone.utc))
        self.gate.set()
        final = await self.scheduler.run_ready_reads(
            state.identity, request, self.conv, origin=self.origin, catalog=self.catalog,
            workers=self.workers, verifiers=self.verifiers, requirements=lambda auth: ((), ()))
        self.assertEqual(final.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(background_history(self.core, self.conv, memory.history(self.conv)), {})
        self.core.presented(final)
        reopened = GoalCore(profile)
        history = Memory(profile).history(self.conv)
        delivered = background_history(reopened, self.conv, history)
        self.assertIn("Doğrulanan sonuç: read_a", delivered[request.request_id][0])
        from jarvis.sessions.text_session_context import desktop_transcript
        visible, result = desktop_transcript(reopened, memory, self.conv, history, (), self.workers)
        self.assertEqual(visible.reply, "PLAN_PREVIEW")
        self.assertEqual(result.text.count("Doğrulanan sonuç: read_a"), 1)
        self.assertEqual(history[0].reply, "PLAN_PREVIEW")
        another = memory.create_conversation(datetime.now(timezone.utc))
        self.assertEqual(background_history(reopened, another, memory.history(another)), {})
        self.assertTrue(memory.forget_conversation(self.conv))
        self.assertEqual(background_history(reopened, self.conv, memory.history(self.conv)), {})
        self.assertEqual(self.count["read_a"], 1)

    async def test_reopening_never_delivers_a_forgotten_pending_plan_result(self):
        import io
        from contextlib import redirect_stdout
        from time import perf_counter
        from unittest.mock import patch

        from jarvis.__main__ import text_session
        from jarvis.recall.memory import Memory

        profile = ProfilePaths(self.root / "p")
        memory = Memory(profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        self.gate.set()

        async def complete(capability):
            request, state = self.plan(capability)
            memory.record_request(self.conv, request, origin=self.origin)
            result = await self.scheduler.run_ready_reads(
                state.identity, request, self.conv, origin=self.origin, catalog=self.catalog,
                workers=self.workers, verifiers=self.verifiers, requirements=lambda auth: ((), ()))
            self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
            return result

        def reopen(conversation_id):
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO()), redirect_stdout(output):
                self.assertEqual(text_session(
                    profile, perf_counter(), hub=None, conversation_id=conversation_id,
                    catalog=self.catalog, workers=self.workers, verifiers=self.verifiers), 0)
            return output.getvalue()

        from jarvis.sessions.text_session_context import desktop_transcript, pending_deliveries

        forgotten = await complete("read_a")
        other = memory.create_conversation(datetime.now(timezone.utc))
        self.assertNotIn("Do\u011frulanan sonu\u00e7:", await asyncio.to_thread(reopen, other))
        self.assertIn(forgotten, self.core.pending_results(self.conv))
        pending = pending_deliveries(self.core, memory, self.conv, self.workers, connected_desktop=True)
        _, queued = desktop_transcript(self.core, memory, self.conv, memory.history(self.conv), pending, self.workers)
        self.assertTrue(queued.visible())
        self.assertTrue(memory.forget_conversation(self.conv))
        self.assertFalse(queued.visible())
        queued.after_render()
        self.assertEqual(pending_deliveries(self.core, memory, self.conv, self.workers, connected_desktop=True), ())
        self.assertNotIn("Do\u011frulanan sonu\u00e7:", await asyncio.to_thread(reopen, self.conv))
        self.assertIn(forgotten, self.core.pending_results(self.conv))

        fresh = await complete("read_b")
        self.assertIn(fresh, self.core.pending_results(self.conv))
        for _ in range(21):
            request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Yeni sohbet")
            memory.record_request(self.conv, request, origin=self.origin)
        visible = await asyncio.to_thread(reopen, self.conv)
        self.assertIn("Doğrulanan sonuç: read_b", visible)
        self.assertNotIn("Doğrulanan sonuç: read_a", visible)
        self.assertNotIn("Doğrulanan sonuç:", await asyncio.to_thread(reopen, self.conv))
        self.assertEqual(self.count, {"read_a": 1, "read_b": 1})

    async def test_ready_driver_runs_independent_steps_without_manual_rescan(self):
        request, state = self.plan("read_a", "read_b")
        task = asyncio.create_task(self.scheduler.run_ready_reads(
            state.identity, request, self.conv, origin=self.origin,
            catalog=self.catalog, workers=self.workers, verifiers=self.verifiers,
            requirements=lambda auth: ((auth.capability.capability_id,), ())))
        try:
            await self.wait_started("read_a")
            await self.wait_started("read_b")
            self.assertFalse(task.done())
        finally:
            self.gate.set()
        result = await asyncio.wait_for(task, 10)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(self.count, {"read_a": 1, "read_b": 1})

    async def test_competing_goal_wakes_on_physical_resource_exit(self):
        req1, first = self.plan("read_a")
        req2, second = self.plan("read_b")
        seen = asyncio.Event()
        a = asyncio.create_task(self.run_step(req1, ready_candidates(first)[0], "read_a",
                                             exclusive=("desktop:session",)))
        def requirements(auth):
            seen.set()
            return ("desktop:session",), ()
        try:
            await self.wait_started("read_a")
            b = asyncio.create_task(self.scheduler.run_ready_reads(
                second.identity, req2, self.conv, origin=self.origin,
                catalog=self.catalog, workers=self.workers, verifiers=self.verifiers, requirements=requirements))
            await asyncio.wait_for(seen.wait(), 5)
            self.assertFalse(b.done())
            self.assertEqual(self.count["read_b"], 0)
        finally:
            self.gate.set()
        await a
        result = await asyncio.wait_for(b, 10)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(self.count, {"read_a": 1, "read_b": 1})

    async def test_pause_resume_fences_old_read_until_actual_exit(self):
        request, state = self.plan("read_a")
        a = asyncio.create_task(self.run_step(request, ready_candidates(state)[0], "read_a"))
        try:
            await self.wait_started("read_a")
            paused = self.control(self.current(request, state), GoalRelation.PAUSE)
            self.assertEqual(ready_candidates(paused), ())
            resumed = self.control(paused, GoalRelation.RESUME)
            candidate = ready_candidates(resumed)[0]
            self.assertIsNone(await self.run_step(request, candidate, "read_a"))
            self.assertEqual(self.count["read_a"], 1)
        finally:
            self.gate.set()
        self.assertIsNone(await a)
        live = self.current(request, state)
        self.assertFalse(live.steps[0].evidence)
        result = await self.run_step(request, ready_candidates(live)[0], "read_a")
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(self.count["read_a"], 2)

    async def test_control_priority_defers_ready_admission(self):
        request, state = self.plan("read_a")
        kwargs = dict(origin=self.origin, catalog=self.catalog, workers=self.workers, verifiers=self.verifiers,
                      requirements=lambda auth: ((), ()))
        result = await self.scheduler.run_ready_reads(
            state.identity, request, self.conv, **kwargs, control_pending=lambda: True)
        self.assertEqual(result, state)
        self.assertEqual(self.count["read_a"], 0)
        self.gate.set()
        result = await self.scheduler.run_ready_reads(state.identity, request, self.conv, **kwargs)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)

    async def test_real_probe_interface_changes_admission_without_static_limit(self):
        class Probe:
            def __init__(self):
                self.available = 5
            def sample(self):
                return ResourceSnapshot(self.available, None)
        probe = Probe()
        self.scheduler._resource_probe = probe
        request, state = self.plan("read_a")
        candidate = ready_candidates(state)[0]
        self.assertIsNone(await self.run_step(request, candidate, "read_a",
                                             demands=(CapacityDemand("ram_bytes", 6),)))
        self.assertEqual(self.count["read_a"], 0)
        probe.available = 7
        self.gate.set()
        result = await self.run_step(request, candidate, "read_a",
                                     demands=(CapacityDemand("ram_bytes", 6),))
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)


class ResourceProbeTests(unittest.TestCase):
    def test_unknown_and_zero_are_not_admission_budget(self):
        sample = ResourceSnapshot(1024, 0, None, 100)
        self.assertEqual(sample.admission_budget(),
                         (CapacityDemand("ram_bytes", 1024),
                          CapacityDemand("gpu_millicores", 100)))
        with self.assertRaises(ValueError):
            ResourceSnapshot(-1, None)
        self.assertIsNone(_available_cpu(None, (2, 4, 4), 8))
        self.assertEqual(_available_cpu((0, 0, 0), (2, 4, 4), 8), 2000)
        self.assertIsNone(_available_cpu((2, 4, 4), (1, 5, 5), 8))
        self.assertIsNone(_available_cpu((0, 0, 0), (2, 4, 4), 128))

    def test_windows_physical_memory_observation(self):
        import os
        if os.name != "nt":
            with self.assertRaises(OSError):
                WindowsResourceProbe()
            return
        sample = WindowsResourceProbe().sample()
        self.assertIsInstance(sample.ram_available_bytes, int)
        self.assertGreaterEqual(sample.ram_available_bytes, 0)
        if sample.vram_available_bytes is not None:
            self.assertGreaterEqual(sample.vram_available_bytes, 0)
        if sample.gpu_available_millicores is not None:
            self.assertTrue(0 <= sample.gpu_available_millicores <= 1000)


    def test_nvml_single_device_and_unknown_measurements(self):
        import ctypes
        class Function:
            def __init__(self, call):
                self.call = call
            def __call__(self, *args):
                return self.call(*args)

        class Library:
            count = 1
            init_status = 0
            memory_status = 0
            utilization_status = 0
            shutdowns = 0
            def __init__(self):
                def set_count(ptr):
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint))[0] = self.count
                    return 0
                def set_handle(index, ptr):
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0] = 1
                    return 0
                def memory(handle, ptr):
                    ctypes.cast(ptr, ctypes.POINTER(_NvmlMemory))[0] = _NvmlMemory(100, 60, 40)
                    return self.memory_status
                def utilization(handle, ptr):
                    ctypes.cast(ptr, ctypes.POINTER(_NvmlUtilization))[0] = _NvmlUtilization(35, 10)
                    return self.utilization_status
                def shutdown():
                    self.shutdowns += 1
                    return 0
                self.nvmlInit_v2 = Function(lambda: self.init_status)
                self.nvmlShutdown = Function(shutdown)
                self.nvmlDeviceGetCount_v2 = Function(set_count)
                self.nvmlDeviceGetHandleByIndex_v2 = Function(set_handle)
                self.nvmlDeviceGetMemoryInfo = Function(memory)
                self.nvmlDeviceGetUtilizationRates = Function(utilization)

        library = Library()
        probe = NvidiaResourceProbe(_library=library)
        self.assertEqual(probe.sample(), (60, 650))
        library.count = 2
        self.assertEqual(probe.sample(), (None, None))
        library.count = 1
        library.memory_status = 1
        self.assertEqual(probe.sample(), (None, 650))
        library.utilization_status = 1
        self.assertEqual(probe.sample(), (None, None))
        self.assertEqual(library.shutdowns, 4)
        library.init_status = 1
        self.assertEqual(probe.sample(), (None, None))
        self.assertEqual(library.shutdowns, 4)
