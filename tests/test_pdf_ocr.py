"""The OCR pilot is explicit, range-bound and preserves physical PDF sources."""
import io
import json
import struct
import unittest
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

from jarvis.pdf_native_worker import text_result
from jarvis.pdf_protocol import PdfCommand, read_response


def decode(command, payload):
    body = json.dumps(payload).encode()
    return read_response(io.BytesIO(struct.pack("<I", len(body)) + body), command,
                         max_result_bytes=1024, max_pixels=0)


class PdfOcrTests(unittest.TestCase):
    def test_ocr_only_searches_selected_pages_and_marks_empty_or_unread(self):
        command = PdfCommand("ocr_find", 3, 6, "KIR")
        called = []

        def page(number):
            called.append(number)
            return {3: "KIR tarlası", 4: "", 5: None, 6: "başka"}[number]

        result = decode(command, text_result(9, command, 1024, page))
        self.assertEqual(called, [3, 4, 5, 6])
        self.assertEqual(result.matches, ((3, "KIR tarlası"),))
        self.assertEqual(result.covered_through, 6)
        self.assertEqual(result.no_text, (4,))
        self.assertEqual(result.unread, (5,))

    def test_ocr_rejects_missing_bounds_and_forged_result(self):
        with self.assertRaises(ValueError):
            PdfCommand("ocr_find", phrase="KIR")
        command = PdfCommand("ocr_find", 2, 4, "KIR")
        base = dict(pageCount=8, coveredThrough=4, matches=[[2, "KIR"]], unread=[], noText=[])
        for override in ({"matches": [[1, "KIR"]]}, {"coveredThrough": 5},
                         {"matches": [[2, "kir"]]}, {"unread": [2]}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                decode(command, base | override)

    def test_truncated_ocr_result_reports_no_claim_outside_coverage(self):
        command = PdfCommand("ocr_find", 3, 5, "KIR")
        result = text_result(9, command, 105, {3: "KIR", 4: "KIR" * 128, 5: "KIR"}.get)
        proof = decode(command, result)
        self.assertEqual(proof.covered_through, 3)
        self.assertEqual(proof.matches, ((3, "KIR"),))

    def test_package_rejects_unpaired_or_unpinned_ocr_inputs(self):
        builder = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "build_pdf_runtime.py"))
        with TemporaryDirectory() as directory:
            bad = Path(directory) / "wrong.whl"
            bad.write_bytes(b"not an approved vendor artifact")
            validate = builder["validate_ocr"]
            with self.assertRaisesRegex(ValueError, "together"):
                validate(bad, None)
            with self.assertRaisesRegex(ValueError, "Tesseract"):
                validate(bad, bad)


    def test_limits_combined_frames_and_never_needs_diagnostic_text(self):
        from threading import Event
        from jarvis.pdf_runtime import _ocr_output_limit

        with TemporaryDirectory() as directory:
            root = Path(directory)
            result, diagnostics = root / "result.bin", root / "worker.tmp"
            result.write_bytes(b"x" * 7)
            diagnostics.write_bytes(b"\xff" * 9)
            stop = Event()
            self.assertFalse(_ocr_output_limit(result, diagnostics, 16, stop))
            with self.assertRaisesRegex(OSError, "capacity"):
                _ocr_output_limit(result, diagnostics, 15, stop)
            stop.set()
            self.assertTrue(_ocr_output_limit(result, diagnostics, 15, stop))

