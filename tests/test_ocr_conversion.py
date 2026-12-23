"""OCR TSV evidence and explicit text export; no real OCR engine claim."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_identity import FileObservationError, observe_folder, select_file
from jarvis.documents.structured_documents import read_document
from jarvis.file_changes import observe_after_change
from jarvis.ocr_evidence import parse_tsv, image_document
from jarvis.document_conversion import prepare_text_export

HEADER = b"level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


class OCRConversionTests(unittest.TestCase):
    def parse(self, rows, **overrides):
        kwargs = dict(page=1, image_width=300, image_height=200,
                      byte_budget=5000, word_budget=20)
        kwargs.update(overrides)
        return parse_tsv(HEADER + rows, **kwargs)

    def test_ocr_word_coordinates_and_confidence(self):
        rows = "5\t1\t1\t1\t1\t1\t10\t20\t80\t30\t91.25\tTürkçe\n".encode()
        words = self.parse(rows)
        self.assertEqual(words[0].text, "Türkçe")
        self.assertEqual(words[0].location, "page:1:ocr:block:1:paragraph:1:line:1:word:1:box:10,20,80,30")
        with TemporaryDirectory() as folder:
            image = Path(folder).resolve() / "fixture.png"
            image.write_bytes(b"controlled fixture bytes")
            doc = image_document(select_file(image), image.read_bytes(), words)
            self.assertEqual(doc.values[0].text, "Türkçe")
            self.assertIn("ocr_estimate_not_verified_transcription", doc.limitations)

    def test_ocr_invalid_empty_and_duplicate_results_rejected(self):
        good = b"5\t1\t1\t1\t1\t1\t10\t20\t80\t30\t91\tWord\n"
        for rows, reason in ((b"", "ocr_no_text"),
                             (good + good, "duplicate_ocr_word"),
                             (good.replace(b"\t91\t", b"\tNaN\t"), "invalid_ocr_confidence"),
                             (good.replace(b"\t80\t", b"\t800\t"), "invalid_ocr_coordinates")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(FileObservationError, reason):
                    self.parse(rows)
        with self.assertRaisesRegex(FileObservationError, "ocr_output_budget_exceeded"):
            self.parse(good, byte_budget=1)

    def test_text_export_reopens_and_never_overwrites(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / "source.csv"
            raw = 'ad,değer\n"iki\nsatır",12\n'.encode()
            source.write_bytes(raw)
            doc = read_document(select_file(source), byte_budget=1000)
            target = observe_folder(root)
            change, export = prepare_text_export(doc, target, "export.txt", byte_budget=10000)
            with change.output_path.open("xb") as stream:
                stream.write(export.data)
            observation = observe_after_change(change, byte_budget=10000)
            self.assertEqual(observation.output.digest, change.digest)
            lines = change.output_path.read_text(encoding="utf-8").splitlines()
            self.assertIn("text_export_does_not_preserve_layout", lines[1])
            self.assertEqual(json.loads(lines[4])["text"], "iki\nsatır")
            self.assertEqual(source.read_bytes(), raw)
            with self.assertRaisesRegex(FileObservationError, "destination_exists"):
                prepare_text_export(doc, target, "export.txt", byte_budget=10000)
            with self.assertRaisesRegex(FileObservationError, "budget_exceeded"):
                prepare_text_export(doc, target, "other.txt", byte_budget=1)
