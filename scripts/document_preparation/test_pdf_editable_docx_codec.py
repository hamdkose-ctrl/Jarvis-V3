"""Fast guard tests; the actual parser and writer are tested in the offline guest."""

import unittest
from unittest.mock import Mock

from pdf_editable_docx_codec import _page_blocks


def glyph(text, x):
    return {"text": text, "upright": True, "x0": x, "x1": x+8, "size": 10}


class PdfEditableGuardTests(unittest.TestCase):
    def setUp(self):
        self.page = Mock(images=[], rotation=0, curves=[], edges=[])
        self.page.find_tables.return_value = []
        self.page.chars = [glyph("A", 28), glyph("B", 40)]
        self.page.filter.return_value.extract_text_lines.return_value = [
            {"text":"AB","top":12,"x0":28,"chars":self.page.chars}
        ]

    def test_missing_native_character_is_not_a_partial_success(self):
        self.page.filter.return_value.extract_text_lines.return_value[0]["text"] = "A"
        with self.assertRaisesRegex(ValueError, "source text could not be fully represented"):
            _page_blocks(self.page)

    def test_text_columns_are_not_combined_as_one_sentence(self):
        self.page.chars[1]["x0"] = 280
        with self.assertRaisesRegex(ValueError, "ambiguous columns"):
            _page_blocks(self.page)

    def test_standalone_diagram_is_not_silently_discarded(self):
        self.page.edges = [{"x0":20,"x1":40,"top":80,"bottom":90}]
        with self.assertRaisesRegex(ValueError, "unrepresented graphics"):
            _page_blocks(self.page)

    def test_plain_paragraph_remains_editable_content(self):
        self.assertEqual(_page_blocks(self.page), (("paragraph", "AB"),))

