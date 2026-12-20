"""Developer acceptance for bounded image-to-PDF conversion."""
from contextlib import closing
from io import BytesIO
import unittest

from jarvis.file_documents import FileObservationError
from jarvis.image_pdf import render_image_pdf


class ImagePdfTests(unittest.TestCase):
    def test_wrong_magic_and_format_are_rejected(self):
        for suffix in (".gif", ".png", ".jpg"):
            with self.subTest(suffix=suffix), self.assertRaises(FileObservationError):
                render_image_pdf(b"not an image", suffix=suffix)

    def test_transparency_orientation_and_pixel_budget(self):
        try:
            from PIL import Image
            import pypdfium2
        except ImportError:
            self.skipTest("explicit native image and PDF codecs required")
        image=Image.new("RGBA",(40,20),(0,0,0,0))
        buffer=BytesIO()
        image.save(buffer,format="PNG")
        data=buffer.getvalue()
        result=render_image_pdf(data,suffix=".png")
        self.assertEqual((result.width,result.height),(40,20))
        with pypdfium2.PdfDocument(result.pdf) as doc:
            self.assertEqual(len(doc),1)
            with closing(doc[0]) as page:
                with closing(page.render(scale=1)) as bitmap:
                    self.assertEqual(bitmap.to_pil().getpixel((10,10))[:3],(255,255,255))
        jpeg=Image.new("RGB",(60,35),(0,200,0)); exp=BytesIO()
        exif=jpeg.getexif(); exif[274]=6
        jpeg.save(exp,format="JPEG",exif=exif)
        rotated=render_image_pdf(exp.getvalue(),suffix=".jpg")
        self.assertEqual((rotated.width,rotated.height),(35,60))
        with self.assertRaises(FileObservationError):
            render_image_pdf(exp.getvalue(),suffix=".png")
