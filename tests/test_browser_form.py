import unittest
from dataclasses import asdict, replace

from jarvis.browser_observation import DocumentState, FormField, fill_form_field, observe_form_fields
from test_browser_media import MediaSession, DOCUMENT


FIELD = FormField("search", "q", "Ara", "text", "https://example.invalid/search", "get")


class FormSession(MediaSession):
    def send(self, method, params=None):
        if method == "Runtime.evaluate" and params["returnByValue"]:
            self.calls.append((method, params))
            return {"result": {"value": next(self.responses)}}
        return super().send(method, params)


class FormTests(unittest.TestCase):
    def test_metadata_without_values_and_unavailable_form(self):
        raw = {"url": DOCUMENT.url, "ready": "complete", "fields": [asdict(FIELD)]}
        self.assertEqual(observe_form_fields(FormSession((raw,)), expected=DOCUMENT, form_id="search"), (FIELD,))
        for fields in ([asdict(FIELD) | {"value": "private"}], [asdict(FIELD)] * 2,
                       [asdict(FIELD) | {"form_id": "other"}], None):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                observe_form_fields(FormSession((raw | {"fields": fields},)), expected=DOCUMENT, form_id="search")

    def test_fill_admitted_once_and_value_not_transmitted_before_admission(self):
        session = FormSession((True, True, True))
        def admit(target):
            self.assertEqual(session.operations(), ["inspect"])
            self.assertNotIn("özel metin", repr(session.calls))
            self.assertNotIn("özel metin", target)
            return True
        self.assertIs(fill_form_field(session, expected=DOCUMENT, selected=FIELD,
                                      text="özel metin", admit=admit), True)
        self.assertEqual(session.operations(), ["inspect", "fill", "verify"])
        self.assertEqual(session.calls[-1][0], "Runtime.releaseObject")

    def test_stale_denied_and_unmatched_field_never_fill(self):
        for expected, allowed, bound, responses in ((replace(DOCUMENT, loader_id="old"), True, True, (True,)),
                                                     (DOCUMENT, False, True, (True,)),
                                                     (DOCUMENT, True, False, (True,)),
                                                     (DOCUMENT, True, True, (False,))):
            session = FormSession(responses, bound=bound)
            with self.subTest(expected=expected, allowed=allowed, bound=bound), self.assertRaises(ValueError):
                fill_form_field(session, expected=expected, selected=FIELD, text="test", admit=lambda _: allowed)
            self.assertNotIn("fill", session.operations())

    def test_uncertain_effect_never_retries(self):
        for responses in ((True, False), (True, OSError("lost")), (True, True, False)):
            session = FormSession(responses)
            self.assertIsNone(fill_form_field(session, expected=DOCUMENT, selected=FIELD, text="test", admit=lambda _: True))
            self.assertEqual(session.operations().count("fill"), 1)
            self.assertEqual(session.calls[-1][0], "Runtime.releaseObject")

    def test_unsupported_fields_and_text_rejected(self):
        for kind in ("password", "file", "hidden", "submit"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                replace(FIELD, kind=kind)
        for text in ("a\nb", "\x00", "x" * 4001, True):
            session = FormSession()
            with self.subTest(text=text), self.assertRaises(ValueError):
                fill_form_field(session, expected=DOCUMENT, selected=FIELD, text=text, admit=lambda _: True)
            self.assertEqual(session.calls, [])
