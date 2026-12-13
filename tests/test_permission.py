"""05.2 - explicit instruction is permission; Core asks only for a real gap."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import Authorization, PendingConfirmation, Refusal, Refused, TrustedScope
from jarvis.datapolicy import DataSource, Payload
from jarvis.decision import (ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation,
                             TaskShape)
from jarvis.paths import ProfilePaths
from jarvis.permission import Instruction, apply
from jarvis.request import RequestOrigin, RequestSource


def user_instruction(request, action):
    return Instruction(request, action, argument_payloads=tuple(
        (arg.name, Payload(DataSource.USER, arg.value))
        for arg in action.arguments if type(arg.value) is str))


def mail_capability():
    return Capability("mail.send", "mail", "mail", "Mail gönder", Support.SUPPORTED,
                      (ArgumentSpec("target", ValueKind.TEXT, required=True),),
                      ValueKind.TEXT, EffectKind.EXTERNAL_CHANGE)


def read_capability():
    return Capability("files.open", "files", "files", "Dosya aç", Support.SUPPORTED,
                      (ArgumentSpec("target", ValueKind.TEXT, required=True),),
                      ValueKind.TEXT, EffectKind.READ_ONLY)


def build_catalog(*items):
    return Catalog(CapabilityHub(tuple(items)),
                   tuple(CatalogEntry(item.capability_id, item.summary, item.summary)
                         for item in items))


class PermissionTests(unittest.TestCase):
    def test_other_request_cannot_authorize_an_external_action(self):
        action = ActionProposal("mail.send", (Argument("target", "ali"),))
        decision = self.decision(text="taslak", intent="send", action=action,
                                 expert="mail", domain="mail")
        verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                        instruction=Instruction(self.decision(text="taslak").request, action))
        self.assertIsInstance(verdict, Refused)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        profile = ProfilePaths(Path(self.directory.name) / "profile-a")
        self.origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
        self.scope = TrustedScope(profile.root.name, self.origin.session_id)

    def decision(self, *, text="a.txt dosyasını aç", intent="aç", kind=DecisionKind.TASK,
                 action=None, expert="files", domain="files", missing=()):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        return BrainDecision(request, kind, intent, GoalRelation.NEW, domain, expert,
                             TaskShape.DIRECT, (), missing, action, "Hazırım.")

    def test_explicit_addressed_instruction_needs_no_second_confirmation(self):
        decision = self.decision(text="Ali'ye mail ile 'toplantı iptal' yaz ve gönder",
                                 intent="mail gönder",
                                 action=ActionProposal("mail.send", (Argument("target", "ali"),)),
                                 expert="mail", domain="mail")
        instruction = user_instruction(decision.request, ActionProposal("mail.send", (Argument("target", "ali"),)))
        verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                        instruction=instruction)
        self.assertIsInstance(verdict, Authorization)
        self.assertEqual(str(verdict.risk), "external")

    def test_external_scope_binds_target_and_ignores_model_words(self):
        expected = ActionProposal("mail.send", (Argument("target", "ali"),))
        for target, result in (("ali", Authorization), ("ayşe", Refused)):
            decision = self.decision(text="Ali’ye mail ile merhaba yaz", intent="haberleş",
                                     action=ActionProposal("mail.send", (Argument("target", target),)),
                                     expert="mail", domain="mail")
            verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                            instruction=user_instruction(decision.request, expected))
            self.assertIsInstance(verdict, result)

    def test_ambiguous_send_asks_only_the_missing_field(self):
        decision = self.decision(text="Ali'ye haber ver", intent="mail gönder",
                                 action=ActionProposal("mail.send", (Argument("target", "ali"),)),
                                 expert="mail", domain="mail")
        verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                        instruction=Instruction(decision.request, missing=("kanal", "içerik")))
        self.assertIsInstance(verdict, Refused)
        self.assertIs(verdict.reason, Refusal.MISSING_DATA)
        self.assertIn("kanal", verdict.detail)
        self.assertIn("içerik", verdict.detail)
        self.assertNotIn("alıcı", verdict.detail)

    def test_an_unasked_external_send_is_never_widened_into_authority(self):
        decision = self.decision(text="Ali'ye mail ile 'toplantı iptal' yaz ve gönder",
                                 intent="mail gönder",
                                 action=ActionProposal("mail.send", (Argument("target", "ali"),)),
                                 expert="mail", domain="mail")
        # Without the runtime's explicit instruction: the named fields are asked,
        # and nothing is treated as the user having already said yes.
        verdict = apply(decision, build_catalog(mail_capability()), self.scope)
        self.assertIsInstance(verdict, Refused)
        self.assertIs(verdict.reason, Refusal.MISSING_DATA)
        self.assertNotIsInstance(verdict, Authorization)

    def test_secret_shaped_instruction_never_reaches_an_external_target(self):
        decision = self.decision(text="Ali'ye mail ile 'sk-abcdefghijklmnop1234' gönder",
                                 intent="mail gönder",
                                 action=ActionProposal("mail.send", (Argument("target", "ali"),)),
                                 expert="mail", domain="mail")
        verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                        instruction=user_instruction(decision.request, ActionProposal("mail.send", (Argument("target", "ali"),))))
        self.assertIsInstance(verdict, Refused)
        self.assertIs(verdict.reason, Refusal.DATA_POLICY)

    def test_read_scope_is_not_reopened_as_a_question(self):
        decision = self.decision(action=ActionProposal("files.open",
                                                       (Argument("target", "a.txt"),)))
        verdict = apply(decision, build_catalog(read_capability()), self.scope,
                        instruction=Instruction(decision.request, ActionProposal("files.open", (Argument("target", "a.txt"),))))
        self.assertIsInstance(verdict, Authorization)
        self.assertEqual(verdict.request, decision.request)

    def test_draft_is_not_widened_into_a_send(self):
        decision = self.decision(text="Ali'ye taslak hazırla", intent="mail gönder",
                                 action=ActionProposal("mail.send", (Argument("target", "ali"),)),
                                 expert="mail", domain="mail")
        verdict = apply(decision, build_catalog(mail_capability()), self.scope,
                        instruction=Instruction(decision.request))
        # No explicit send intent: it still parks for confirmation, never sends.
        self.assertIsInstance(verdict, PendingConfirmation)

    def test_gap_flag_from_brain_alone_never_grants_or_denies_authority(self):
        decision = self.decision(action=ActionProposal("files.open",
                                                       (Argument("target", "a.txt"),)))
        narrowed = self.decision(missing=("target",))
        self.assertIs(apply(narrowed, build_catalog(read_capability()), self.scope).reason,
                      Refusal.MISSING_DATA)
        # The instruction is always the bound request, never model text.
        self.assertEqual(Instruction(decision.request).request.text, "a.txt dosyasını aç")
