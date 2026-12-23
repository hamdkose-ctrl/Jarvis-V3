"""Document exports use the native create/reopen boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest

from jarvis.document_conversion import (prepare_selected_export, reopen_selected_export,
                                        save_selected_export)
from jarvis.file_documents import LocalStructuredPreview, SourceValue, select_text_preview
from jarvis.file_identity import FileObservationError


@unittest.skipUnless(sys.platform == "win32", "native Windows file effects")
class ExportDeliveryTests(unittest.TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name).resolve()

    def structured(self):
        path=self.root/"source.pdf"
        path.write_bytes(b"fixture reader input")
        adapter=LocalStructuredPreview(lambda suffix,data:(SourceValue("page:2","Selected page"),))
        return path,adapter.select(path)

    def test_native_text_export_keeps_source_and_reopens_exact_file(self):
        original,selected=self.structured()
        target=self.root/"converted.txt"
        binding=prepare_selected_export(selected,target)
        with self.assertRaises(FileObservationError):
            save_selected_export(binding,admit=lambda _:False)
        self.assertFalse(target.exists())
        result=save_selected_export(binding,admit=lambda path:path==str(target))
        data=reopen_selected_export(result)
        self.assertEqual(data,target.read_bytes())
        self.assertEqual(json.loads(data.decode().splitlines()[2]),
                         {"location":"page:2","text":"Selected page"})
        self.assertEqual(original.read_bytes(),b"fixture reader input")
        with self.assertRaises(FileObservationError):
            save_selected_export(binding,admit=lambda _:True)
        target.write_bytes(b"changed")
        with self.assertRaises(FileObservationError):
            reopen_selected_export(result)

    def test_source_replacement_blocks_write(self):
        original,selected=self.structured()
        target=self.root/"converted.txt"
        binding=prepare_selected_export(selected,target)
        replacement=self.root/"replacement.pdf"
        replacement.write_bytes(original.read_bytes())
        replacement.replace(original)
        with self.assertRaises(FileObservationError):
            save_selected_export(binding,admit=lambda _:True)
        self.assertFalse(target.exists())

    def test_csv_native_xlsx_export_preserves_literal_cells(self):
        try:
            from openpyxl import load_workbook
        except ImportError:
            self.skipTest("developer workbook codec is optional")
        path=self.root/"source.csv"
        raw=b'Name,Value\n0012,=1+1\n'
        path.write_bytes(raw)
        target=self.root/"converted.xlsx"
        binding=prepare_selected_export(select_text_preview(path),target)
        saved=save_selected_export(binding,admit=lambda chosen:chosen==str(target))
        self.assertEqual(reopen_selected_export(saved),target.read_bytes())
        book=load_workbook(target,keep_links=False,data_only=False)
        try:
            self.assertEqual(book.active["A2"].value,"0012")
            self.assertEqual((book.active["B2"].value,book.active["B2"].data_type),("=1+1","s"))
        finally:
            book.close()
        self.assertEqual(path.read_bytes(),raw)

    def test_semicolon_csv_preserves_decimal_comma_and_exact_cells(self):
        try:
            from openpyxl import load_workbook
        except ImportError:
            self.skipTest("developer workbook codec is optional")
        raw = 'Ad;Miktar;Not\r\n0012;12,50;"a;b"\r\n'.encode("utf-8-sig")
        source = self.root / "source.csv"
        source.write_bytes(raw)
        target = self.root / "report.xlsx"
        chosen = prepare_selected_export(select_text_preview(source), target)
        saved = save_selected_export(chosen, admit=lambda path: path == str(target))
        self.assertEqual(reopen_selected_export(saved), target.read_bytes())
        book = load_workbook(target, keep_links=False)
        try:
            self.assertEqual(list(book["CSV"].values), [("Ad", "Miktar", "Not"), ("0012", "12,50", "a;b")])
        finally:
            book.close()
        self.assertEqual(source.read_bytes(), raw)

    def test_ambiguous_csv_dialects_never_write_a_workbook(self):
        source = self.root / "ambiguous.csv"
        raw = b"a,b;c\nd,e;f\n"
        source.write_bytes(raw)
        target = self.root / "report.xlsx"
        with self.assertRaisesRegex(FileObservationError, "ambiguous_csv_delimiter"):
            chosen = prepare_selected_export(select_text_preview(source), target)
            save_selected_export(chosen, admit=lambda _path: True)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(), raw)

    def test_mixed_irregular_csv_never_guesses_a_delimiter_or_writes(self):
        source = self.root / "mixed.csv"
        raw = b"Ad, Aciklama;Miktar\nA;12,50;fazla\nB;13\n"
        source.write_bytes(raw)
        target = self.root / "report.xlsx"
        with self.assertRaisesRegex(FileObservationError, "ambiguous_csv_delimiter"):
            chosen = prepare_selected_export(select_text_preview(source), target)
            save_selected_export(chosen, admit=lambda _path: True)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(), raw)

    def test_regular_comma_csv_keeps_literal_semicolon_in_header(self):
        source = self.root / "comma.csv"
        source.write_bytes(b"Name;internal,Value\nA,12\nB,13\n")
        from jarvis.documents.structured_documents import read_document
        values = read_document(select_text_preview(source), byte_budget=1024).values
        self.assertEqual([value.text for value in values],
                         ["Name;internal", "Value", "A", "12", "B", "13"])

    def test_structured_preview_rejects_selection_replaced_during_read(self):
        path=self.root/"selected.pdf"
        raw=b"fixture page bytes"
        path.write_bytes(raw)
        def decode(_suffix, observed):
            self.assertEqual(observed, raw)
            replacement=self.root/"another.pdf"
            replacement.write_bytes(raw)
            replacement.replace(path)
            return (SourceValue("page:1","Old preview"),)

        picked=LocalStructuredPreview(decode).select(path)
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            picked.read()

    def test_read_last_export_shows_verified_txt_content(self):
        _,selected=self.structured()
        path=self.root/"converted.txt"
        saved=save_selected_export(prepare_selected_export(selected,path),admit=lambda _:True)
        from jarvis.document_conversion import read_saved_document_export
        preview=read_saved_document_export(saved)
        self.assertIn("Selected page",preview)
        self.assertIn("page:2",preview)
        self.assertNotIn(str(self.root),preview)
