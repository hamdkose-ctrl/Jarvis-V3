"""Stage 10 preparation; no claims of live Worker or device acceptance."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import subprocess
import sys
from threading import Barrier
import unittest
from uuid import uuid4

from jarvis.core_goals import EffectStatus, AttemptStatus, GoalCore, GoalConflict, GoalResolution, GoalState, GoalStep, describe_resolution
from jarvis.capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import TrustedScope
from jarvis.paths import ProfilePaths
from jarvis.permission import apply
from jarvis.worker import ArtifactEvidence, WorkerResult
from jarvis.decision import ActionProposal, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.planning import PlanProposal, PlanStep
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.runtime import Correlation, GoalIdentity, GoalLifecycle
from jarvis.scheduler import (
    CanonicalScheduler, CapacityDemand, ReservationBook, candidate_current, ready_candidates,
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
                            evidence=(ContextReference("receipt", uuid4().hex),))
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
        )), tuple(CatalogEntry(key, key, "Read a fixture") for key in ("read_a", "read_b")))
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
            async def run(self, auth):
                key = auth.capability.capability_id
                test.count[key] += 1
                test.started[key].set()
                await test.gate.wait()
                value = await asyncio.to_thread((test.root / key).read_text, encoding="utf-8")
                return WorkerResult(key, auth.request.request_id, auth.proposal.arguments, value)

        for key in self.started:
            (self.root / key).write_text(key, encoding="utf-8")
        self.workers = {key: Reader() for key in self.started}

    def plan(self, *keys):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="Dosyaları oku")
        decision = BrainDecision(request, DecisionKind.TASK, "Oku", GoalRelation.NEW,
                                 task_shape=TaskShape.LONG)
        state = self.core.resolve(decision, self.conv, origin=self.origin, cards=()).state
        plan = PlanProposal(state.identity, state.version, TaskShape.LONG, request.request_id,
                            steps=tuple(PlanStep(uuid4().hex, ActionProposal(key), key, "observed")
                                        for key in keys))
        state = self.core.install_plan(plan, request, self.conv, origin=self.origin,
                                       hub=self.catalog.hub)
        return request, state

    def current(self, request, state):
        return self.core.read(state.identity.goal_id, self.conv, request, origin=self.origin)

    def auth(self, request, key):
        return apply(BrainDecision(request, DecisionKind.TASK, key, GoalRelation.NEW,
                                   task_shape=TaskShape.DIRECT, action=ActionProposal(key)),
                     self.catalog, TrustedScope("p", request.session_id))

    def run_step(self, request, candidate, key, **kw):
        return self.scheduler.run_read_step(candidate, self.auth(request, key), self.conv,
                   origin=self.origin, catalog=self.catalog, workers=self.workers, **kw)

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
        self.assertEqual([s.value for s in current.steps], ["read_a", "read_b"])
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

    def cancel(self, state):
        origin = replace(self.origin, available_references=(state.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Bu hedefi iptal et")
        decision = BrainDecision(request, DecisionKind.TASK, "İptal", GoalRelation.CANCEL,
                                 task_shape=TaskShape.DIRECT, references=(state.card.reference,))
        result = self.core.resolve(decision, self.conv, origin=origin, cards=(state.card,))
        self.assertIsNotNone(result.state)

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
            await asyncio.sleep(1.1)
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
from jarvis.request import RequestOrigin, RequestSource
from jarvis.scheduler import CanonicalScheduler, ready_candidates
from jarvis.capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import TrustedScope
from jarvis.permission import apply
from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape, ActionProposal
from jarvis.worker import WorkerResult

root, conv, session, req, goal, phase = sys.argv[1:]
core = GoalCore(ProfilePaths(Path(root) / "p"))
origin = RequestOrigin(session, "local", "p", RequestSource.TEXT)
request = origin.create(req, datetime.now(timezone.utc), text="Dosyalari oku")
catalog = Catalog(CapabilityHub(tuple(
    Capability(key, "files", "files", key, Support.SUPPORTED, (),
               ValueKind.TEXT, EffectKind.READ_ONLY) for key in ("read_a", "read_b")
)), tuple(CatalogEntry(key, key, "Read a fixture") for key in ("read_a", "read_b")))
state = core.read(goal, conv, request, origin=origin)
auth = apply(BrainDecision(request, DecisionKind.TASK, "read_a", GoalRelation.NEW,
                           task_shape=TaskShape.DIRECT, action=ActionProposal("read_a")),
             catalog, TrustedScope("p", session))
class Reader:
    async def run(self, auth):
        value = (Path(root) / "read_a").read_text(encoding="utf-8")
        if phase == "before_receipt":
            os._exit(42)
        return WorkerResult("read_a", req, auth.proposal.arguments, value)
async def work():
    result = await CanonicalScheduler(core).run_read_step(
        ready_candidates(state)[0], auth, conv, origin=origin, catalog=catalog,
        workers={"read_a": Reader()})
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

    async def test_verified_artifact_is_persisted_with_goal_and_provenance(self):
        from hashlib import sha256
        ref = ContextReference("artifact", uuid4().hex)
        path = self.root / "read_a"
        old = self.catalog.hub.get("read_a")
        capability = replace(old, result_kind=ValueKind.REFERENCE)
        self.catalog = Catalog(CapabilityHub((capability,)), (self.catalog.entries[0],))

        class Reader:
            async def run(self, auth):
                return WorkerResult("read_a", auth.request.request_id, auth.proposal.arguments, ref)

            async def verify_artifact(self, auth, observed):
                return ArtifactEvidence(observed, auth.request.owner_id, auth.request.profile_id,
                                        auth.request.request_id, str(path),
                                        sha256(path.read_bytes()).hexdigest())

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
                                       origin=self.origin).steps[0].value, ref)
        path.unlink()
        request, state = self.plan("read_a")
        failed = await self.run_step(request, ready_candidates(state)[0], "read_a")
        self.assertEqual(failed.lifecycle, GoalLifecycle.FAILED)
        records = reopened.execution_records(state.identity.goal_id, self.conv,
                                             request, origin=self.origin)
        self.assertEqual(records[0].status, AttemptStatus.REJECTED)
        self.assertIsNone(records[0].artifact)

    async def test_effect_journal_storage_never_retries_uncertain_operation(self):
        # Real process exits and real file append. This fixture exercises the
        # transactional storage hooks, NOT an authorized production dispatcher.
        from hashlib import sha256
        capability = replace(self.catalog.hub.get("read_a"), effect_kind=EffectKind.LOCAL_CHANGE)
        self.catalog = Catalog(CapabilityHub((capability,)), (self.catalog.entries[0],))
        child = """
