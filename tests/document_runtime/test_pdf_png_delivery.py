"""Selected-page PNG delivery uses the existing source-bound create path."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.document_conversion import prepare_pdf_png_export
from jarvis.file_identity import FileObservationError, select_file
from jarvis.documents.pdf_raster import PageRaster


class PdfPngDeliveryTests(unittest.TestCase):
    def test_prepare_keeps_exact_page_and_new_output(self):
        with TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            source=root/"source.pdf"
            source.write_bytes(b"synthetic raster source")
            dest=root/"page-2.png"
            png=(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                 + (20).to_bytes(4,"big")+(10).to_bytes(4,"big")+b"\x08\x02\x00\x00\x00\x00\x00\x00\x00")
            current=PageRaster(select_file(source),sha256(source.read_bytes()).hexdigest(),2,20,10,png)
            ready=prepare_pdf_png_export(current,dest,page=2)
            self.assertEqual((ready.change.output_path,ready.data),(dest,png))
            self.assertFalse(dest.exists())
            with self.assertRaises(FileObservationError):
                prepare_pdf_png_export(current,dest,page=1)
            with self.assertRaises(FileObservationError):
                prepare_pdf_png_export(current,root/"page-2.jpg",page=2)
            invalid=PageRaster(current.source,current.source_digest,2,20,11,png)
            with self.assertRaises(FileObservationError):
                prepare_pdf_png_export(invalid,dest,page=2)

    def test_png_selector_does_not_render_before_destination_is_bound(self):
        from unittest.mock import Mock
        from jarvis.document_conversion import export_suffix, select_pdf_png, bind_export_destination
        with TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            source=root/"test.pdf"
            source.write_bytes(b"fixture")
            raster=Mock()
            selected=select_pdf_png(source,2,render=raster)
            self.assertEqual(export_suffix(selected), ".png")
            binding=bind_export_destination(selected,root/"output.png")
            self.assertIs(binding.source,selected)
            raster.assert_not_called()
            for page in (False,0,101):
                with self.assertRaises(FileObservationError):
                    select_pdf_png(source,page,render=raster)
            raster.assert_not_called()
