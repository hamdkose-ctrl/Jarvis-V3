"""Bounded PNG/JPEG to one image-only PDF, for the isolated codec child."""
from dataclasses import dataclass
from hashlib import sha256
import zlib

from jarvis.file_identity import FileObservationError, SelectedFile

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


def image_pdf_from_rgba(data, width, height, rgba):
    """Flatten exactly one bounded decoded image; preserve neither EXIF nor source paths."""
    if (type(data) is not bytes or not 1 <= len(data) <= IMAGE_INPUT_MAX_BYTES
            or type(width) is not int or type(height) is not int or min(width, height) < 1
            or width * height > IMAGE_PDF_MAX_PIXELS
            or type(rgba) is not bytes or len(rgba) != 4 * width * height):
        raise FileObservationError("invalid_decoded_image")
    rgb = bytes((rgba[i + channel] * rgba[i + 3] + 255 * (255 - rgba[i + 3]) + 127) // 255
                for i in range(0, len(rgba), 4) for channel in range(3))
    return ImagePdf(sha256(data).hexdigest(), width, height, _write_pdf(rgb, width, height))
