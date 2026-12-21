"""Conversion uses only a completely understood layout."""
import unittest
from pdf_editable_docx_codec import _page_blocks, _table_grid


def glyph(c, x, y):
    return [c, x, x + 5, y, y + 6, y]


def segment(x, y, u, v):
    return {"type": 2, "fill": 0, "stroke": True, "points": [[2, x, y, False], [0, u, v, False]]}


def fixture():
    lines = [segment(x, 100, x, 140) for x in (30, 70, 110)]
    lines += [segment(30, y, 110, y) for y in (100, 120, 140)]
    chars = [glyph("U", 34, 150), glyph("A", 34, 125), glyph("B", 74, 125),
             glyph("C", 34, 105), glyph("D", 74, 105), glyph("Z", 34, 80)]
    return {"page": 1, "rot": 0, "chars": chars, "objects": lines}


class PdfEditableGuardTests(unittest.TestCase):
    def test_paragraphs_and_tables_keep_source_order(self):
        g = (("A", "B"), ("C", "D"))
        self.assertEqual(_table_grid(fixture(), 1), g)
        self.assertEqual(_page_blocks(fixture()), (("paragraph", "U"), ("table", g), ("paragraph", "Z")))

    def test_incomplete_grid_is_not_renumbered_or_written_as_text(self):
        page = fixture()
        page["objects"][0] = segment(30, 100, 30, 119)
        for action in (_page_blocks, lambda p: _table_grid(p, 1)):
            with self.assertRaises(ValueError):
                action(page)

    def test_columns_not_combined_and_graphics_not_discarded(self):
        page = {"page": 1, "rot": 0, "chars": [glyph("A", 28, 30), glyph("B", 280, 30)], "objects": []}
        with self.assertRaises(ValueError):
            _page_blocks(page)
        page["chars"].pop()
        page["objects"].append({"type": 3})
        with self.assertRaises(ValueError):
            _page_blocks(page)

    def test_rotated_blank_and_unknown_table_are_rejected(self):
        page = fixture()
        with self.assertRaises(ValueError):
            _table_grid(page, 2)
        page["rot"] = 1
        with self.assertRaises(ValueError):
            _page_blocks(page)
        page.update(rot=0, chars=[], objects=[])
        with self.assertRaises(ValueError):
            _page_blocks(page)
