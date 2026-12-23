"""Do not expand animated or oversized PNG; preserve opaque and clear pixels."""
from struct import pack
from unittest import TestCase

from jarvis.file_identity import FileObservationError
from jarvis.documents.image_pdf import image_pdf_from_rgba
from jarvis.document_runtime.image_pdf_component import validate_image_input

PNG = b"\x89PNG\r\n\x1a\n"


def png(width, height, animation=False):
    def chunk(tag, body):
        return pack(">I", len(body)) + tag + body + b"\0" * 4
    return PNG + chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + (
        chunk(b"acTL", b"\0" * 8) if animation else b""
    ) + chunk(b"IEND", b"")


class ImagePdfTests(TestCase):
    def test_image_guard(self):
        self.assertEqual(validate_image_input(png(2, 1), ".png"), (2, 1))
        for data, suffix in ((png(2000, 1001), ".png"), (png(2, 1, True), ".png"),
                             (png(2, 1)[:-3], ".png"), (png(2, 1), ".jpg"),
                             (b"not an image", ".png")):
            with self.subTest(suffix=suffix), self.assertRaises(FileObservationError):
                validate_image_input(data, suffix)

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
