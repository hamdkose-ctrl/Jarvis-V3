import unittest
import json
from hashlib import sha256
from dataclasses import asdict, replace

from jarvis.browser_observation import DocumentState, FormField, fill_form_field, observe_form_fields
from test_browser_media import MediaSession, DOCUMENT


FIELD = FormField("search", "q-id", "q", "Ara", "text", "https://example.invalid/search", "get")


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
                       [asdict(FIELD) | {"form_id": "other"}],
                       [asdict(FIELD), asdict(FIELD) | {"name": "other"}],
                       [asdict(FIELD) | {"field_id": ""}], None):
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

    def test_effect_identity_binds_field_and_exact_input_without_plaintext(self):
        targets = []
        for selected, text in ((FIELD, "özel metin"), (FIELD, "özel metin!"),
                               (replace(FIELD, field_id="replacement"), "özel metin")):
            session = FormSession((True, True, True))

            def admit(target):
                values = json.loads(target)
                self.assertEqual(values[-2], asdict(selected))
                self.assertEqual(values[-1], sha256(text.encode("utf-8")).hexdigest())
                self.assertNotIn(text, target)
                self.assertEqual(session.operations(), ["inspect"])
                self.assertNotIn(text, repr(session.calls))
                targets.append(target)
                return True

            self.assertIs(fill_form_field(session, expected=DOCUMENT, selected=selected,
                                          text=text, admit=admit), True)
        self.assertEqual(len(set(targets)), 3)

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


class SearchFormTests(unittest.TestCase):
    def test_exact_url_no_input_text_in_native_read(self):
        from jarvis.browser_observation import search_form_destination
        from urllib.parse import urlsplit, parse_qs
        session = FormSession(({"url": DOCUMENT.url, "ready": "complete",
                                "supported": True, "max_length": -1},))
        query = "İstanbul & x=1 #2"
        result = search_form_destination(session, expected=DOCUMENT, selected=FIELD, text=query)
        self.assertEqual(parse_qs(urlsplit(result).query), {"q": [query]})
        self.assertNotIn(query, repr(session.calls))

    def test_unsupported_form_rejected_before_observation(self):
        from jarvis.browser_observation import search_form_destination
        for field in (replace(FIELD, method="post"), replace(FIELD, kind="textarea"),
                      replace(FIELD, action="https://other.invalid/search"),
                      replace(FIELD, action=FIELD.action + "?private=1"), replace(FIELD, name="_charset_")):
            session = FormSession()
            with self.subTest(field=field), self.assertRaises(ValueError):
                search_form_destination(session, expected=DOCUMENT, selected=field, text="test")
            self.assertEqual(session.calls, [])

    def test_native_structure_and_utf16_limit_rejected(self):
        from jarvis.browser_observation import search_form_destination
        raw = {"url": DOCUMENT.url, "ready": "complete"}
        for state in ({}, {"supported": True, "max_length": True},
                      {"supported": True, "max_length": -2}, {"supported": True, "max_length": 1}):
            with self.subTest(state=state), self.assertRaises(ValueError):
                search_form_destination(FormSession((raw | state,)), expected=DOCUMENT,
                                        selected=FIELD, text="😀")

    def test_navigation_uses_existing_effect_boundary(self):
        from jarvis.browser_observation import navigate_search_form
        from unittest.mock import patch
        session = FormSession(({"url": DOCUMENT.url, "ready": "complete",
                                "supported": True, "max_length": -1},))
        admit = lambda _: False
        with patch("jarvis.browser_observation.navigate", return_value=None) as navigation:
            self.assertIsNone(navigate_search_form(session, expected=DOCUMENT, selected=FIELD,
                                                   text="abc", admit=admit, wait_s=0))
            navigation.assert_called_once_with(session, expected=DOCUMENT,
                                               destination=FIELD.action + "?q=abc", admit=admit, wait_s=0)
