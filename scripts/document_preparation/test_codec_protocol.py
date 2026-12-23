"""Portable protocol checks; Windows process containment tested separately."""
import unittest
from jarvis.document_runtime.codec_protocol import digest, encode_response, decode_response, ProbeProtocolError


class CodecProtocolTests(unittest.TestCase):
    def setUp(self):
        self.identity = digest(b"selected source")
        self.rows = [{"location": "page:1", "text": "Türkçe belge", "kind": "text"}]

    def response(self, rows=None, limitations=None, budget=10000):
        return encode_response(self.identity, self.rows if rows is None else rows,
                               ["text_layer_only"] if limitations is None else limitations,
                               output_budget=budget)

    def decode(self, raw, **kw):
        opts = dict(source_digest=self.identity, output_budget=10000,
                    value_budget=10, character_budget=100)
        opts.update(kw)
        return decode_response(raw, **opts)

    def test_exact_turkish_round_trip(self):
        rows, limitations = self.decode(self.response())
        self.assertEqual(rows, self.rows)
        self.assertEqual(limitations, ["text_layer_only"])

    def test_wrong_source_and_duplicate_json_rejected(self):
        with self.assertRaisesRegex(ProbeProtocolError, "response_source_mismatch"):
            self.decode(self.response(), source_digest=digest(b"other"))
        with self.assertRaises(ProbeProtocolError):
            self.decode(b'{"schema":1,"schema":1}')

    def test_output_value_and_character_limits(self):
        with self.assertRaisesRegex(ProbeProtocolError, "output_budget_exceeded"):
            self.response(budget=8)
        with self.assertRaisesRegex(ProbeProtocolError, "output_budget_exceeded"):
            self.decode(self.response(), output_budget=8)
        with self.assertRaisesRegex(ProbeProtocolError, "character_budget_exceeded"):
            self.decode(self.response(), character_budget=1)
        rows = [*self.rows, {"location": "page:2", "text": "new", "kind": "text"}]
        with self.assertRaisesRegex(ProbeProtocolError, "invalid_child_response"):
            self.decode(self.response(rows), value_budget=1)

    def test_empty_duplicate_and_unknown_values_rejected(self):
        for rows in ([], self.rows * 2,
                     [{"location": "page:1", "text": "x", "kind": "invented"}]):
            with self.subTest(rows=rows):
                with self.assertRaises(ProbeProtocolError):
                    self.decode(self.response(rows))
