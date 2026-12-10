"""Runtime contracts and diagnostics, without a pretend Worker or goal store."""

from dataclasses import replace
from datetime import datetime, timezone
import unittest
from uuid import uuid4

from jarvis.capability import ValueKind
from jarvis.request import ContextReference, Request, RequestSource
from jarvis.runtime import (
    Correlation, EffectState, EventStatus, GoalIdentity, Progress,
    ResultStatus, RuntimeEvent, RuntimeProblem, WorkerResult,
)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.request = Request(
            uuid4().hex, uuid4().hex, "private-owner", "private-profile",
            RequestSource.TEXT, datetime.now(timezone.utc), text="private request",
        )
        self.trace = Correlation.from_request(self.request, attempt_id=uuid4().hex)
        self.ref = ContextReference("observation", "private-evidence")
        self.problem = RuntimeProblem("operation_failed")

    def test_correlation_preserves_request_and_goal_scope(self):
        self.assertEqual(self.trace.request_id, self.request.request_id)
        self.assertIsNone(self.trace.goal)
        goal = GoalIdentity(uuid4().hex, self.request.owner_id, self.request.profile_id)
        work = replace(self.trace, goal=goal, plan_version=1, step_id=uuid4().hex)
        self.assertEqual(work.goal, goal)
        for changes in ({"goal": goal}, {"plan_version": 1},
                        {"step_id": uuid4().hex}, {"goal": goal, "plan_version": True},
                        {"goal": replace(goal, owner_id="different"), "plan_version": 1},
                        {"attempt_id": "invalid"}, {"request_id": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.trace, **changes)
        with self.assertRaises(ValueError):
            WorkerResult(Correlation.from_request(self.request), "test.read",
                         ResultStatus.SUCCEEDED, EffectState.NONE, evidence=(self.ref,))
        with self.assertRaises(ValueError):
            WorkerResult(replace(work, step_id=None), "test.read",
                         ResultStatus.SUCCEEDED, EffectState.NONE, evidence=(self.ref,))

    def test_result_requires_evidence_and_preserves_uncertain_effect(self):
        result = WorkerResult(self.trace, "test.read", ResultStatus.SUCCEEDED,
                              EffectState.NONE, "answer", (self.ref,))
        self.assertTrue(result.matches_value_kind(ValueKind.TEXT))
        self.assertFalse(result.matches_value_kind(ValueKind.INTEGER))
        self.assertNotIn("private-evidence", repr(result))
        self.assertFalse(hasattr(result, "goal_completed"))
        unknown = WorkerResult(self.trace, "test.change", ResultStatus.UNKNOWN,
                               EffectState.UNKNOWN, problem=self.problem)
        self.assertFalse(unknown.matches_value_kind(ValueKind.NULL))
        partial = replace(result, status=ResultStatus.PARTIAL,
                          effect=EffectState.CONFIRMED, problem=self.problem)
        self.assertEqual(partial.status, ResultStatus.PARTIAL)
        for changes in ({"evidence": ()}, {"problem": self.problem},
                        {"status": ResultStatus.FAILED},
                        {"status": ResultStatus.UNKNOWN, "problem": self.problem},
                        {"effect": EffectState.UNKNOWN},
                        {"value": float("nan")}, {"value": []},
                        {"status": ResultStatus.PARTIAL, "problem": self.problem,
                         "evidence": ()}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(result, **changes)
        with self.assertRaises(ValueError):
            replace(unknown, effect=EffectState.CONFIRMED)
        for status in (ResultStatus.WAITING, ResultStatus.FAILED, ResultStatus.CANCELLED):
            candidate = WorkerResult(self.trace, "test.change", status,
                                     EffectState.NONE, problem=self.problem)
            self.assertFalse(candidate.matches_value_kind(ValueKind.NULL))

    def test_runtime_event_exposes_only_safe_correlated_diagnostics(self):
        event = RuntimeEvent(self.trace, "worker", "work.progress",
                             datetime.now(timezone.utc), 1.25, EventStatus.PROGRESS,
                             source=RequestSource.TEXT, progress=Progress(2, 5))
        item = event.log_fields()
        self.assertEqual(item["request_id"], self.request.request_id)
        self.assertEqual(item["attempt_id"], self.trace.attempt_id)
        self.assertEqual(item["progress"], {"completed": 2, "total": 5})
        self.assertNotIn("private", repr(item))
        self.assertNotIn("owner_id", item)
        self.assertNotIn("goal_id", item)
        self.assertEqual(Progress(2).total, None)
        failure = replace(event, event="work.failed", status=EventStatus.ERROR,
                          progress=None, problem=self.problem)
        self.assertEqual(failure.log_fields()["error_code"], "operation_failed")
        for changes in ({"progress": None}, {"duration_ms": -1},
                        {"duration_ms": float("inf")}, {"duration_ms": True},
                        {"timestamp": datetime.now()}, {"event": "raw exception text"},
                        {"status": EventStatus.ERROR, "progress": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(event, **changes)
        for args in ((-1,), (True,), (3, 2), (1, True)):
            with self.assertRaises(ValueError):
                Progress(*args)
        with self.assertRaises(ValueError):
            RuntimeProblem("raw exception text")
