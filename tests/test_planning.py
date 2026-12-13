"""Stage 09 proposal contracts: no simulated GoalState or dispatch authority."""

import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from jarvis.capability import (
    ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind,
)
from jarvis.decision import ActionProposal, Argument, TaskShape
from jarvis.planning import (
    PlanProposal, PlanStep, StepInput, describe_plan, reusable_step_candidates,
    validate_catalog,
)
from jarvis.runtime import GoalIdentity, GoalLifecycle
from jarvis.wire import encode_message, decode_plan_proposal
from jarvis.request import ContextReference, Request, RequestSource


def make_step(capability="read", *, dependencies=(), arguments=(), inputs=()):
    return PlanStep(uuid4().hex, ActionProposal(capability, arguments),
                    capability, "observed output", dependencies, inputs)


def catalog():
    def cap(name, args, result):
        return Capability(name, "test", "test", name, Support.SUPPORTED,
                          args, result, EffectKind.READ_ONLY)
    return CapabilityHub((
        cap("read", (), ValueKind.INTEGER),
        cap("read_text", (), ValueKind.TEXT),
        cap("calculate", (ArgumentSpec("value", ValueKind.NUMBER),), ValueKind.NUMBER),
        cap("output", (ArgumentSpec("value", ValueKind.NUMBER),), ValueKind.TEXT),
    ))


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.goal = GoalIdentity(uuid4().hex, "owner", "profile")
        self.request = Request(uuid4().hex, uuid4().hex, "owner", "profile",
                               RequestSource.TEXT, datetime.now(timezone.utc), text="Plan hazırla")
        self.read = make_step()
        self.other = make_step("read_text")
        self.calculate = make_step("calculate", dependencies=(self.read.step_id,),
                                   inputs=(StepInput("value", self.read.step_id),))
        self.output = make_step("output", dependencies=(self.calculate.step_id,),
                                inputs=(StepInput("value", self.calculate.step_id),))

    def plan(self, *steps, version=1):
        return PlanProposal(self.goal, version, TaskShape.LONG, self.request.request_id, steps=steps)

    def test_direct_uses_no_plan_and_batch_is_flat(self):
        direct = ActionProposal("read")
        with self.assertRaises(ValueError):
            PlanProposal(self.goal, 1, TaskShape.DIRECT, self.request.request_id, steps=(self.read,))
        with self.assertRaises(ValueError):
            PlanProposal(self.goal, 1, TaskShape.SCHEDULED, self.request.request_id, steps=(self.read,))
        batch = PlanProposal(self.goal, 1, TaskShape.BATCH, self.request.request_id,
                             steps=(self.read, self.other))
        self.assertEqual(batch.steps[0].action, direct)
        validate_catalog(batch, catalog())
        with self.assertRaises(ValueError):
            batch.dependency_layers()
        with self.assertRaises(ValueError):
            PlanProposal(self.goal, 1, TaskShape.BATCH, self.request.request_id, steps=(self.read, self.calculate))

    def test_dependency_layers_and_typed_output_chain(self):
        plan = self.plan(self.output, self.calculate, self.other, self.read)
        self.assertEqual(plan.dependency_layers(), (
            (self.other.step_id, self.read.step_id),
            (self.calculate.step_id,), (self.output.step_id,),
        ))
        hub = catalog()
        validate_catalog(plan, hub)
        bound = self.calculate.bind_action({self.read.step_id: 7})
        self.assertEqual(bound, ActionProposal("calculate", (Argument("value", 7),)))
        hub.validate(bound)
        hub.validate(self.output.bind_action({self.calculate.step_id: 14.0}))
        with self.assertRaises(ValueError):
            self.calculate.bind_action({})
        with self.assertRaises(ValueError):
            hub.validate(self.calculate.bind_action({self.read.step_id: True}))

    def test_duplicate_unknown_self_and_cycle_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate step"):
            self.plan(self.read, self.read)
        with self.assertRaisesRegex(ValueError, "unknown dependency"):
            self.plan(self.calculate)
        with self.assertRaisesRegex(ValueError, "self dependency"):
            replace(self.read, dependencies=(self.read.step_id,))
        cycle = replace(self.read, dependencies=(self.output.step_id,))
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.plan(cycle, self.calculate, self.output)
        with self.assertRaises(ValueError):
            replace(self.read, dependencies=(self.other.step_id, self.other.step_id))

    def test_invalid_bindings_arguments_and_limits_rejected(self):
        with self.assertRaises(ValueError):
            replace(self.calculate, dependencies=())
        with self.assertRaises(ValueError):
            replace(self.calculate, action=ActionProposal("calculate", (Argument("value", 1),)))
        with self.assertRaises(ValueError):
            replace(self.read, retry_limit=True)
        with self.assertRaises(ValueError):
            replace(self.read, wait_limit_s=0)
        with self.assertRaises(ValueError):
            replace(self.read, resources=("desktop", "desktop"))
        with self.assertRaises(ValueError):
            replace(self.read, acceptance=" ")

    def test_catalog_rejects_wrong_or_unknown_capability_and_argument(self):
        wrong_type = replace(self.calculate, dependencies=(self.other.step_id,),
                             inputs=(StepInput("value", self.other.step_id),))
        with self.assertRaisesRegex(ValueError, "output type"):
            validate_catalog(self.plan(self.other, wrong_type), catalog())
        with self.assertRaisesRegex(ValueError, "unknown capability"):
            validate_catalog(self.plan(make_step("invented")), catalog())
        missing = make_step("calculate")
        with self.assertRaisesRegex(ValueError, "missing required"):
            validate_catalog(self.plan(missing), catalog())
        with self.assertRaisesRegex(ValueError, "unknown argument"):
            validate_catalog(self.plan(make_step("read", arguments=(Argument("x", 1),))), catalog())
        unsupported = CapabilityHub(tuple(
            replace(cap, support=Support.UNAVAILABLE) for cap in catalog().capabilities
        ))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            validate_catalog(self.plan(self.read), unsupported)

    def test_revision_fence_compares_owner_profile_goal_and_version(self):
        proposal = replace(self.plan(self.read, version=3), base_plan_version=2)
        running = GoalLifecycle.RUNNING
        self.assertTrue(proposal.matches_snapshot(self.goal, 3, 2, running, self.request))
        self.assertFalse(proposal.matches_snapshot(self.goal, 4, 2, running, self.request))
        self.assertFalse(proposal.matches_snapshot(self.goal, 3, 1, running, self.request))
        self.assertFalse(proposal.matches_snapshot(self.goal, 3, 2, running,
                         replace(self.request, request_id=uuid4().hex)))
        self.assertFalse(proposal.matches_snapshot(self.goal, True, 2, running, self.request))
        self.assertFalse(proposal.matches_snapshot(self.goal, 3, True, running, self.request))
        for status in (GoalLifecycle.PAUSED, GoalLifecycle.CANCELLED, GoalLifecycle.SUCCEEDED):
            self.assertFalse(proposal.matches_snapshot(self.goal, 3, 2, status, self.request))
        self.assertFalse(proposal.matches_snapshot(replace(self.goal, owner_id="other"), 3, 2, running, self.request))
        self.assertFalse(proposal.matches_snapshot(replace(self.goal, profile_id="other"), 3, 2, running, self.request))
        self.assertFalse(proposal.matches_snapshot(replace(self.goal, goal_id=uuid4().hex), 3, 2, running, self.request))

    def test_revision_reuses_only_unchanged_accepted_dependency_closure(self):
        previous = self.plan(self.read, self.other, self.calculate, self.output)
        accepted = (self.read.step_id, self.other.step_id, self.calculate.step_id,
                    self.output.step_id)
        updated = self.plan(self.read, self.other, self.calculate,
                            replace(self.output, acceptance="new check"), version=2)
        self.assertEqual(reusable_step_candidates(previous, updated, accepted),
                         (self.read.step_id, self.other.step_id, self.calculate.step_id))
        changed_root = replace(self.read, action=ActionProposal("read_text"))
        updated = self.plan(changed_root, self.other, self.calculate, self.output, version=2)
        self.assertEqual(reusable_step_candidates(previous, updated, accepted),
                         (self.other.step_id,))
        unchanged = self.plan(self.read, self.other, self.calculate, self.output, version=2)
        self.assertEqual(reusable_step_candidates(previous, unchanged, (self.calculate.step_id,)), ())
        with self.assertRaises(ValueError):
            reusable_step_candidates(previous, unchanged, (uuid4().hex,))
        with self.assertRaises(ValueError):
            reusable_step_candidates(previous, previous, accepted)

    def test_equal_python_values_do_not_reuse_different_typed_inputs(self):
        first = make_step("calculate", arguments=(Argument("value", 1),))
        changed = replace(first, action=ActionProposal("calculate", (Argument("value", True),)))
        self.assertEqual(reusable_step_candidates(self.plan(first),
                         self.plan(changed, version=2), (first.step_id,)), ())

    def test_preview_is_proposal_not_completion_or_secret_arguments(self):
        step = replace(self.read, description="Saati oku")
        plan = self.plan(step, self.calculate, self.output)
        self.assertEqual(describe_plan(plan), "Önerilen plan: Saati oku → calculate → output")
        action = ActionProposal("read", (Argument("secret", "private"),))
        batch = PlanProposal(self.goal, 1, TaskShape.BATCH, self.request.request_id,
                             steps=(replace(self.read, action=action),))
        self.assertNotIn("private", describe_plan(batch))
        self.assertNotIn("tamamlandı", describe_plan(plan))

    def test_batch_revision_preserves_only_unchanged_prefix(self):
        previous = PlanProposal(self.goal, 1, TaskShape.BATCH, self.request.request_id,
                                steps=(self.read, self.other))
        accepted = (self.read.step_id, self.other.step_id)
        reordered = PlanProposal(self.goal, 2, TaskShape.BATCH, self.request.request_id,
                                 steps=(self.other, self.read))
        self.assertEqual(reusable_step_candidates(previous, reordered, accepted), ())
        changed = replace(self.other, acceptance="new criterion")
        revised = PlanProposal(self.goal, 2, TaskShape.BATCH, self.request.request_id,
                               steps=(self.read, changed))
        self.assertEqual(reusable_step_candidates(previous, revised, accepted),
                         (self.read.step_id,))

    def test_plan_literal_references_must_be_observed(self):
        ref = ContextReference("file", "actual")
        hub = CapabilityHub((Capability("read_file", "files", "files", "read",
                            Support.SUPPORTED,
                            (ArgumentSpec("file", ValueKind.REFERENCE, reference_kind="file"),),
                            ValueKind.TEXT, EffectKind.READ_ONLY),))
        step = make_step("read_file", arguments=(Argument("file", ref),))
        proposal = self.plan(step)
        with self.assertRaises(ValueError):
            validate_catalog(proposal, hub)
        validate_catalog(proposal, hub, available_references=(ref,), expected_expert_id="files")
        with self.assertRaisesRegex(ValueError, "owner mismatch"):
            validate_catalog(proposal, hub, available_references=(ref,), expected_expert_id="other")
        with self.assertRaises(ValueError):
            validate_catalog(proposal, hub,
                             available_references=(ContextReference("file", "other"),))

    def test_plan_wire_binds_trusted_request_and_snapshot(self):
        plan = replace(self.plan(self.read, self.calculate, version=3), base_plan_version=2)
        raw = encode_message(plan)
        def decode(value, **changes):
            kwargs = dict(request=self.request, goal=self.goal, version=3,
                          plan_version=2, lifecycle=GoalLifecycle.RUNNING,
                          shape=TaskShape.LONG, hub=catalog(), expected_expert_id="test")
            kwargs.update(changes)
            return decode_plan_proposal(value, **kwargs)
        self.assertEqual(decode(raw), plan)
        envelope = json.loads(raw)
        minimal = {**envelope, "payload": {"steps": envelope["payload"]["steps"]}}
        self.assertEqual(decode(json.dumps(minimal)), plan)
        for key, value in (("request_id", uuid4().hex), ("base_version", 2),
                           ("base_plan_version", True), ("shape", "batch"),
                           ("goal", {"goal_id": self.goal.goal_id, "owner_id": "other",
                                     "profile_id": "profile"}),
                           ("permission", True)):
            invalid = {**envelope, "payload": {**envelope["payload"], key: value}}
            with self.subTest(key=key), self.assertRaises(ValueError):
                decode(json.dumps(invalid))
        with self.assertRaises(ValueError):
            decode(raw, lifecycle=GoalLifecycle.CANCELLED)
        with self.assertRaises(ValueError):
            decode(raw, version=4)
        with self.assertRaises(ValueError):
            decode(raw, expected_expert_id="other")
        with self.assertRaises(ValueError):
            decode(raw.replace('"schema_version":1', '"schema_version":1,"schema_version":1'))
