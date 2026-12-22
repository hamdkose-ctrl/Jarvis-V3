"""Developer tests for the explicit, isolated ready Word reader."""
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from codec_protocol import digest, encode_response
from docling_word_fixture import read_word
from jarvis.file_documents import FileObservationError


def fixture_bytes():
    output = BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("word/document.xml", "<doc>fixture</doc>")
    return output.getvalue()


class DoclingWordTests(TestCase):
    def test_exact_source_reuses_bounded_appcontainer_and_has_no_fallback(self):
        raw = fixture_bytes()
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            def run(exe, args, **options):
                self.assertEqual(exe, root / "py" / "python.exe")
                self.assertEqual(args[-1], str(len(raw)))
                self.assertEqual(options["appcontainer_profile"], "Jarvis.Readers.Fixture")
                self.assertTrue(options["fresh_environment"])
                self.assertEqual((root / "input.bin").read_bytes(), raw)
                rows = [{"location": "body:block:1:text", "text": "Section heading", "kind": "text"},
                        {"location": "body:block:2:text", "text": "Su yalıtımı 15 cm", "kind": "text"}]
                (root / "docling.json").write_bytes(encode_response(digest(raw), rows, [], output_budget=16384))
                return 0

            with (patch("docling_word_fixture.staging_directory", return_value=nullcontext(root)),
                  patch("docling_word_fixture.run_job", side_effect=run) as invoked):
                rows, flags = read_word(root, raw)
                self.assertEqual([row["location"] for row in rows], ["body:block:1:text", "body:block:2:text"])
                self.assertEqual(rows[1]["text"], "Su yal\u0131t\u0131m\u0131 15 cm")
                self.assertEqual(flags, [])
                invoked.assert_called_once()
                invoked.side_effect = None
                invoked.return_value = 4
                with self.assertRaisesRegex(FileObservationError, "docling_word_failed"):
                    read_word(root, raw)
