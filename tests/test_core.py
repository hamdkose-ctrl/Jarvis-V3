"""05.1 - Core is the only authority; a proposal is never permission."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import (Authorization, PendingConfirmation, Refusal, Refused, TrustedScope,
                         authorize, describe)
from jarvis.decision import (ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation,
                             TaskShape)
from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource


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
                             TaskShape.DIRECT, (), missing, action, "Hazırım.")

    def open_action(self, target="a.txt"):
        return ActionProposal("files.open", (Argument("target", target),))

    def test_read_only_capability_is_authorized_without_executing_anything(self):
        verdict = authorize(self.decision(action=self.open_action()), catalog(capability()),
                            self.scope)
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
        allowed = authorize(decision, catalog(mail), self.scope,
                            external_request=self.request, external_action=decision.action)
        self.assertIsInstance(allowed, Authorization)
        self.assertEqual(str(allowed.risk), "external")
        cross_profile = authorize(decision, catalog(mail), self.scope,
                                  external_request=self.request, external_action=decision.action,
                                  target_profile="other")
        self.assertIsInstance(cross_profile, Refused)
        self.assertIs(cross_profile.reason, Refusal.DATA_POLICY)
        cross_profile_read = authorize(self.decision(action=self.open_action()),
                                       catalog(capability()), self.scope, target_profile="other")
        self.assertIsInstance(cross_profile_read, Refused)
        self.assertIs(cross_profile_read.reason, Refusal.DATA_POLICY)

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
