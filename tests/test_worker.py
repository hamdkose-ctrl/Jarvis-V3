"""05.4 - typed Worker call; only an observed result counts as done."""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import (Authorization, Instruction, Mismatch, PendingConfirmation, Receipt,
                         Refusal, Refused, Risk, TrustedScope, authorize)
from jarvis.datapolicy import DataSource, Payload
from jarvis.decision import (ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation,
                             TaskShape)
from jarvis.paths import ProfilePaths
from jarvis.permission import apply
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult
from jarvis.worker import NotAuthorized, describe, execute


class ClockWorker:
    """Read-only test Worker: reports what it observed, never invents it."""

    def __init__(self, *, override=None, observed="2026-12-11T00:00:00Z"):
        self.calls = 0
        self.override = override
        self.observed = observed

    async def run(self, authorization, *, correlation):
        self.calls += 1
        proposal = authorization.proposal
        values = dict(capability_id=proposal.capability_id, correlation=correlation,
                      arguments=proposal.arguments, value=self.observed,
                      status=ResultStatus.SUCCEEDED, effect=EffectState.NONE,
                      evidence=(ContextReference("observation", correlation.attempt_id),))
        if self.observed is None:
            values.update(status=ResultStatus.FAILED, evidence=(),
                          problem=RuntimeProblem("observation_missing"))
        if self.override:
            values.update(self.override)
        return WorkerResult(**values)


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        profile = ProfilePaths(Path(self.directory.name) / "profile-a")
        self.origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
        self.scope = TrustedScope(profile.root.name, self.origin.session_id)
        self.capability = Capability("clock.read", "system", "system", "Saati söyle",
                                     Support.SUPPORTED,
                                     (ArgumentSpec("zone", ValueKind.TEXT, required=True),),
                                     ValueKind.TEXT, EffectKind.READ_ONLY)
        self.catalog = Catalog(CapabilityHub((self.capability,)),
                               (CatalogEntry("clock.read", "Saat", "Yerel saati okur."),))

    def decision(self):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="saat kaç")
        return BrainDecision(request, DecisionKind.TASK, "saat", GoalRelation.NEW, "system",
                             "system", TaskShape.DIRECT, (),
                             (),
                             ActionProposal("clock.read", (Argument("zone", "local"),)),
                             "Bakıyorum.")

    @staticmethod
    def verify_clock(authorization, result):
        return result.evidence == (ContextReference("observation", result.correlation.attempt_id),)

    async def dispatch(self, verdict, worker):
        return await execute(verdict, {"clock.read": worker}, self.scope,
                             verifiers={"clock.read": self.verify_clock})

    def authorization(self):
        decision = self.decision()
        verdict = authorize(decision, self.catalog, self.scope,
                            instruction=Instruction(decision.request, ActionProposal("clock.read", (Argument("zone", "local"),))))
        self.assertIsInstance(verdict, Authorization)
        return verdict

    async def test_dispatch_rejects_unbound_authorization_before_worker(self):
        authorized = self.authorization()
        for alteration in (
            {"proposal": ActionProposal("pc.close_app")},
            {"request": replace(authorized.request, profile_id="another")},
            {"request": replace(authorized.request, session_id=uuid4().hex)},
            {"request": replace(authorized.request, owner_id="unknown")},
        ):
            with self.subTest(fields=tuple(alteration)):
                worker = ClockWorker()
                step = await self.dispatch(replace(authorized, **alteration), worker)
                self.assertIsInstance(step, NotAuthorized)
                self.assertEqual(worker.calls, 0)

    async def test_one_typed_call_accepts_only_observed_results(self):
        worker = ClockWorker()
        step = await self.dispatch(self.authorization(), worker)
        self.assertIsInstance(step, Receipt)
        self.assertEqual(step.observed, "2026-12-11T00:00:00Z")
        self.assertEqual(worker.calls, 1)
        self.assertTrue(describe(step).startswith("Yapıldı: clock.read"))

    async def test_missing_observation_is_a_mismatch_not_success(self):
        step = await self.dispatch(self.authorization(), ClockWorker(observed=None))
        self.assertIsInstance(step, Mismatch)
        self.assertIn("kanıtlanmadı", describe(step))

    async def test_observation_must_match_catalog_even_for_falsy_values(self):
        for kind, value, expected in ((ValueKind.TEXT, False, Mismatch),
                                      (ValueKind.INTEGER, False, Mismatch),
                                      (ValueKind.INTEGER, 0, Receipt),
                                      (ValueKind.BOOLEAN, False, Receipt)):
            capability = replace(self.capability, result_kind=kind)
            catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
            decision = self.decision()
            verdict = authorize(decision, catalog, self.scope,
                                instruction=Instruction(decision.request, ActionProposal("clock.read", (Argument("zone", "local"),))))
            step = await self.dispatch(verdict, ClockWorker(observed=value))
            self.assertIsInstance(step, expected, (kind, value))

    async def test_boolean_does_not_prove_an_integer_argument(self):
        capability = replace(self.capability, arguments=(ArgumentSpec("offset", ValueKind.INTEGER),))
        catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
        proposal = ActionProposal("clock.read", (Argument("offset", 1),))
        decision = replace(self.decision(), action=proposal)
        verdict = authorize(decision, catalog, self.scope,
                            instruction=Instruction(decision.request, ActionProposal("clock.read", (Argument("offset", 1),))))
        worker = ClockWorker(override={"arguments": (Argument("offset", True),)})
        self.assertIsInstance(await self.dispatch(verdict, worker), Mismatch)

    async def test_wrong_capability_request_or_arguments_are_rejected(self):
        authorization = self.authorization()
        from jarvis.runtime import Correlation
        correct = Correlation.from_request(authorization.request, attempt_id=uuid4().hex)
        for override in ({"capability_id": "files.delete"}, {"correlation": correct},
                         {"correlation": replace(correct, profile_id="other")},
                         {"arguments": (Argument("zone", "other"),)},
                         {"evidence": (ContextReference("observation", "invented"),)}):
            step = await self.dispatch(authorization, ClockWorker(override=override))
            self.assertIsInstance(step, Mismatch, override)
        worker = ClockWorker()
        denied = await execute(authorization, {"clock.read": worker}, self.scope)
        self.assertIsInstance(denied, NotAuthorized)
        self.assertEqual(worker.calls, 0)
        for proof in (False, "truthy"):
            step = await execute(authorization, {"clock.read": worker}, self.scope,
                                 verifiers={"clock.read": lambda *_: proof})
            self.assertIsInstance(step, Mismatch)
        # A well-formed failure/partial/unknown effect never produces a success receipt.
        for override in (
                {"status": ResultStatus.UNKNOWN, "effect": EffectState.UNKNOWN,
                 "value": None, "evidence": (), "problem": RuntimeProblem("effect_unknown")},
                {"status": ResultStatus.PARTIAL, "problem": RuntimeProblem("partial_observation")},
                {"effect": EffectState.CONFIRMED}):
            step = await self.dispatch(authorization, ClockWorker(override=override))
            self.assertIsInstance(step, Mismatch)
        # A local-change result with no confirmed effect cannot be accepted either.
        decision = self.decision()
        local = replace(self.capability, effect_kind=EffectKind.LOCAL_CHANGE)
        local_catalog = Catalog(CapabilityHub((local,)), self.catalog.entries)
        allowed = authorize(decision, local_catalog, self.scope,
                            instruction=Instruction(decision.request, ActionProposal(
                                "clock.read", (Argument("zone", "local"),))))
        self.assertIsInstance(allowed, Authorization)
        step = await self.dispatch(allowed, ClockWorker())
        self.assertIsInstance(step, Mismatch)

    async def test_without_core_authority_or_worker_nothing_runs(self):
        step = await execute(Refused("not_a_task", "x"), {"clock.read": ClockWorker()}, self.scope)
        self.assertIsInstance(step, NotAuthorized)
        worker = ClockWorker()
        empty = await execute(self.authorization(), {}, self.scope)
        self.assertIsInstance(empty, NotAuthorized)
        self.assertEqual(worker.calls, 0)
        other = TrustedScope("baska-profil", self.origin.session_id)
        self.assertIsInstance(await execute(self.authorization(), {"clock.read": worker}, other),
                              NotAuthorized)
        self.assertEqual(worker.calls, 0)

    async def test_actual_core_refusals_never_reach_worker(self):
        decision = self.decision()
        bound = Instruction(decision.request, ActionProposal("clock.read", (Argument("zone", "local"),)))
        worker = ClockWorker()
        wrong_target = replace(decision, action=ActionProposal("clock.read", (Argument("zone", "other"),)))
        forged_ref = replace(decision, references=(ContextReference("account", "invented"),))
        external = replace(self.capability, effect_kind=EffectKind.EXTERNAL_CHANGE)
        external_catalog = Catalog(CapabilityHub((external,)), self.catalog.entries)
        verdicts = (
            (authorize(decision, self.catalog, self.scope), Refusal.UNVERIFIED_ACTION),
            (authorize(wrong_target, self.catalog, self.scope, instruction=bound), Refusal.SCOPE_MISMATCH),
            (authorize(forged_ref, self.catalog, self.scope, instruction=bound), Refusal.INVALID_REFERENCE),
            (authorize(decision, self.catalog, self.scope, instruction=bound, target_profile="other"),
             Refusal.DATA_POLICY),
            (authorize(decision, external_catalog, self.scope, instruction=bound), None),
            (authorize(decision, self.catalog, self.scope, instruction=Instruction(
                decision.request, bound.action, argument_payloads=(
                    ("zone", Payload(DataSource.PROFILE_RECORD, "local", "other")),))),
             Refusal.DATA_POLICY),
        )
        for verdict, reason in verdicts:
            if reason is None:
                self.assertIsInstance(verdict, PendingConfirmation)
            else:
                self.assertIsInstance(verdict, Refused)
                self.assertIs(verdict.reason, reason)
            self.assertIsInstance(await self.dispatch(verdict, worker), NotAuthorized)
        self.assertEqual(worker.calls, 0)

    async def test_executor_adds_no_second_approval_step(self):
        source = Path(self.directory.name) / "record.txt"
        source.write_text(uuid4().hex, encoding="utf-8")
        capability = Capability("record.read", "records", "records", "Kayıt oku",
                                Support.SUPPORTED, (ArgumentSpec("id", ValueKind.INTEGER),),
                                ValueKind.TEXT, EffectKind.READ_ONLY)
        catalog = Catalog(CapabilityHub((capability,)),
                          (CatalogEntry("record.read", "Kayıt", "Yerel kaydı oku"),))
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text="17. kaydı oku.")
        proposal = ActionProposal("record.read", (Argument("id", 17),))
        decision = BrainDecision(request, DecisionKind.TASK, "Kayıt oku", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT, action=proposal)

        class RecordReader:
            calls = 0
            override = None

            async def run(self, authorization, *, correlation):
                self.calls += 1
                action = authorization.proposal
                path = {17: source}[action.arguments[0].value]
                return WorkerResult(correlation, action.capability_id, ResultStatus.SUCCEEDED,
                                    EffectState.NONE, (path.read_text(encoding="utf-8")
                                                       if self.override is None else self.override),
                                    (ContextReference("observation", correlation.attempt_id),),
                                    arguments=action.arguments)

        worker = RecordReader()
        verdict = apply(decision, catalog, self.scope,
                        instruction=Instruction(request, ActionProposal("record.read", (Argument("id", 17),))))
        def verify_record(authorization, result):
            return (result.value == source.read_text(encoding="utf-8")
                    and result.evidence == (ContextReference("observation", result.correlation.attempt_id),))

        step = await execute(verdict, {"record.read": worker}, self.scope,
                             verifiers={"record.read": verify_record})
        self.assertIsInstance(step, Receipt)
        self.assertEqual(worker.calls, 1)
        self.assertEqual(step.observed, source.read_text(encoding="utf-8"))
        self.assertNotIn("onay", describe(step).casefold())
        self.assertIs(Risk.READ, step.authorization.risk)
        worker.override = "invented observation"
        rejected = await execute(verdict, {"record.read": worker}, self.scope,
                                 verifiers={"record.read": verify_record})
        self.assertIsInstance(rejected, Mismatch)
        self.assertEqual(worker.calls, 2)

    async def test_reference_requires_openable_scoped_domain_evidence(self):
        from hashlib import sha256
        source = Path(self.directory.name) / "artifact.txt"
        source.write_text("verified", encoding="utf-8")
        reference = ContextReference("artifact", uuid4().hex)
        capability = replace(self.capability, result_kind=ValueKind.REFERENCE)
        catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
        from jarvis.core import ArtifactEvidence
        decision = self.decision()
        verdict = authorize(decision, catalog, self.scope,
                            instruction=Instruction(decision.request, decision.action))
        worker = ClockWorker(observed=reference)
        self.assertIsInstance(await self.dispatch(verdict, worker), Mismatch)

        def verify(auth, result):
            return ArtifactEvidence(result.value, auth.request.owner_id, auth.request.profile_id,
                                    auth.request.request_id, str(source), sha256(source.read_bytes()).hexdigest())

        async def dispatch(check):
            return await execute(verdict, {"clock.read": worker}, self.scope, verifiers={"clock.read": check})

        receipt = await dispatch(verify)
        self.assertIsInstance(receipt, Receipt)
        self.assertEqual(receipt.artifact.version, sha256(source.read_bytes()).hexdigest())
        self.assertIsInstance(await dispatch(lambda a, r: replace(verify(a, r), profile_id="other")), Mismatch)
        source.unlink()
        self.assertIsInstance(await dispatch(verify), Mismatch)
