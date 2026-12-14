"""The exact text protocol rejects anything outside its complete command grammar."""

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from jarvis.decision import ActionProposal, Argument
from jarvis.reflex import propose_reflex
from jarvis.request import ContextReference, RequestOrigin, RequestSource


class ReflexTests(unittest.TestCase):
    def request(self, text):
        origin = RequestOrigin(uuid4().hex, "owner", "profile", RequestSource.TEXT)
        return origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)

    def test_exact_commands_only_propose_typed_actions(self):
        cases = {
            "  SUS  ": ActionProposal("voice.mute"),
            "mute": ActionProposal("voice.mute"),
            "SAAT KAÇ?": ActionProposal("clock.read", (Argument("zone", "local"),)),
            "TARİH NE": ActionProposal("date.read", (Argument("zone", "local"),)),
            "SESİ   20 yap": ActionProposal("pc.set_volume", (Argument("level", 20),)),
            'sesi\t20 yap': ActionProposal("pc.set_volume", (Argument("level", 20),)),
            "sesi yüzde 0 yap": ActionProposal("pc.set_volume", (Argument("level", 0),)),
            "sesi %100 yap": ActionProposal("pc.set_volume", (Argument("level", 100),)),
        }
        for text, proposal in cases.items():
            with self.subTest(text=text):
                self.assertEqual(propose_reflex(self.request(text)), proposal)

    def test_no_reflex_for_ambiguous_quoted_compound_or_invalid_input(self):
        for text in ("sesi kapatma", "susma", "bana sus dedi", "\"sus\"", "sus lütfen",
                     "sesi 20 yap ve Chrome'u aç", "sesi 20 yap.", "bunu 20 yap", "iptal",
                     'sesi\\t20 Yap', 'sesi 20\nyap', "sesi 101 yap", "sesi -1 yap", "sesi 2.5 yap", "sesi ２０ yap",
                     "sesi 20\\nyap", "sesi yüzde %20 yap", "sesi 20" + " " * 64 + " yap"):
            with self.subTest(text=text):
                self.assertIsNone(propose_reflex(self.request(text)))

    def test_selected_context_and_other_origins_never_use_text_reflex(self):
        request = self.request("sus")
        self.assertIsNone(propose_reflex(replace(request, source=RequestSource.VOICE)))
        self.assertIsNone(propose_reflex(
            replace(request, context=(ContextReference("last_output", "previous"),))))
