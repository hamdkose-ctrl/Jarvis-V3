import io
import unittest

from jarvis.pdf_native_worker import _PdfSlice, read_control, text_result
from jarvis.pdf_protocol import PdfCommand, write_request


class PdfNativeWorkerTests(unittest.TestCase):
    def test_wire_reads_only_declared_source_and_rejects_extra_bytes(self):
        wire = io.BytesIO()
        write_request(wire, PdfCommand("read", 1, 2), io.BytesIO(b"%PDF-"),
                      source_size=5, max_input_bytes=5)
        raw = wire.getvalue()
        command, size = read_control(io.BytesIO(raw), 5)
        self.assertEqual((command, size), (PdfCommand("read", 1, 2), 5))
        with self.assertRaises(ValueError):
            read_control(io.BytesIO(raw), 4)
        with self.assertRaises(ValueError):
            read_control(io.BytesIO(raw + b"extra"), 5)

    def test_pdfium_source_cannot_seek_into_control_header(self):
        stream = io.BytesIO(b"header%PDF-")
        stream.seek(6)
        reader = _PdfSlice(stream, 5)
        self.assertEqual(reader.read(2), b"%P")
        self.assertEqual(reader.seek(-2, 2), 3)
        self.assertEqual(reader.read(), b"F-")
        with self.assertRaises(ValueError):
            reader.seek(-1)
        with self.assertRaises(ValueError):
            reader.seek(6)

    def test_find_preserves_turkish_sources_and_unread(self):
        pages = {1: "KIR", 2: "", 3: None, 4: "kır"}
        result = text_result(4, PdfCommand("find", phrase="kır"), 512, pages.get)
        self.assertEqual(result, dict(pageCount=4, coveredThrough=4,
                                     matches=[[1, "KIR"], [4, "kır"]],
                                     unread=[3], noText=[2]))

    def test_range_reports_large_page_as_unread_without_silent_truncation(self):
        pages = {1: "x" * 500, 2: "tail"}
        result = text_result(2, PdfCommand("read", 1, 2), 128, pages.get)
        self.assertEqual(result, dict(pageCount=2, pages=[[2, "tail"]], unread=[1]))
        with self.assertRaises(ValueError):
            text_result(2, PdfCommand("read", 1, 3), 128, pages.get)

    def test_find_reports_partial_coverage_if_matching_page_wont_fit(self):
        pages = {1: "a", 2: "a" * 500, 3: "a"}
        result = text_result(3, PdfCommand("find", phrase="a"), 128, pages.get)
        self.assertEqual(result["coveredThrough"], 1)
        self.assertEqual(result["matches"], [[1, "a"]])

    def test_source_mark_uses_verified_literal_span_and_clips_to_bitmap(self):
        from types import SimpleNamespace
        from jarvis.pdf_native_worker import _source_marks

        class TextPage:
            source = "KAR KIR"

            def close(self):
                return None

            def count_chars(self):
                return len(self.source)

            def get_text_range(self, start, size, **_):
                return self.source[start:start + size]

            def count_rects(self, start, size):
                if (start, size) != (4, 3):
                    raise AssertionError(f"Wrong source span: {(start, size)}")
                return 1

            def get_rect(self, _):
                return -2, 4, 12, 13

        def to_device(page, left, top, width, height, turn, x, y, out_x, out_y):
            self.assertEqual((page, left, top, width, height, turn), (source, 0, 0, 10, 10, 0))
            out_x._obj.value = int(x)
            out_y._obj.value = height - int(y)
            return True

        source = SimpleNamespace(get_textpage=TextPage)
        raw = SimpleNamespace(FPDFText_GetCharIndexFromTextIndex=lambda text, index: index,
                              FPDF_PageToDevice=to_device)
        engine = SimpleNamespace(raw=raw)
        self.assertEqual(_source_marks(engine, source, "kır", 10, 10, 512, 128), [(0, 0, 10, 6)])
        self.assertEqual(_source_marks(engine, source, "kir", 10, 10, 512, 128), [])
        raw.FPDFText_GetCharIndexFromTextIndex = lambda text, index: index - 4
        self.assertEqual(_source_marks(engine, source, "kır", 10, 10, 512, 128), [])

    def test_numbered_clause_crosses_page_only_with_observed_consecutive_boundaries(self):
        from jarvis.pdf_native_worker import _numbered_clause

        pages = [(23, "Madde 35 – Geçki koşulları\nÖn şartlar."),
                 (24, "1600 m normal sınır. İstisnada 1,5 kat.\nMadde 36 – Sonraki konu.")]
        self.assertEqual(_numbered_clause(pages, 24, "1600 m"), (35, 23, 24))
        for sample, query in (
            (pages[1:], "1600 m"),
            ([(23, pages[0][1]), (24, pages[1][1].replace("36", "37"))], "1600 m"),
            ([(23, pages[0][1]), (24, pages[1][1] + " 1600 m")], "1600 m"),
            (pages, "eksik"),
        ):
            with self.subTest(sample=sample, query=query):
                self.assertIsNone(_numbered_clause(sample, 24, query))

    def test_heading_mark_ignores_inline_reference_and_refuses_repeated_heading(self):
        from types import SimpleNamespace
        from jarvis.pdf_native_worker import _source_marks

        class Text:
            source = "Bkz. Madde 35.\r\n  Madde 35 – Koşullar"

            def close(self):
                pass

            def count_chars(self):
                return len(self.source)

            def get_text_range(self, start, length, **kwargs):
                return self.source[start:start + length]

            def count_rects(self, start, length):
                if start != self.source.rindex("Madde 35") or length != len("Madde 35"):
                    raise AssertionError("inline reference chosen instead of heading")
                return 1

            def get_rect(self, index):
                return 10, 15, 45, 25

        def to_device(page, left, top, width, height, turn, x, y, out_x, out_y):
            out_x._obj.value = int(x)
            out_y._obj.value = height - int(y)
            return True

        text = Text()
        source = SimpleNamespace(get_textpage=lambda: text)
        raw = SimpleNamespace(FPDFText_GetCharIndexFromTextIndex=lambda t, n: n,
                              FPDF_PageToDevice=to_device)
        engine = SimpleNamespace(raw=raw)
        self.assertEqual(_source_marks(engine, source, None, 100, 100, 1000, 200, heading=35),
                         [(10, 75, 45, 85)])
        text.source += "\r\nMadde 35 – İkinci başlık"
        self.assertEqual(_source_marks(engine, source, None, 100, 100, 1000, 200, heading=35), [])
