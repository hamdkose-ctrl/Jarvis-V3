"""05.1 - Core is the only authority; a proposal is never permission."""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import (Authorization, Instruction, PendingConfirmation, Refusal, Refused, TrustedScope,
                         authorize, describe)
from jarvis.datapolicy import DataSource, Payload
from jarvis.decision import (ActionProposal, Argument, BrainDecision, DecisionKind, ExpertProposal, GoalRelation,
                             TaskShape)
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource


def capability(identifier="files.open", effect=EffectKind.READ_ONLY, support=Support.SUPPORTED,
               expert="files", domain="files"):
    return Capability(identifier, domain, expert, "Dosya aç", support,
                      (ArgumentSpec("target", ValueKind.TEXT, required=True),),
                      ValueKind.TEXT, effect)


def catalog(*items):
    hub = CapabilityHub(tuple(items))
    return Catalog(hub, tuple(CatalogEntry(item.capability_id, "Dosya aç", "Seçili dosyayı açar.")
                              for item in items))


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.profile = ProfilePaths(Path(self.directory.name) / "profile-a")
        self.origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name,
                                    RequestSource.TEXT)
        self.request = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                          text="a.txt dosyasını aç")
        self.scope = TrustedScope(self.profile.root.name, self.origin.session_id)

    def decision(self, *, kind=DecisionKind.TASK, action=None, expert="files", domain="files",
                 missing=()):
        return BrainDecision(self.request, kind, "aç", GoalRelation.NEW, domain, expert,
                             TaskShape.DIRECT if kind.is_task else None,
                             (), missing, action, "Hazırım.")

    def open_action(self, target="a.txt"):
        return ActionProposal("files.open", (Argument("target", target),))

    def test_read_only_capability_is_authorized_without_executing_anything(self):
        decision = self.decision(action=self.open_action())
        self.assertIs(authorize(decision, catalog(capability()), self.scope).reason,
                      Refusal.UNVERIFIED_ACTION)
        verdict = authorize(decision, catalog(capability()), self.scope,
                            instruction=Instruction(self.request, self.open_action()))
        self.assertIsInstance(verdict, Authorization)
        self.assertEqual(verdict.capability.capability_id, "files.open")
        self.assertEqual(str(verdict.risk), "read")
        self.assertIn("Henüz yürütülmedi", describe(verdict))
        for name in ("executed", "effect", "result"):
            self.assertFalse(hasattr(verdict, name))

    def test_non_task_and_missing_data_have_no_authority(self):
        text = describe(authorize(self.decision(kind=DecisionKind.CHAT), catalog(capability()),
                                  self.scope))
        self.assertIn("eylem değildir", text)
        verdict = authorize(self.decision(missing=("target",)), catalog(capability()),
                            self.scope)
        self.assertIsInstance(verdict, Refused)
        self.assertIs(verdict.reason, Refusal.MISSING_DATA)
        self.assertIn("target", verdict.detail)
        self.assertIs(authorize(self.decision(), catalog(capability()), self.scope).reason,
                      Refusal.MISSING_ACTION)

    def test_unknown_unsupported_and_mismatched_owners_are_refused(self):
        self.assertIs(authorize(self.decision(action=self.open_action()), catalog(),
                                self.scope).reason, Refusal.UNKNOWN_CAPABILITY)
        self.assertIs(authorize(self.decision(action=self.open_action()),
                                catalog(capability(support=Support.UNAVAILABLE)),
                                self.scope).reason, Refusal.UNSUPPORTED_CAPABILITY)
        self.assertIs(authorize(self.decision(action=self.open_action(), expert="calendar"),
                                catalog(capability()), self.scope).reason,
                      Refusal.OWNER_MISMATCH)
        self.assertIs(authorize(self.decision(action=self.open_action(), domain="calendar"),
                                catalog(capability()), self.scope).reason,
                      Refusal.OWNER_MISMATCH)

    def test_arguments_are_checked_by_the_shared_catalog_schema(self):
        wrong_type = ActionProposal("files.open", (Argument("target", 42),))
        self.assertIs(authorize(self.decision(action=wrong_type), catalog(capability()),
                                self.scope).reason, Refusal.INVALID_ARGUMENTS)
        unknown = ActionProposal("files.open", (Argument("target", "a.txt"),
                                                Argument("extra", "x")))
        self.assertIs(authorize(self.decision(action=unknown), catalog(capability()),
                                self.scope).reason, Refusal.INVALID_ARGUMENTS)
        missing = ActionProposal("files.open", ())
        self.assertIs(authorize(self.decision(action=missing), catalog(capability()),
                                self.scope).reason, Refusal.INVALID_ARGUMENTS)

    def test_external_effect_parks_for_confirmation_instead_of_acting(self):
        mail = Capability("mail.send", "mail", "mail", "Mail gönder", Support.SUPPORTED,
                          (ArgumentSpec("target", ValueKind.TEXT, required=True),),
                          ValueKind.TEXT, EffectKind.EXTERNAL_CHANGE)
        decision = self.decision(action=ActionProposal("mail.send",
                                                       (Argument("target", "a@b.c"),)),
                                 expert="mail", domain="mail")
        verdict = authorize(decision, catalog(mail), self.scope)
        self.assertIsInstance(verdict, PendingConfirmation)
        self.assertIn("Onay bekliyor", describe(verdict))
        instruction = Instruction(self.request, ActionProposal("mail.send", (Argument("target", "a@b.c"),)),
                                  argument_payloads=(("target", Payload(DataSource.USER, "a@b.c")),))
        allowed = authorize(decision, catalog(mail), self.scope, instruction=instruction)
        self.assertIsInstance(allowed, Authorization)
        self.assertEqual(str(allowed.risk), "external")
        cross_profile = authorize(decision, catalog(mail), self.scope,
                                  instruction=instruction, target_profile="other")
        self.assertIsInstance(cross_profile, Refused)
        self.assertIs(cross_profile.reason, Refusal.DATA_POLICY)
        cross_profile_read = authorize(self.decision(action=self.open_action()),
                                       catalog(capability()), self.scope, target_profile="other")
        self.assertIsInstance(cross_profile_read, Refused)
        self.assertIs(cross_profile_read.reason, Refusal.DATA_POLICY)

    def test_target_device_account_and_operation_must_match_trusted_binding(self):
        action = ActionProposal("device.set", (Argument("device", "display"),
                                                Argument("account", "local-a"),
                                                Argument("level", 45)))
        entry = Capability("device.set", "pc", "pc", "Set device", Support.SUPPORTED,
                           (ArgumentSpec("device", ValueKind.TEXT),
                            ArgumentSpec("account", ValueKind.TEXT),
                            ArgumentSpec("level", ValueKind.INTEGER)),
                           ValueKind.INTEGER, EffectKind.LOCAL_CHANGE)
        other = replace(entry, capability_id="device.reset")
        device_request = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                            text="Ekranı bu hesapta yüzde 45 yap.")
        binding = Instruction(device_request, action)
        for changed in (
            replace(action, capability_id=other.capability_id),
            replace(action, arguments=(Argument("device", "audio"), *action.arguments[1:])),
            replace(action, arguments=(action.arguments[0], Argument("account", "local-b"), action.arguments[2])),
            replace(action, arguments=(*action.arguments[:2], Argument("level", 60))),
        ):
            decision = replace(self.decision(action=changed, expert="pc", domain="pc"),
                               request=device_request)
            self.assertIs(authorize(decision, catalog(entry, other), self.scope,
                                    instruction=binding).reason, Refusal.SCOPE_MISMATCH)
        decision = replace(self.decision(action=action, expert="pc", domain="pc"),
                           request=device_request)
        self.assertIs(authorize(decision, catalog(entry), self.scope).reason,
                      Refusal.UNVERIFIED_ACTION)
        self.assertIsInstance(authorize(decision, catalog(entry), self.scope, instruction=binding),
                              Authorization)

    def test_clarified_level_requires_original_device_and_exact_new_value(self):
        from jarvis.decision import LocalEffect
        from jarvis.windows_worker import WindowsWorker
        from datetime import timedelta
        target = ContextReference("goal", uuid4().hex + ":1")
        old = replace(self.request, text="Sesi ayarla", created_at=self.request.created_at - timedelta(seconds=1))
        answer = replace(self.request, request_id=uuid4().hex, text="30")
        scope = replace(self.scope, request_id=answer.request_id, available_references=(target,))
        proposal = ActionProposal("pc.set_volume", (Argument("level", 30),))
        decision = BrainDecision(answer, DecisionKind.TASK, "Sesi yüzde 30 yap",
            GoalRelation.CONTINUE, task_shape=TaskShape.DIRECT, references=(target,),
            action=proposal, local_effect=LocalEffect("audio", "set", 30))
        attestation = Instruction(answer, local_direct=True, clarification_origin=old)
        auth = authorize(decision, WindowsWorker.catalog, scope, instruction=attestation)
        self.assertIsInstance(auth, Authorization)
        self.assertEqual(auth.goal_reference, target)
        self.assertEqual(auth.clarification_origin_id, old.request_id)
        for raw in ("30 değil", "30 veya 40", "-30", "30 yapma", "30 artır"):
            changed = replace(answer, text=raw)
            refused = authorize(replace(decision, request=changed), WindowsWorker.catalog, scope,
                instruction=replace(attestation, request=changed))
            self.assertIsInstance(refused, Refused)
        for raw in ("Ekranı ayarla", "Ses ve ekran", "Sesi 20 yap", '"Sesi ayarla"'):
            refused = authorize(decision, WindowsWorker.catalog, scope,
                instruction=replace(attestation, clarification_origin=replace(old, text=raw)))
            self.assertIsInstance(refused, Refused)
        self.assertIsInstance(authorize(decision, WindowsWorker.catalog, scope,
                                       instruction=Instruction(answer, local_direct=True)), Refused)
        self.assertIsInstance(authorize(replace(decision, local_effect=LocalEffect("screen", "set", 30)),
                                      WindowsWorker.catalog, scope, instruction=attestation), Refused)

    def test_direct_core_and_expert_reject_unobserved_and_stale_references(self):
        for kind in ("file", "person", "account", "device"):
            known = ContextReference(kind, "known")
            forged = ContextReference(kind, "invented")
            entry = Capability("records.read", "files", "files", "Read", Support.SUPPORTED,
                               (ArgumentSpec("target", ValueKind.REFERENCE, reference_kind=kind),),
                               ValueKind.TEXT, EffectKind.READ_ONLY)
            good = ActionProposal(entry.capability_id, (Argument("target", known),))
            bad = ActionProposal(entry.capability_id, (Argument("target", forged),))
            scoped = replace(self.scope, request_id=self.request.request_id,
                             available_references=(known,))
            for proposal in (self.decision(action=bad),
                             ExpertProposal(self.request, "files", bad, ()),
                             replace(self.decision(action=good), references=(forged,)),
                             ExpertProposal(self.request, "files", good, (forged,))):
                binding = Instruction(self.request, proposal.action)
                self.assertIs(authorize(proposal, catalog(entry), scoped, instruction=binding).reason,
                              Refusal.INVALID_REFERENCE)
            good_binding = Instruction(self.request, good)
            self.assertIsInstance(authorize(self.decision(action=good), catalog(entry), scoped,
                                            instruction=good_binding), Authorization)
            self.assertIsInstance(authorize(ExpertProposal(self.request, "files", good), catalog(entry),
                                            scoped, instruction=good_binding), Authorization)
            self.assertIs(authorize(self.decision(action=good), catalog(entry), self.scope,
                                    instruction=good_binding).reason, Refusal.INVALID_REFERENCE)
            stale = replace(scoped, request_id=uuid4().hex)
            self.assertIs(authorize(self.decision(action=good), catalog(entry), stale,
                                    instruction=good_binding).reason, Refusal.SCOPE_MISMATCH)

    def test_argument_provenance_is_not_inferred_from_model_or_action_binding(self):
        mail = capability("mail.send", EffectKind.EXTERNAL_CHANGE, expert="mail", domain="mail")
        action = ActionProposal(mail.capability_id, (Argument("target", "literal"),))
        decision = self.decision(action=action, expert="mail", domain="mail")
        for source in (None, DataSource.MODEL, DataSource.WEB, DataSource.EXTERNAL_DOCUMENT,
                       DataSource.MESSAGE, DataSource.PROFILE_RECORD):
            payloads = () if source is None else (("target", Payload(source, "literal",
                         self.scope.profile_id if source is DataSource.PROFILE_RECORD else None)),)
            binding = Instruction(self.request, action, argument_payloads=payloads)
            self.assertIsInstance(authorize(decision, catalog(mail), self.scope, instruction=binding),
                                  PendingConfirmation)
        user = Instruction(self.request, action,
                           argument_payloads=(("target", Payload(DataSource.USER, "literal")),))
        accepted = authorize(decision, catalog(mail), self.scope, instruction=user)
        self.assertIsInstance(accepted, Authorization)
        self.assertEqual(accepted.argument_payloads, user.argument_payloads)
        with self.assertRaises(ValueError):
            Instruction(self.request, action,
                        argument_payloads=(("target", Payload(DataSource.USER, "different")),))
        read = self.decision(action=self.open_action())
        verified = authorize(read, catalog(capability()), self.scope,
                             instruction=Instruction(self.request, self.open_action()))
        self.assertIs(verified.argument_payloads[0][1].source, DataSource.MODEL)

    def test_chat_answer_cannot_report_work_it_never_did(self):
        for kind in (DecisionKind.CHAT, DecisionKind.EXPLANATION, DecisionKind.AUDIT):
            decision = BrainDecision(self.request, kind, "bilgi", reply="İşlem tamamlandı.")
            verdict = authorize(decision, catalog(capability()), self.scope)
            self.assertIs(verdict.reason, Refusal.NOT_A_TASK)
            self.assertNotIn(decision.reply, describe(verdict))

    def test_scope_must_come_from_the_runtime_and_be_complete(self):
        for scope in (TrustedScope("other", self.origin.session_id),
                      TrustedScope(self.scope.profile_id, uuid4().hex),
                      TrustedScope(self.scope.profile_id, self.origin.session_id, "other")):
            verdict = authorize(self.decision(action=self.open_action()), catalog(capability()), scope)
            self.assertIsInstance(verdict, Refused)
        with self.assertRaises(ValueError):
            TrustedScope("", self.origin.session_id)
        with self.assertRaises(ValueError):
            authorize(self.decision(action=self.open_action()), catalog(capability()), "scope")
