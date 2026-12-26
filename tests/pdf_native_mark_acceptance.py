"""Run this file explicitly with the pinned offline PDFium bundle on sys.path."""

import io
import unittest

from jarvis.pdf_protocol import PdfCommand, write_request


class PdfNativeMarkAcceptance(unittest.TestCase):
    def test_exact_mark_on_rendered_pixels(self):
        from jarvis.pdf_native_worker import native_response
        from jarvis.pdf_protocol import read_response

        # One decoy and two matches on distinct lines in a real PDF.
        rotation = self.rotation
        drawing = b"BT /F1 18 Tf 20 150 Td (KIR) Tj 0 -45 Td (KAR) Tj 0 -45 Td (KIR) Tj ET"
        parts = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Rotate %d /Resources " % rotation +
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
                    # PDFium may traverse matching lines in a different order after rotation.
                    if rotation == 0:
                        valid = 18 <= x0 < x1 <= 55 and 30 <= y0 < y1 <= 55
                    elif rotation == 90:
                        valid = 18 <= y0 < y1 <= 55 and (x1 <= 80 or x0 >= 145)
                    elif rotation == 180:
                        valid = 145 <= x0 < x1 <= 182 and (y1 <= 80 or y0 >= 145)
                    else:
                        valid = 145 <= y0 < y1 <= 182 and (x1 <= 55 or x0 >= 120)
                    self.assertTrue(valid, preview.marks)
                    dark = sum(preview.rgb[(y * preview.width + x) * 3] < 90
                               for x in range(x0, x1) for y in range(y0, y1))
                    self.assertGreater(dark, 15)
                else:
                    self.assertEqual(preview.marks, ())


if __name__ == "__main__":
    suite = unittest.TestSuite()
    for rotation in (0, 90, 180, 270):
        case = PdfNativeMarkAcceptance("test_exact_mark_on_rendered_pixels")
        case.rotation = rotation
        suite.addTest(case)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
