"""Real files through the Windows one-process Job Object, no AppContainer claim."""
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from jarvis.document_runtime.codec_protocol import ProbeProtocolError
from probe_codec import probe, probe_raster
from jarvis.file_documents import FileObservationError, select_file
from jarvis.structured_documents import StructuredLimits


@unittest.skipUnless(sys.platform == "win32", "Windows Job Object")
class CodecProcessTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.options = dict(limits=StructuredLimits(4_000_000, 256, 80, 8192, 10),
                            input_budget=1_000_000, output_budget=64_000,
                            memory_bytes=512 * 1024 * 1024, timeout_ms=12000)

    def check_result(self, path, expected):
        raw = path.read_bytes()
        result = probe(path, **self.options)
        self.assertEqual(result["source_sha256"], sha256(raw).hexdigest())
        self.assertEqual([(row["location"], row["text"], row["kind"]) for row in result["values"]], expected)
        self.assertEqual(path.read_bytes(), raw)

    def test_docx_and_workbook_provenance_in_child(self):
        docx = self.root / "fixture.docx"
        doc = Document()
        doc.add_paragraph("T\u00fcrk\u00e7e sat\u0131r")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "De\u011fer"
        doc.save(docx)
        self.check_result(docx, [("body:block:1:paragraph", "T\u00fcrk\u00e7e sat\u0131r", "text"),
                                ("body:block:2:row:1:column:1", "De\u011fer", "text")])
        xlsx = self.root / "fixture.xlsx"
        book = Workbook()
        book.active.title = "Sat\u0131\u015f"
        book.active["B3"] = 42
        book.active["C3"] = "=B3*2"
        book.save(xlsx)
        book.close()
        self.check_result(xlsx, [("sheet:1:Sat\u0131\u015f:B3", "42", "number"),
                                ("sheet:1:Sat\u0131\u015f:C3:formula", "=B3*2", "formula")])


    def test_compare_real_workbooks_and_reopen_native_report(self):
        import json

        from jarvis.document_analysis import compare_keyed_tables
        from jarvis.document_report import prepare_report_output, report_output_matches
        from jarvis.file_changes import observe_folder
        from jarvis.file_documents import DocumentRead, ReadFailure, SourceValue
        from jarvis.windows_file_effects import execute_candidate

        files = (self.root / "first.xlsx", self.root / "second.xlsx")
        for path, rows in zip(files, ((("KEY", "TOTAL"), ("BOOK", 10), ("CARD", 30)),
                                      (("TOTAL", "KEY"), (20, "BOOK"), (30, "CARD"))), strict=True):
            book = Workbook()
            book.active.title = "Ignored"
            book.active.append(("KEY", "TOTAL"))
            book.active.append(("BOOK", 99))
            chosen = book.create_sheet("Sales")
            for row in rows:
                chosen.append(row)
            book.save(path)
            book.close()
        original = tuple(path.read_bytes() for path in files)
        damaged = self.root / "damaged.xlsx"
        damaged.write_bytes(b"not an xlsx file")
        reads = []
        for path in (*files, damaged):
            selected = select_file(path)
            if path == damaged:
                with self.assertRaises(ProbeProtocolError):
                    probe(path, **self.options)
                reads.append(ReadFailure(selected, "unreadable_workbook"))
                continue
            result = probe(path, **self.options)
            reads.append(DocumentRead(selected, result["source_sha256"],
                                      tuple(SourceValue(**row) for row in result["values"]),
                                      tuple(result["limitations"])))
        report = compare_keyed_tables(tuple(reads), key_column="KEY", value_column="TOTAL", sheet_name="Sales")
        self.assertFalse(report.complete)
        self.assertEqual([conflict.key for conflict in report.conflicts], ["BOOK"])
        self.assertEqual([(r.value.value.location, r.value.value.text) for r in report.conflicts[0].rows],
                         [("sheet:2:Sales:B2", "10"), ("sheet:2:Sales:A2", "20")])
        self.assertTrue(any(problem.source.path == damaged for problem in report.problems))
        output = self.root / "comparison.json"
        change, payload = prepare_report_output(report, observe_folder(self.root), output.name, byte_budget=65536)
        observed = execute_candidate(change, data=payload.data, byte_budget=65536, fence=lambda actual: actual == change)
        self.assertTrue(report_output_matches(observed, payload))
        self.assertEqual(output.read_bytes(), payload.data)
        with self.assertRaises(FileObservationError):
            execute_candidate(change, data=payload.data, byte_budget=65536, fence=lambda actual: actual == change)
        self.assertEqual(output.read_bytes(), payload.data)
        self.assertFalse(json.loads(output.read_bytes())["complete"])
        self.assertEqual(tuple(path.read_bytes() for path in files), original)

    def test_pdf_page_and_raster_in_child(self):
        path = self.root / "fixture.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=144, height=72)
        page = writer.add_blank_page(width=144, height=72)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 45 Td (Page two) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.write(path)
        self.check_result(path, [("page:2", "Page two", "text")])
        result = probe_raster(select_file(path), page=2, dpi=144, input_budget=1_000_000,
                              pixel_budget=1_000_000, png_budget=1_000_000,
                              memory_bytes=self.options["memory_bytes"], timeout_ms=self.options["timeout_ms"])
        self.assertEqual((result.page, result.width, result.height), (2, 288, 144))
        self.assertEqual(result.source_digest, sha256(path.read_bytes()).hexdigest())

    def test_invalid_document_and_budget_do_not_return_values(self):
        path = self.root / "fixture.pdf"
        path.write_bytes(b"not a PDF")
        with self.assertRaisesRegex(ProbeProtocolError, "codec_child_failed"):
            probe(path, **self.options)
        with self.assertRaises(FileObservationError):
            probe(path, **(self.options | dict(input_budget=1)))
