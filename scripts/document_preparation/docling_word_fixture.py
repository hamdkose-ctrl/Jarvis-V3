"""Developer-only ready readers: Docling for DOCX, PDFium for PDF page text."""
from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import sys

from codec_protocol import ProbeProtocolError, decode_response, digest, encode_response
from jarvis.file_documents import FileObservationError, read_selected_bytes, valid_text_preview
from probe_staging import read_staged_input, staging_directory
from windows_job_probe import JobFailure, run_job
from jarvis.windows_file_effects import observe_read_candidate

WORD_VALUE_LIMIT = 32
INPUT_BYTES = 64 * 1024
OUTPUT_BYTES = 16 * 1024
TEXT_LIMIT = 8192


def read_word(lab, raw):
    return _read_isolated(lab, raw, None, (), "docling_word_failed")


def read_pdf_page(lab, raw, page):
    if type(page) is not int or not 1 <= page <= 100:
        raise FileObservationError("pdf_page_missing")
    return _read_isolated(lab, raw, f"page:{page}", (str(page),), "pdf_page_reader_failed")


def _read_isolated(lab, raw, location, selector, failure):
    """Keep ready readers on the same private staging and resource boundary."""
    if type(raw) is not bytes or not 1 <= len(raw) <= INPUT_BYTES:
        raise FileObservationError("invalid_docling_word_input")
    profile = "Jarvis.Readers.Fixture"
    try:
        with staging_directory(profile, lab / "approved") as root:
            (root / "input.bin").write_bytes(raw)
            executable = lab / "py" / "python.exe"
            script = lab / "scripts" / "document_preparation" / "docling_word_fixture.py"
            outcome = run_job(executable, ("-I", "-B", str(script), str(len(raw)), *selector), cwd=root,
                              memory_bytes=512 * 1024 * 1024, timeout_ms=12000,
                              fresh_environment=True, appcontainer_profile=profile)
            if outcome != 0:
                raise FileObservationError(failure)
            response = read_selected_bytes(observe_read_candidate(root / "docling.json"),
                                           byte_budget=OUTPUT_BYTES)
            rows, flags = decode_response(
                response, source_digest=digest(raw), output_budget=OUTPUT_BYTES,
                value_budget=WORD_VALUE_LIMIT if location is None else 1, character_budget=TEXT_LIMIT,
            )
            if (flags or not rows or
                    any(row["kind"] != "text" or not valid_text_preview(row["text"]) for row in rows)):
                raise FileObservationError("invalid_ready_document_result")
            if location is None:
                for index, row in enumerate(rows, 1):
                    if row["location"] not in (f"body:block:{index}:text", f"body:block:{index}:table"):
                        raise FileObservationError("invalid_ready_document_result")
            elif len(rows) != 1 or rows[0]["location"] != location:
                raise FileObservationError("invalid_ready_document_result")
            return rows, flags
    except (OSError, ProbeProtocolError, JobFailure) as exc:
        raise FileObservationError(failure) from exc


def _read_pdf_page(raw, page):
    if type(page) is not int or not 1 <= page <= 100:
        raise FileObservationError("pdf_page_missing")
    import pypdfium2

    try:
        with pypdfium2.PdfDocument(raw) as doc:
            if page > len(doc):
                raise FileObservationError("pdf_page_missing")
            with closing(doc[page - 1]) as selected:
                with closing(selected.get_textpage()) as textpage:
                    text = textpage.get_text_bounded().replace("\r\n", "\n").strip()
    except pypdfium2.PdfiumError as exc:
        raise FileObservationError("invalid_pdf_document") from exc
    if not 1 <= len(text) <= TEXT_LIMIT or not valid_text_preview(text):
        raise FileObservationError("pdf_preview_text_unavailable")
    return text


def _word_rows(document):
    from docling_core.types.doc import TableItem, TextItem

    rows = []
    characters = 0
    for item, _ in document.iterate_items():
        if isinstance(item, TableItem):
            text, kind = item.export_to_markdown(doc=document), "table"
        elif isinstance(item, TextItem):
            text, kind = item.text, "text"
        else:
            continue
        if not text.strip():
            continue
        characters += len(text)
        if (len(rows) == WORD_VALUE_LIMIT or characters > TEXT_LIMIT
                or not valid_text_preview(text)):
            raise FileObservationError("docling_word_output_limit")
        rows.append({"location": f"body:block:{len(rows) + 1}:{kind}", "text": text, "kind": "text"})
    if not rows:
        raise FileObservationError("docling_word_text_unavailable")
    return rows


def _child(expected_bytes, page=None):
    from jarvis.structured_documents import StructuredLimits, _office_preflight

    if not 1 <= expected_bytes <= INPUT_BYTES:
        raise FileObservationError("invalid_docling_word_input")
    root = Path.cwd()
    raw = read_staged_input(root, "input.bin", expected_bytes=expected_bytes)
    # OpenBLAS must not fan out during the bounded AppContainer startup.
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    sys.path.insert(0, str(Path(__file__).with_name("docling_site")))
    if page is None:
        _office_preflight(raw, StructuredLimits(4_000_000, 512, 32, TEXT_LIMIT, 1))
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.document import DocumentStream
        from docling.document_converter import DocumentConverter

        with BytesIO(raw) as data:
            converted = DocumentConverter(allowed_formats=[InputFormat.DOCX]).convert(
                DocumentStream(name="selected.docx", stream=data), raises_on_error=True,
                max_file_size=INPUT_BYTES)
        rows = _word_rows(converted.document)
    else:
        text, location = _read_pdf_page(raw, page), f"page:{page}"
        rows = [{"location": location, "text": text, "kind": "text"}]
    with (root / "docling.json").open("xb") as output:
        output.write(encode_response(digest(raw), rows, [], output_budget=OUTPUT_BYTES))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or any(not arg.isascii() or not arg.isdigit() for arg in sys.argv[1:]):
        raise SystemExit(2)
    _child(*map(int, sys.argv[1:]))
