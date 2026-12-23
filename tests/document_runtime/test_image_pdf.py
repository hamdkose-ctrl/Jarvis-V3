"""Do not expand animated or oversized PNG; preserve opaque and clear pixels."""
from unittest import TestCase

from jarvis.file_identity import FileObservationError
from jarvis.documents.image_pdf import image_pdf_from_rgba


class ImagePdfTests(TestCase):
    def test_pure_writer_composites_alpha_and_binds_source(self):
        import zlib
        from hashlib import sha256
        artifact = image_pdf_from_rgba(b"source", 2, 1, bytes((9, 20, 30, 0, 19, 70, 150, 255)))
        self.assertEqual(artifact.source_digest, sha256(b"source").hexdigest())
        self.assertIn(b"/MediaBox [0 0 2 1]", artifact.pdf)
        self.assertIn(zlib.compress(bytes((255, 255, 255, 19, 70, 150)), 6), artifact.pdf)
        with self.assertRaises(FileObservationError):
            image_pdf_from_rgba(b"source", 1, 1, b"abc")

    def test_image_selection_defers_conversion_until_destination_is_bound(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from jarvis.document_conversion import bind_export_destination, export_suffix, select_image_pdf
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "picture.png"
            source.write_bytes(b"synthetic deferred fixture")
            convert = Mock()
            choice = select_image_pdf(source, convert=convert)
            self.assertEqual(export_suffix(choice), ".pdf")
            self.assertIs(bind_export_destination(choice, root / "picture.pdf").source, choice)
            with self.assertRaises(FileObservationError):
                bind_export_destination(choice, root / "wrong.png")
            convert.assert_not_called()