import os, sys
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from jarvis.capability import Capability, EffectKind, Support, ValueKind
from jarvis.core_goals import AttemptStatus, EffectProof, GoalConflict, GoalCore
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.runtime import Correlation, GoalLifecycle

root, conv, session, req, goal, phase = sys.argv[1:]
core = GoalCore(ProfilePaths(Path(root) / "p"))
origin = RequestOrigin(session, "local", "p", RequestSource.TEXT)
request = origin.create(req, datetime.now(timezone.utc), text="Dosyalari oku")
state = core.read(goal, conv, request, origin=origin)
step = state.steps[0]
capability = Capability("read_a", "files", "files", "read_a", Support.SUPPORTED,
                        (), ValueKind.TEXT, EffectKind.LOCAL_CHANGE)
trace = Correlation.from_request(request, goal=state.identity,
            plan_version=state.plan_version, step_id=step.step_id,
            attempt_id=uuid4().hex)
path = Path(root) / phase
digest = sha256(str(path).encode()).hexdigest()
with core._transaction(write=True) as db:
    core._start_record(db, trace, capability.capability_id)
    running = replace(state, lifecycle=GoalLifecycle.RUNNING, version=state.version+1,
                      steps=(replace(step, lifecycle=GoalLifecycle.RUNNING,
                                     attempt_id=trace.attempt_id),))
    core._write_state(db, state, running)
    operation = core._record_effect_intent(db, trace, capability, digest)
with core._transaction(write=True) as db:
    try:
        core._record_effect_intent(db, trace, capability, digest)
    except GoalConflict:
        pass
    else:
        raise AssertionError("duplicate operation accepted")
if phase == "before_effect":
    os._exit(42)
with path.open("a", encoding="utf-8") as output:
    output.write(operation + "\\n")
    output.flush()
    os.fsync(output.fileno())
if phase == "after_effect":
    os._exit(42)
assert path.read_text(encoding="utf-8").splitlines() == [operation]
receipt = EffectProof(operation, digest, ContextReference("fixture_receipt", operation))
# Reject mismatched proof and incomplete observation, even if the caller
# catches the exception inside the transaction. Neither changes the journal.
with core._transaction(write=True) as db:
    for bad, value in ((replace(receipt, operation_id=uuid4().hex), operation),
                       (replace(receipt, target_digest="0" * 64), operation),
                       (receipt, None)):
        try:
            core._finish_record(db, trace, capability.capability_id,
                AttemptStatus.ACCEPTED, observed=value, effect_receipt=bad)
        except GoalConflict:
            pass
        else:
            raise AssertionError("invalid proof accepted")
    assert db.execute("SELECT status FROM effect_journal WHERE operation=?",
                      (operation,)).fetchone() == ("intent",)
    assert db.execute("SELECT status FROM executions WHERE attempt=?",
                      (trace.attempt_id,)).fetchone() == ("started",)
with core._transaction(write=True) as db:
    core._finish_record(db, trace, capability.capability_id,
        AttemptStatus.ACCEPTED, observed=operation, effect_receipt=receipt)
    core._commit_read_steps(db, running, (replace(running.steps[0],
        lifecycle=GoalLifecycle.SUCCEEDED, attempt_id=None, value=operation,
        evidence=(ContextReference("core_receipt", trace.attempt_id),)),))
    if phase == "before_commit":
        os._exit(42)
os._exit(42)
"""
        for phase in ("before_effect", "after_effect", "before_commit", "after_receipt"):
            request, state = self.plan("read_a")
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
            self.assertEqual(row.target_digest, sha256(str(path).encode()).hexdigest())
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
            if phase == "before_effect":
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_text(encoding="utf-8").splitlines(), [row.operation_id])
