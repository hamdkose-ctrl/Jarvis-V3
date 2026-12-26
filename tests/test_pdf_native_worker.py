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

    def test_real_pdf_marks_first_literal_only_in_render_coordinates(self):
        try:
            import pypdfium2
        except ImportError:
            self.skipTest("Packaged PDFium unavailable")

        from jarvis.pdf_native_worker import native_response
        from jarvis.pdf_protocol import read_response

        # One decoy and two matches on distinct lines in a real PDF.
        drawing = b"BT /F1 18 Tf 20 150 Td (KIR) Tj 0 -45 Td (KAR) Tj 0 -45 Td (KIR) Tj ET"
        parts = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources "
            b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n" % len(drawing) + drawing + b"\nendstream",
        ]
        pdf, offsets = bytearray(b"%PDF-1.4\n"), []
        for i, part in enumerate(parts, 1):
            offsets.append(len(pdf))
            pdf.extend(b"%d 0 obj\n" % i + part + b"\nendobj\n")
        xref = len(pdf)
        pdf.extend(b"xref\n0 6\n0000000000 65535 f \n")
        pdf.extend(b"".join(b"%010d 00000 n \n" % number for number in offsets))
        pdf.extend(b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n%d\n%%%%EOF\n" % xref)
        for phrase in ("kır", "kir", None):
            with self.subTest(phrase=phrase):
                request, reply = io.BytesIO(), io.BytesIO()
                command = PdfCommand("render", 1, 1, phrase)
                write_request(request, command, io.BytesIO(pdf), source_size=len(pdf), max_input_bytes=2000)
                request.seek(0)
                native_response(request, reply, 2000, 200000, 40000)
                reply.seek(0)
                preview = read_response(reply, command, max_result_bytes=200000, max_pixels=40000)
                if phrase == "kır":
                    self.assertEqual(len(preview.marks), 1)
                    x0, y0, x1, y1 = preview.marks[0]
                    self.assertTrue(18 <= x0 < x1 <= 55 and 30 <= y0 < y1 <= 55, preview.marks)
                else:
                    self.assertEqual(preview.marks, ())
