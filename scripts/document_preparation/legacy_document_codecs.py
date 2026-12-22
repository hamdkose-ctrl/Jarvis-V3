"""Developer-only native reader experiments; not part of the Sandbox product package."""
from hashlib import sha256
from io import BytesIO
from math import ceil, isfinite

from jarvis.file_documents import FileObservationError, SelectedFile, SourceValue, read_selected_bytes
from jarvis.pdf_raster import PageRaster
from jarvis.structured_documents import StructuredLimits, _office_preflight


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


def decode_legacy_document(raw, suffix, limits):
    if not isinstance(limits, StructuredLimits):
        raise FileObservationError("structured_limits_required")
    values, limitations = [], []
    chars = 0

    def emit(location, text, kind="text"):
        nonlocal chars
        chars += len(text)
        if len(values) >= limits.values or chars > limits.characters:
            raise FileObservationError("output_budget_exceeded")
        values.append(SourceValue(location, text, kind))

    try:
        if suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(raw), strict=True)
            if reader.is_encrypted:
                raise FileObservationError("encrypted_document")
            if len(reader.pages) > limits.pages:
                raise FileObservationError("page_budget_exceeded")
            for number, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                if text.strip():
                    emit(f"page:{number}", text)
                else:
                    limitations.append(f"page:{number}:no_extracted_text_ocr_or_blank")
            if not values:
                raise FileObservationError("no_extracted_text_ocr_or_blank")
            limitations.append("pdf_text_layer_only_visual_content_not_verified")
        elif suffix == ".docx":
            _office_preflight(raw, limits)
            from docx import Document
            from docx.text.paragraph import Paragraph
            doc = Document(BytesIO(raw))
            for number, block in enumerate(doc.iter_inner_content(), 1):
                if isinstance(block, Paragraph):
                    emit(f"body:block:{number}:paragraph", block.text)
                else:
                    for row_no, row in enumerate(block.rows, 1):
                        for col_no, cell in enumerate(row.cells, 1):
                            emit(f"body:block:{number}:row:{row_no}:column:{col_no}", cell.text)
            limitations.append("docx_body_only_layout_nested_tables_headers_not_verified")
        else:
            raise FileObservationError("unsupported_format")
    except ImportError as exc:
        raise FileObservationError("candidate_engine_unavailable") from exc
    except FileObservationError:
        raise
    except Exception as exc:
        raise FileObservationError("structured_read_failed") from exc
    if not values:
        raise FileObservationError("no_extracted_values")
    return tuple(values), tuple(limitations)
