"""15.2 PDF raster/OCR candidate, explicitly isolated from runtime dispatch.

PDFium and Pillow are optional experimental dependencies, not automatically
installed. Native rendering still requires a worker process resource boundary.
The raster digest binds OCR output to the actual rendered page, not just a name.
"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from math import ceil, isfinite

from .file_documents import DocumentRead, FileObservationError, SourceValue, SelectedFile, read_selected_bytes
from .ocr_evidence import parse_tsv


@dataclass(frozen=True, slots=True)
class PageRaster:
    source: SelectedFile
    source_digest: str
    page: int
    width: int
    height: int
    png: bytes

    @property
    def digest(self):
        return sha256(self.png).hexdigest()


def raster_pdf_page(selection, *, page, dpi, byte_budget, pixel_budget, png_budget):
    if not isinstance(selection, SelectedFile) or selection.path.suffix.casefold() != ".pdf":
        raise FileObservationError("invalid_pdf_raster_request")
    raw = read_selected_bytes(selection, byte_budget=byte_budget)
    width, height, png = render_pdf_bytes(raw, page=page, dpi=dpi, pixel_budget=pixel_budget, png_budget=png_budget)
    return PageRaster(selection, sha256(raw).hexdigest(), page, width, height, png)


def _raster_scale(width, height, dpi, pixel_budget, *, fit_for_ocr):
    if not all(isfinite(n) and n > 0 for n in (width, height)):
        raise FileObservationError("invalid_pdf_page_dimensions")
    # Only OCR can reduce DPI. Reject pages that would need to go below 96.
    minimum_dpi = 96 if fit_for_ocr else dpi
    for candidate in range(dpi, minimum_dpi - 1, -1):
        scale = candidate / 72
        if ceil(width * scale) * ceil(height * scale) <= pixel_budget:
            return scale
    raise FileObservationError("raster_pixel_budget_exceeded")


def render_pdf_bytes(raw, *, page, dpi, pixel_budget, png_budget, fit_for_ocr=False):
    """Render already verified input bytes; callers own selection and staging checks."""
    if (not isinstance(raw, bytes) or not raw
            or any(type(n) is not int or n <= 0 for n in (page, dpi, pixel_budget, png_budget))
            or not 72 <= dpi <= 600 or type(fit_for_ocr) is not bool
            or (fit_for_ocr and not 96 <= dpi <= 144)):
        raise FileObservationError("invalid_pdf_raster_request")
    try:
        import pypdfium2 as pdfium
        from PIL import Image
    except ImportError as exc:
        raise FileObservationError("candidate_raster_engine_unavailable") from exc
    try:
        with pdfium.PdfDocument(raw) as doc:
            if page > len(doc):
                raise FileObservationError("pdf_page_missing")
            selected = doc[page - 1]
            try:
                width, height = selected.get_size()
                scale = _raster_scale(width, height, dpi, pixel_budget, fit_for_ocr=fit_for_ocr)
                bitmap = selected.render(scale=scale, may_draw_forms=False)
                try:
                    image = bitmap.to_pil()
                    try:
                        w, h = image.size
                        if w <= 0 or h <= 0 or w * h > pixel_budget:
                            raise FileObservationError("raster_pixel_budget_exceeded")
                        output = BytesIO()
                        image.save(output, format="PNG")
                        png = output.getvalue()
                    finally:
                        image.close()
                finally:
                    bitmap.close()
            finally:
                selected.close()
        if len(png) > png_budget:
            raise FileObservationError("raster_output_budget_exceeded")
        with Image.open(BytesIO(png)) as reopened:
            if reopened.format != "PNG" or reopened.size != (w, h):
                raise FileObservationError("raster_reopen_mismatch")
            reopened.verify()
        return w, h, png
    except FileObservationError:
        raise
    except Exception as exc:
        raise FileObservationError("pdf_raster_failed") from exc


def bind_page_ocr(raster, tsv, *, observed_raster_digest, byte_budget, word_budget):
    """The trusted worker must report the input raster identity it actually used."""
    if not isinstance(raster, PageRaster) or raster.digest != observed_raster_digest:
        raise FileObservationError("ocr_raster_identity_mismatch")
    if (len(raster.png) < 33 or raster.png[:8] != b"\x89PNG\r\n\x1a\n"
            or raster.png[8:16] != b"\0\0\0\rIHDR"
            or int.from_bytes(raster.png[16:20], "big") != raster.width
            or int.from_bytes(raster.png[20:24], "big") != raster.height):
        raise FileObservationError("invalid_ocr_raster")
    words = parse_tsv(tsv, page=raster.page, image_width=raster.width, image_height=raster.height,
                      byte_budget=byte_budget, word_budget=word_budget)
    return DocumentRead(raster.source, raster.source_digest,
                        tuple(SourceValue(w.location, w.text, "ocr") for w in words),
                        ("ocr_estimate_not_verified_transcription", "ocr_boxes_are_raster_pixels",
                         f"ocr_only_page:{raster.page}", f"raster_sha256:{raster.digest}"))
