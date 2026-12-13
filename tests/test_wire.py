"""Strict wire messages bound to trusted ingress and execution identities."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import unittest
from uuid import uuid4

from jarvis.capability import (
    ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind,
)
from jarvis.decision import (
    ActionProposal, Argument, BrainDecision, DecisionKind, ExpertProposal, GoalRelation, TaskShape,
)
from jarvis.request import ContextReference, RequestOrigin, RequestSource, UIInput
from jarvis.runtime import (
    Correlation, EffectState, EventStatus, GoalIdentity, Progress, ResultStatus,
    ModelDiagnostic, ModelUsage, RuntimeEvent, RuntimeProblem, WorkerResult,
)
from jarvis.wire import (
    decode_brain_decision, decode_expert_proposal, decode_request, decode_runtime_event,
    decode_worker_result, encode_message,
)


def change(message, **fields):
    data = json.loads(encode_message(message))
    data["payload"].update(fields)
    return json.dumps(data)


class WireTests(unittest.TestCase):
    def setUp(self):
        self.ref = ContextReference("file", "selected")
        self.account = ContextReference("account", "known-account")
        self.origin = RequestOrigin(uuid4().hex, "local", "default", RequestSource.TEXT,
                                    (self.ref, self.account))
        self.request = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                          text="Seçilen kaynağı oku", context=(self.ref,))
        self.entry = Capability(
            "test.read", "files", "files", "Read source", Support.SUPPORTED,
            (ArgumentSpec("target", ValueKind.REFERENCE, reference_kind="file"),
             ArgumentSpec("account", ValueKind.REFERENCE, required=False,
                          reference_kind="account")),
            ValueKind.TEXT, EffectKind.READ_ONLY,
        )
        self.hub = CapabilityHub((self.entry,))
        self.action = ActionProposal(self.entry.capability_id, (Argument("target", self.ref),))
        self.decision = BrainDecision(
            self.request, DecisionKind.TASK, "read", GoalRelation.NEW,
            domain_id="files", expert_id="files", task_shape=TaskShape.DIRECT,
            references=(self.ref,), action=self.action,
        )

    def test_request_roundtrip_and_trusted_origin(self):
        raw = encode_message(self.request)
        self.assertEqual(decode_request(raw, origin=self.origin), self.request)
        ui_origin = replace(self.origin, source=RequestSource.UI)
        ui = ui_origin.create(uuid4().hex, self.request.created_at, ui=UIInput("read"))
        self.assertEqual(decode_request(encode_message(ui), origin=ui_origin), ui)
        for edits in ({"owner_id": "invented"}, {"profile_id": "another"},
                      {"session_id": uuid4().hex}, {"source": "phone"},
                      {"context": [{"kind": "account", "reference_id": "invented"}]},
                      {"created_at": "2026-12-10T15:00:00"}, {"text": True}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                decode_request(change(self.request, **edits), origin=self.origin)
        with self.assertRaises(ValueError):
            self.origin.create(uuid4().hex, self.request.created_at, text="read",
                               context=(ContextReference("file", "invented"),))

    def test_strict_version_fields_duplicate_keys_and_nonfinite_values(self):
        raw = encode_message(self.request)
        data = json.loads(raw)
        for version in (0, 2, True, "1"):
            malformed = dict(data, schema_version=version)
            with self.assertRaises(ValueError):
                decode_request(json.dumps(malformed), origin=self.origin)
        for malformed in (raw.replace('"schema_version":1', '"schema_version":1,"schema_version":1'),
                          raw.replace('"owner_id":"local"', '"owner_id":"local","owner_id":"local"'),
                          raw.replace('"owner_id":"local"', '"owner_id":NaN'),
                          raw.replace('"kind":"request"', '"kind":"other"'),
                          change(self.request, extra=True), "{}"):
            with self.assertRaises(ValueError):
                decode_request(malformed, origin=self.origin)
        del data["payload"]["text"]
        with self.assertRaises(ValueError):
            decode_request(json.dumps(data), origin=self.origin)

    def test_brain_expert_bind_original_request_and_validate_known_capability(self):
        raw = encode_message(self.decision)
        self.assertNotIn(self.request.text, raw)
        self.assertNotIn("owner_id", raw)
        restored = decode_brain_decision(raw, request=self.request, hub=self.hub)
        self.assertEqual(restored, self.decision)
        self.assertIs(restored.request, self.request)
        proposal = ExpertProposal(self.request, "files", self.action, evidence=(self.ref,))
        self.assertEqual(decode_expert_proposal(encode_message(proposal), request=self.request,
                         hub=self.hub, expected_expert_id="files"), proposal)
        card, = self.hub.cards()
        self.assertEqual(json.loads(encode_message(card))["kind"], "capability_card")
        self.assertEqual(json.loads(encode_message(self.entry))["kind"], "capability_schema")
        for edits in (
                {"request_id": uuid4().hex}, {"owner_id": "invented"}, {"kind": "invented"},
                {"domain_id": "invented"}, {"expert_id": "invented"},
                {"references": [{"kind": "file", "reference_id": "invented"}]},
                {"action": {"capability_id": "invented", "arguments": []}},
                {"action": {"capability_id": "test.read", "arguments": []}},
                {"action": {"capability_id": "test.read", "arguments": [
                    {"name": "target", "value": {"kind": "file", "reference_id": "selected"}},
                    {"name": "account", "value": {"kind": "account", "reference_id": "invented"}}]}}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                decode_brain_decision(change(self.decision, **edits), request=self.request, hub=self.hub)
        for invalid in (None, 1, True, "invalid", [], ["request_id"], [{}], [["x"]]):
            for message, decoder, kwargs in (
                (self.decision, decode_brain_decision, {}),
                (proposal, decode_expert_proposal, {"expected_expert_id": "files"}),
            ):
                with self.subTest(payload=invalid, decoder=decoder.__name__):
                    envelope = json.loads(encode_message(message))
                    envelope["payload"] = invalid
                    with self.assertRaises(ValueError):
                        decoder(json.dumps(envelope), request=self.request,
                                hub=self.hub, **kwargs)
        with self.assertRaises(ValueError):
            decode_brain_decision(raw, request=self.request, hub=CapabilityHub())
        with self.assertRaises(ValueError):
            decode_expert_proposal(encode_message(proposal), request=self.request,
                                   hub=self.hub, expected_expert_id="different")
        action = replace(self.action, arguments=self.action.arguments + (Argument("account", self.account),))
        raw_account = encode_message(replace(self.decision, action=action))
        self.assertEqual(decode_brain_decision(raw_account, request=self.request, hub=self.hub,
                         available_references=(self.account,)).action, action)

    def test_worker_result_and_event_reject_stale_or_wrong_scope(self):
        goal = GoalIdentity(uuid4().hex, self.request.owner_id, self.request.profile_id)
        trace = Correlation.from_request(self.request, goal=goal, plan_version=2,
                                         step_id=uuid4().hex, attempt_id=uuid4().hex)
        evidence = ContextReference("observation", "observed")
        result = WorkerResult(trace, self.entry.capability_id, ResultStatus.SUCCEEDED,
                              EffectState.NONE, "result", (evidence,), arguments=self.action.arguments)
        raw = encode_message(result)
        self.assertEqual(decode_worker_result(raw, expected=trace, capability=self.entry, proposal=self.action,
                         available_references=(evidence,)), result)
        for edits in ({"capability_id": "invented"}, {"value": True},
                      {"evidence": []}, {"effect": "confirmed"}, {"arguments": []},
                      {"evidence": [{"kind": "observation", "reference_id": "invented"}]}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                decode_worker_result(change(result, **edits), expected=trace, capability=self.entry, proposal=self.action,
                                     available_references=(evidence,))
        for expected in (replace(trace, plan_version=3), replace(trace, attempt_id=uuid4().hex)):
            with self.assertRaises(ValueError):
                decode_worker_result(raw, expected=expected, capability=self.entry, proposal=self.action,
                                     available_references=(evidence,))
        unknown = WorkerResult(trace, "test.read", ResultStatus.UNKNOWN,
                               EffectState.UNKNOWN, problem=RuntimeProblem("effect_unknown"),
                               arguments=self.action.arguments)
        changed = replace(self.entry, effect_kind=EffectKind.LOCAL_CHANGE)
        self.assertEqual(decode_worker_result(encode_message(unknown), expected=trace,
                                             capability=changed, proposal=self.action), unknown)
        event = RuntimeEvent(trace, "worker", "work.progress", self.request.created_at, 2.5,
                             EventStatus.PROGRESS, source=RequestSource.TEXT, progress=Progress(1, 2))
        restored = decode_runtime_event(encode_message(event), expected=trace,
                                        expected_source=RequestSource.TEXT)
        self.assertEqual(restored, event)
        self.assertNotIn("owner_id", restored.log_fields())
        with self.assertRaises(ValueError):
            decode_runtime_event(encode_message(event), expected=replace(trace, plan_version=3),
                                 expected_source=RequestSource.TEXT)
        with self.assertRaises(ValueError):
            decode_runtime_event(encode_message(event), expected=trace,
                                 expected_source=RequestSource.PHONE)
        with self.assertRaises(ValueError):
            decode_runtime_event(change(event, duration_ms=float("inf")), expected=trace,
                                 expected_source=RequestSource.TEXT)

    def test_model_diagnostic_wire_roundtrip_and_validation(self):
        trace = Correlation.from_request(self.request, attempt_id=uuid4().hex)
        event = RuntimeEvent(trace, "provider", "model.attempt", self.request.created_at,
                             3.5, EventStatus.OK, source=RequestSource.TEXT,
                             model=ModelDiagnostic("cloudflare", "@cf/openai/gpt-oss-20b",
                                                   ModelUsage(10, 5, 15)))
        self.assertEqual(decode_runtime_event(encode_message(event), expected=trace,
                         expected_source=RequestSource.TEXT), event)
        for model in ({"provider_id": "raw private text", "model_id": "m", "usage": None, "retry_after_s": None},
                      {"provider_id": "p", "model_id": "m", "usage": {"input_tokens": True,
                       "output_tokens": None, "total_tokens": None, "reasoning_tokens": None},
                       "retry_after_s": None}):
            with self.assertRaises(ValueError):
                decode_runtime_event(change(event, model=model), expected=trace,
                                     expected_source=RequestSource.TEXT)
