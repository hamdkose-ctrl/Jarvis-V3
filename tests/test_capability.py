"""Catalog behavior only. Test capabilities are not registered production tools."""

from dataclasses import FrozenInstanceError, replace
import unittest

from jarvis.capability import (
    ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind,
)
from jarvis.decision import ActionProposal, Argument
from jarvis.request import ContextReference


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        self.entry = Capability(
            capability_id="test.read", domain_id="files", expert_id="files",
            summary="Read a selected source", support=Support.SUPPORTED,
            arguments=(ArgumentSpec("target", ValueKind.REFERENCE, reference_kind="file"),
                       ArgumentSpec("limit", ValueKind.INTEGER, required=False)),
            result_kind=ValueKind.TEXT, effect_kind=EffectKind.READ_ONLY,
        )
        self.hub = CapabilityHub((self.entry,))
        self.target = Argument("target", ContextReference("file", "opaque"))

    def test_empty_and_single_catalog_views(self):
        empty = CapabilityHub()
        self.assertEqual(empty.cards(), ())
        with self.assertRaises(ValueError):
            empty.validate(ActionProposal("test.read", (self.target,)))
        card, = self.hub.cards()
        self.assertEqual(card.capability_id, self.entry.capability_id)
        self.assertEqual(card.expert_id, self.entry.expert_id)
        self.assertEqual(card.support, self.entry.support)
        self.assertFalse(hasattr(card, "arguments"))
        self.assertIs(self.hub.get(card.capability_id), self.entry)
        with self.assertRaises(FrozenInstanceError):
            self.hub.capabilities = ()
        with self.assertRaises(ValueError):
            CapabilityHub((self.entry, self.entry))
        with self.assertRaises(ValueError):
            replace(self.entry, arguments=(ArgumentSpec("x", ValueKind.TEXT),
                                           ArgumentSpec("x", ValueKind.INTEGER)))
        with self.assertRaises(ValueError):
            ArgumentSpec("x", ValueKind.TEXT, reference_kind="file")

    def test_same_proposal_validation_rejects_unknown_or_unsupported(self):
        proposal = ActionProposal("test.read", (self.target,))
        self.assertIs(self.hub.validate(proposal), self.entry)
        unavailable = CapabilityHub((replace(self.entry, support=Support.UNAVAILABLE),))
        self.assertEqual(unavailable.cards()[0].support, Support.UNAVAILABLE)
        with self.assertRaises(ValueError):
            unavailable.validate(proposal)
        with self.assertRaises(ValueError):
            self.hub.validate(ActionProposal("invented"))
        with self.assertRaises(ValueError):
            self.hub.validate("test.read")

    def test_only_a_local_change_can_allow_direct_local_text(self):
        arguments = (ArgumentSpec("app", ValueKind.TEXT, literal_ids=("chrome",)),)
        local = replace(self.entry, arguments=arguments, effect_kind=EffectKind.LOCAL_CHANGE,
                        allow_direct_local_text=True)
        self.assertTrue(local.allow_direct_local_text)
        for effect in (EffectKind.READ_ONLY, EffectKind.EXTERNAL_CHANGE):
            with self.subTest(effect=effect), self.assertRaises(ValueError):
                replace(local, effect_kind=effect)

    def test_argument_schema_rejects_missing_extra_wrong_type_and_reference(self):
        valid = ActionProposal("test.read", (self.target, Argument("limit", 10)))
        self.assertIs(self.hub.validate(valid), self.entry)
        for args in ((), (Argument("target", "raw path"),),
                     (Argument("target", ContextReference("account", "opaque")),),
                     (self.target, Argument("extra", True)),
                     (self.target, Argument("limit", True)),
                     (self.target, Argument("limit", 1.5)),
                     (self.target, Argument("limit", None))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.hub.validate(ActionProposal("test.read", args))
        for kind, valid, invalid in (
                (ValueKind.TEXT, "text", 2),
                (ValueKind.NUMBER, 1.5, True),
                (ValueKind.BOOLEAN, True, 1),
                (ValueKind.NULL, None, "")):
            spec = ArgumentSpec("x", kind)
            self.assertTrue(spec.accepts(Argument("x", valid)))
            self.assertFalse(spec.accepts(Argument("x", invalid)))
