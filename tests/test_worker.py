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
from jarvis.core import Authorization, Refused, Risk, TrustedScope, authorize
from jarvis.decision import (ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation,
                             TaskShape)
from jarvis.paths import ProfilePaths
from jarvis.permission import apply
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.worker import ArtifactEvidence, Mismatch, NotAuthorized, Receipt, WorkerResult, describe, execute


class ClockWorker:
    """Read-only test Worker: reports what it observed, never invents it."""

    def __init__(self, *, override=None, observed="2026-12-11T00:00:00Z"):
        self.calls = 0
        self.override = override
        self.observed = observed

    async def run(self, authorization):
        self.calls += 1
        proposal = authorization.proposal
        values = dict(capability_id=proposal.capability_id,
                      request_id=authorization.request.request_id,
                      arguments=proposal.arguments, observed=self.observed)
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

    def authorization(self):
        verdict = authorize(self.decision(), self.catalog, self.scope)
        self.assertIsInstance(verdict, Authorization)
        return verdict

    async def test_one_typed_call_accepts_only_observed_results(self):
        worker = ClockWorker()
        step = await execute(self.authorization(), {"clock.read": worker}, self.scope)
        self.assertIsInstance(step, Receipt)
        self.assertEqual(step.observed, "2026-12-11T00:00:00Z")
        self.assertEqual(worker.calls, 1)
        self.assertTrue(describe(step).startswith("Yapıldı: clock.read"))

    async def test_missing_observation_is_a_mismatch_not_success(self):
        step = await execute(self.authorization(), {"clock.read": ClockWorker(observed=None)},
                             self.scope)
        self.assertIsInstance(step, Mismatch)
        self.assertIn("kanıtlanmadı", describe(step))

    async def test_observation_must_match_catalog_even_for_falsy_values(self):
        for kind, value, expected in ((ValueKind.TEXT, False, Mismatch),
                                      (ValueKind.INTEGER, False, Mismatch),
                                      (ValueKind.INTEGER, 0, Receipt),
                                      (ValueKind.BOOLEAN, False, Receipt)):
            capability = replace(self.capability, result_kind=kind)
            catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
            verdict = authorize(self.decision(), catalog, self.scope)
            step = await execute(verdict, {"clock.read": ClockWorker(observed=value)}, self.scope)
            self.assertIsInstance(step, expected, (kind, value))

    async def test_boolean_does_not_prove_an_integer_argument(self):
        capability = replace(self.capability, arguments=(ArgumentSpec("offset", ValueKind.INTEGER),))
        catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
        proposal = ActionProposal("clock.read", (Argument("offset", 1),))
        decision = replace(self.decision(), action=proposal)
        verdict = authorize(decision, catalog, self.scope)
        worker = ClockWorker(override={"arguments": (Argument("offset", True),)})
        self.assertIsInstance(await execute(verdict, {"clock.read": worker}, self.scope), Mismatch)

    async def test_wrong_capability_request_or_arguments_are_rejected(self):
        for override in ({"capability_id": "files.delete"}, {"request_id": uuid4().hex},
                         {"arguments": (Argument("zone", "other"),)}):
            step = await execute(self.authorization(), {"clock.read": ClockWorker(override=override)},
                                 self.scope)
            self.assertIsInstance(step, Mismatch, override)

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

            async def run(self, authorization):
                self.calls += 1
                action = authorization.proposal
                path = {17: source}[action.arguments[0].value]
                return WorkerResult(action.capability_id, authorization.request.request_id,
                                    action.arguments, path.read_text(encoding="utf-8"))

        worker = RecordReader()
        verdict = apply(decision, catalog, self.scope)
        step = await execute(verdict, {"record.read": worker}, self.scope)
        self.assertIsInstance(step, Receipt)
        self.assertEqual(worker.calls, 1)
        self.assertEqual(step.observed, source.read_text(encoding="utf-8"))
        self.assertNotIn("onay", describe(step).casefold())
        self.assertIs(Risk.READ, step.authorization.risk)

    async def test_reference_requires_openable_scoped_domain_evidence(self):
        from hashlib import sha256
        source = Path(self.directory.name) / "artifact.txt"
        source.write_text("verified", encoding="utf-8")
        reference = ContextReference("artifact", uuid4().hex)
        capability = replace(self.capability, result_kind=ValueKind.REFERENCE)
        catalog = Catalog(CapabilityHub((capability,)), self.catalog.entries)
        verdict = authorize(self.decision(), catalog, self.scope)
        worker = ClockWorker(observed=reference)
        self.assertIsInstance(await execute(verdict, {"clock.read": worker}, self.scope), Mismatch)

        class VerifiedWorker(ClockWorker):
            async def verify_artifact(self, auth, observed):
                content = source.read_bytes()
                return ArtifactEvidence(observed, auth.request.owner_id,
                                        auth.request.profile_id, auth.request.request_id,
                                        str(source), sha256(content).hexdigest())

        worker = VerifiedWorker(observed=reference)
        receipt = await execute(verdict, {"clock.read": worker}, self.scope)
        self.assertIsInstance(receipt, Receipt)
        self.assertTrue(receipt.verified_observation())
        self.assertEqual(receipt.artifact.version, sha256(source.read_bytes()).hexdigest())
        self.assertFalse(replace(receipt, artifact=replace(receipt.artifact, profile_id="other"))
                         .verified_observation())
        self.assertFalse(replace(receipt, artifact=None).verified_observation())
        source.unlink()
        self.assertIsInstance(await execute(verdict, {"clock.read": worker}, self.scope), Mismatch)
