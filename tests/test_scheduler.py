"""Stage 10 preparation; no claims of live Worker or device acceptance."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import unittest
from uuid import uuid4

from jarvis.core_goals import GoalState, GoalStep
from jarvis.decision import ActionProposal, TaskShape
from jarvis.planning import PlanProposal, PlanStep
from jarvis.request import ContextReference
from jarvis.runtime import Correlation, GoalIdentity, GoalLifecycle
from jarvis.scheduler import (
    CapacityDemand, ReservationBook, candidate_current, ready_candidates,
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
        running = replace(state, steps=(replace(state.steps[0], lifecycle=GoalLifecycle.RUNNING),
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
