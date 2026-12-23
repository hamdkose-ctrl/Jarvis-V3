import unittest
import json
from hashlib import sha256
from dataclasses import asdict, replace

from jarvis.web.browser_observation import DocumentState, FormField, fill_form_field, observe_form_fields


DOCUMENT = DocumentState("frame", "loader", "https://example.invalid/form", "complete")
FIELD = FormField("search", "q-id", "q", "Ara", "text", "https://example.invalid/search", "get")


class FormSession:
    def __init__(self, responses=(), *, bound=True):
        self.responses = iter(responses)
        self.bound = bound
        self.calls = []

    def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "frame", "loaderId": "loader", "url": DOCUMENT.url}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            value = ({"value": next(self.responses)} if params["returnByValue"]
                     else {"objectId": "object-1"} if self.bound else {"value": None})
            return {"result": value}
        if method == "Runtime.callFunctionOn":
            response = next(self.responses)
            if isinstance(response, Exception):
                raise response
            return {"result": {"value": response}}
        if method == "Runtime.releaseObject":
            return {}
        raise AssertionError(method)

    def operations(self):
        return [params["arguments"][0]["value"] for method, params in self.calls
                if method == "Runtime.callFunctionOn"]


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
