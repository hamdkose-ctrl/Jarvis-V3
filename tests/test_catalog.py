"""Small catalog: short cards, literal data lookup, and the same CapabilityHub records."""

import unittest

from jarvis.capability import (
    ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind,
)
from jarvis.candidates import CandidateKind
from jarvis.catalog import Catalog, CatalogEntry


def volume_capability():
    return Capability("pc.set_volume", "pc", "pc-expert", "Ses seviyesini ayarla.",
                      Support.SUPPORTED, (ArgumentSpec("level", ValueKind.INTEGER),),
                      ValueKind.INTEGER, EffectKind.LOCAL_CHANGE)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog(CapabilityHub((volume_capability(),)),
                               (CatalogEntry("pc.set_volume", "Ses ve ses seviyesi",
                                             "Ses seviyesini okur ve değiştirir."),))

    def test_cards_stay_short_and_capability_keeps_its_full_schema(self):
        card, = self.catalog.cards()
        self.assertNotIn("level", repr(card))
        self.assertEqual([spec.name for spec in self.catalog.capability("pc.set_volume").arguments],
                         ["level"])

    def test_search_is_literal_data_lookup_not_intent_routing(self):
        self.assertEqual([item.entry_id for item in self.catalog.search("SES")], ["pc.set_volume"])
        self.assertEqual([item.entry_id for item in self.catalog.search("pc.set")], ["pc.set_volume"])
        self.assertEqual(self.catalog.search("sesi 20 yap"), ())
        with self.assertRaises(ValueError):
            self.catalog.search("  ")

    def test_catalog_entries_become_observed_capability_candidates(self):
        candidate = self.catalog.candidate("pc.set_volume")
        self.assertEqual(candidate.kind, CandidateKind.CAPABILITY)
        self.assertEqual(candidate.reference().kind, "capability")
        with self.assertRaises(ValueError):
            self.catalog.candidate("pc.missing")

    def test_health_view_uses_existing_tool_and_model_declarations(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from jarvis.paths import ProfilePaths
        from jarvis.providers.provider_catalog import provider_hub
        providers = provider_hub()
        with TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile")
            view = self.catalog.health(providers, profile)
            self.assertEqual(view.tools, self.catalog.hub.cards())
            self.assertEqual(tuple(item.route for item in view.models), providers.routes())
            self.assertTrue(all(item.last_event is None for item in view.models))
            self.assertFalse(profile.root.exists())

    def test_every_hub_capability_is_described_once(self):
        with self.assertRaises(ValueError):
            Catalog(CapabilityHub((volume_capability(),)), ())
        with self.assertRaises(ValueError):
            Catalog(CapabilityHub((volume_capability(),)),
                    (CatalogEntry("pc.set_volume", "Ses", "a."),
                     CatalogEntry("pc.set_volume", "Ses", "b.")))


if __name__ == "__main__":
    unittest.main()
