"""Request shape and immutable input; no fake routing or effect."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone, timedelta
import unittest
from uuid import uuid4

from jarvis.request import ContextReference, Request, RequestSource, UIInput


class RequestTests(unittest.TestCase):
    def request(self, **changes):
        values = dict(request_id=uuid4().hex, session_id=uuid4().hex,
                      owner_id="local", profile_id="default", source=RequestSource.TEXT,
                      created_at=datetime.now(timezone.utc), text="Şu belgeyi özetle")
        values.update(changes)
        return Request(**values)

    def test_text_and_context_remain_separate(self):
        ref = ContextReference("file", "private-reference")
        request = self.request(context=(ref,))
        self.assertEqual(request.text, "Şu belgeyi özetle")
        self.assertEqual(request.context, (ref,))
        self.assertNotIn("private-reference", repr(request))
        self.assertNotIn(request.text, repr(request))
        with self.assertRaises(FrozenInstanceError):
            request.text = "changed"
        with self.assertRaises(FrozenInstanceError):
            ref.reference_id = "changed"

    def test_typed_ui_is_an_explicit_alternative(self):
        request = self.request(source=RequestSource.UI, text=None, ui=UIInput("open_selection"))
        self.assertIsNone(request.text)
        self.assertEqual(request.ui.action_id, "open_selection")
        self.assertEqual(self.request(source=RequestSource.UI).source, RequestSource.UI)
        for changes in ({"ui": UIInput("open_selection")},
                        {"text": None}, {"text": None, "ui": UIInput("open_selection")},
                        {"source": RequestSource.UI, "text": None, "ui": "open_selection"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.request(**changes)

    def test_invalid_identity_source_time_and_context_are_rejected(self):
        request = self.request()
        for changes in ({"request_id": "fake"}, {"session_id": ""},
                        {"owner_id": ""}, {"profile_id": None}, {"source": "text"},
                        {"created_at": datetime.now()},
                        {"created_at": datetime.now(timezone(timedelta(hours=3)))},
                        {"context": [ContextReference("file", "ref")]},
                        {"context": ("fake",)}, {"text": "  "}, {"text": 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(request, **changes)
        for constructor, args in ((ContextReference, ("", "ref")),
                                  (ContextReference, ("file", "")), (UIInput, ("",))):
            with self.assertRaises(ValueError):
                constructor(*args)
