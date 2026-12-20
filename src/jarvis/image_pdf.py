"""Bounded PNG/JPEG to one image-only PDF, for the isolated codec child."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import zlib

from .file_documents import FileObservationError, SelectedFile

IMAGE_INPUT_MAX_BYTES = 2 * 1024 * 1024
IMAGE_PDF_MAX_BYTES = 1_000_000
IMAGE_PDF_MAX_PIXELS = 2_000_000
IMAGE_SUFFIXES = frozenset((".png", ".jpg", ".jpeg"))


@dataclass(frozen=True, slots=True)
class ImagePdf:
    source_digest: str
    width: int
    height: int
    pdf: bytes


@dataclass(frozen=True, slots=True)
class ObservedImagePdf:
    source: SelectedFile
    artifact: ImagePdf


def _stream(data, attributes=b""):
    return b"<< /Length " + str(len(data)).encode("ascii") + attributes + b" >>\nstream\n" + data + b"\nendstream"


def _write_pdf(rgb, width, height):
    compressed = zlib.compress(rgb, 6)
    content = f"q {width} 0 0 {height} 0 0 cm /Im Do Q".encode("ascii")
    dimensions = f" /Width {width} /Height {height}".encode("ascii")
    page = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}]".encode("ascii")
    objects = (b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
               page + b" /Resources << /XObject << /Im 4 0 R >> >> /Contents 5 0 R >>",
               _stream(compressed, b" /Type /XObject /Subtype /Image" + dimensions +
                       b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode"),
               _stream(content))
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, value in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode("ascii") + value + b"\nendobj\n")
    start = len(out)
    out.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        out.extend(f"{offset:010} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode("ascii"))
    if len(out) > IMAGE_PDF_MAX_BYTES:
        raise FileObservationError("image_pdf_output_budget_exceeded")
    return bytes(out)


def render_image_pdf(data, *, suffix):
    """No host paths, original metadata, transparency ambiguity or active PDF content."""
    if (type(data) is not bytes or not 1 <= len(data) <= IMAGE_INPUT_MAX_BYTES
            or suffix not in IMAGE_SUFFIXES):
        raise FileObservationError("invalid_image_pdf_input")
    expected = "PNG" if suffix == ".png" else "JPEG"
    if not data.startswith(b"\x89PNG\r\n\x1a\n" if expected == "PNG" else b"\xff\xd8\xff"):
        raise FileObservationError("image_format_mismatch")
    try:
        from PIL import Image, ImageOps
        import pypdfium2 as pdfium

        with Image.open(BytesIO(data), formats=[expected]) as source:
            if source.format != expected or getattr(source, "n_frames", 1) != 1:
                raise FileObservationError("unsupported_image_pdf_input")
            if source.width * source.height > IMAGE_PDF_MAX_PIXELS:
                raise FileObservationError("image_pdf_pixel_budget_exceeded")
            with ImageOps.exif_transpose(source) as oriented, oriented.convert("RGBA") as rgba:
                width, height = rgba.size
                with Image.new("RGB", rgba.size, "white") as white, rgba.getchannel("A") as alpha:
                    white.paste(rgba, mask=alpha)
                    pdf = _write_pdf(white.tobytes(), width, height)
        with pdfium.PdfDocument(pdf) as reopened:
            if len(reopened) != 1:
                raise FileObservationError("image_pdf_reopen_mismatch")
            with closing(reopened[0]) as page:
                if page.get_size() != (width, height):
                    raise FileObservationError("image_pdf_reopen_mismatch")
    except FileObservationError:
        raise
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        raise FileObservationError("image_pdf_conversion_failed") from error
    return ImagePdf(sha256(data).hexdigest(), width, height, pdf)
