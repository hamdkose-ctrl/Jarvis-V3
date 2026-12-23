"""Acceptance of bounded, opt-in selected-PDF search on generated fixtures."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jarvis.file_documents import FileObservationError
from jarvis.document_runtime import wasm_preview_session as preview

NODE = os.environ.get("JARVIS_FIXTURE_NODE")
ASSETS = os.environ.get("JARVIS_FIXTURE_ASSETS")


def make_pdf(path, lines, *, padding=70000):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
    })
    for text in lines:
        page = writer.add_blank_page(595, 842)
        if text is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
        })
        stream = DecodedStreamObject()
        rows = text.split("\n")
        commands = " Tj 0 -16 Td ".join(f"({row})" for row in rows)
        stream.set_data(("BT /F1 12 Tf 20 700 Td " + commands + " Tj ET").encode("cp1252"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": "A" * padding})
    with path.open("wb") as output:
        writer.write(output)
    from pypdf import PdfReader
    readback = PdfReader(path)
    for i, expected in enumerate(lines):
        assert readback.pages[i].extract_text() == (expected or "")


@unittest.skipUnless(os.name == "nt" and NODE and ASSETS, "verified Windows fixture assets required")
class SelectedPdfSearchTests(unittest.TestCase):
    def search(self, selection, query):
        return preview.search_pdf_fixture(NODE, ASSETS, selection, query)

    def test_large_pdf_returns_exact_page_and_excerpt_and_marks_unreadable_text(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "spec.pdf"
            make_pdf(path, ["General conditions", "4.2 Pressure test: hold for 30 minutes.", None,
                            "5.1 Ölçüm belgesi"])
            self.assertGreater(path.stat().st_size, 65536)
            before = path.read_bytes()
            selection = preview.observe_read_candidate(path)
            result = self.search(selection, "pREssure TEST")
            self.assertEqual([(m.location, m.text) for m in result.matches],
                             [("page:2", "4.2 Pressure test: hold for 30 minutes.")])
            self.assertEqual((result.page_count, result.unsearched_pages, result.more_matches), (4, 1, False))
            translated_case = self.search(selection, "ÖLÇÜM")
            self.assertEqual([(m.location, m.text) for m in translated_case.matches],
                             [("page:4", "5.1 Ölçüm belgesi")])
            no_match = self.search(selection, "no such clause")
            self.assertEqual((no_match.matches, no_match.unsearched_pages), ((), 1))
            self.assertEqual(path.read_bytes(), before)

    def test_phrase_wraps_on_same_page_but_never_crosses_to_next_page(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "wrapped-spec.pdf"
            make_pdf(path, ["Pressure", "test log", "4.2 Pressure\n   test: hold for 30 minutes."])
            result = self.search(preview.observe_read_candidate(path), "pressure test")
            self.assertEqual([(m.location, m.text) for m in result.matches],
                             [("page:3", "4.2 Pressure test: hold for 30 minutes.")])
            self.assertEqual(result.unsearched_pages, 0)

    def test_multiple_clauses_on_one_page_are_not_silently_unique(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "ambiguous.pdf"
            for text in ("Pressure test 15 cm.\\nPressure test 20 cm.",
                         "Pressure test 15 cm. Pressure test 20 cm.",
                         "Pressure\\ntest 15 cm.\\nPressure\\ntest 20 cm."):
                with self.subTest(text=text):
                    make_pdf(path, [text.replace("\\n", "\n")])
                    result = self.search(preview.observe_read_candidate(path), "pressure test")
                    self.assertEqual(len(result.matches), 1)
                    self.assertTrue(result.more_matches)
            make_pdf(path, ["Pressure\ntest 15 cm."])
            result = self.search(preview.observe_read_candidate(path), "pressure test")
            self.assertEqual(len(result.matches), 1)
            self.assertFalse(result.more_matches)

    def test_existing_single_page_preview_still_works_with_real_pdf(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "small.pdf"
            make_pdf(path, ["First page", "Only page two"], padding=1)
            reader = preview.synthetic_preview(NODE, ASSETS, pdf_page=2,
                                               xlsx_sheet="Sheet", xlsx_range=(1, 1, 1, 1))
            self.assertEqual(reader.select(path).read(), "page:2: Only page two")

    def test_same_byte_replacement_after_child_read_is_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "spec.pdf"
            make_pdf(path, ["Pressure test"])
            selection = preview.observe_read_candidate(path)
            original = preview.run_job

            def replace_after_read(*args, **kwargs):
                code = original(*args, **kwargs)
                if code == 0:
                    replacement = root / "new.pdf"
                    replacement.write_bytes(path.read_bytes())
                    replacement.replace(path)
                return code

            with patch.object(preview, "run_job", side_effect=replace_after_read):
                with self.assertRaisesRegex(FileObservationError, "selection_changed"):
                    self.search(selection, "Pressure test")

    def test_selected_spec_reports_scanned_page_and_never_searches_neighbor(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "spec.pdf"
            make_pdf(target, ["General conditions", None, "7.4 Acceptance: pressure test log."])
            writer = PdfWriter(clone_from=target)
            image = DecodedStreamObject()
            image.update({
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(2),
                NameObject("/Height"): NumberObject(2),
                NameObject("/ColorSpace"): NameObject("/DeviceGray"),
                NameObject("/BitsPerComponent"): NumberObject(8),
            })
            image.set_data(bytes((0, 255, 255, 0)))
            page = writer.pages[1]
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({NameObject("/Scan"): writer._add_object(image)}),
            })
            contents = DecodedStreamObject()
            contents.set_data(b"q 200 0 0 200 40 40 cm /Scan Do Q")
            page[NameObject("/Contents")] = writer._add_object(contents)
            writer.write(target)
            writer.close()
            neighbor = root / "related-spec.pdf"
            make_pdf(neighbor, ["8.1 Calibration log."])

            before = {file: file.read_bytes() for file in (target, neighbor)}
            selection = preview.observe_read_candidate(target)
            match = self.search(selection, "pressure test log")
            self.assertEqual([(row.location, row.text) for row in match.matches],
                             [("page:3", "7.4 Acceptance: pressure test log.")])
            absent = self.search(selection, "calibration log")
            self.assertEqual((absent.matches, absent.page_count, absent.unsearched_pages), ((), 3, 1))
            self.assertEqual({file: file.read_bytes() for file in before}, before)

    def test_page_budget_never_turns_unsearched_tail_into_no_match(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "sartname.pdf"
            other = root / "sartname-eski.pdf"
            pages = ["Teknik belge", "Belge dizini"] + ["Genel notlar"] * 62
            pages[7] = "2.1 Depolama: Ge\u00e7ici koruyucu \u00f6rt\u00fc kullan."
            quote = "7.3 Su ge\u00e7irmez membran duvar dibinde 15 cm y\u00fckseltilir."
            pages[63] = quote
            make_pdf(path, pages)
            make_pdf(other, [quote.replace("15 cm", "5 cm")])
            before = (path.read_bytes(), other.read_bytes())
            selection = preview.observe_read_candidate(path)
            result = self.search(selection, "7.3")
            self.assertEqual([(row.location, row.text) for row in result.matches],
                             [("page:64", quote)])
            self.assertEqual((result.page_count, result.unsearched_pages, result.more_matches),
                             (64, 0, False))
            other_quote = self.search(selection, "dibinde 5 cm")
            self.assertEqual(other_quote.matches, ())
            self.assertEqual((path.read_bytes(), other.read_bytes()), before)

            make_pdf(path, [*pages, "Ek A: membran kontrol tutanagi."])
            with self.assertRaisesRegex(FileObservationError, "preview_child_failed"):
                self.search(preview.observe_read_candidate(path), "7.3")

    def test_rejects_corrupt_pdf_and_caps_match_count(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "spec.pdf"
            path.write_bytes(b"not a PDF")
            with self.assertRaisesRegex(FileObservationError, "preview_child_failed"):
                self.search(preview.observe_read_candidate(path), "Pressure test")
            make_pdf(path, ["Pressure test"] * 14)
            result = self.search(preview.observe_read_candidate(path), "pressure test")
            self.assertEqual(len(result.matches), 12)
            self.assertEqual(result.page_count, 14)
            self.assertTrue(result.more_matches)
