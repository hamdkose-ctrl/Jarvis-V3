"""Explicit developer-only DOCX adapter. Docling owns document parsing."""
from io import BytesIO
import os
from pathlib import Path
import sys

from codec_protocol import ProbeProtocolError, decode_response, digest, encode_response
from jarvis.file_documents import FileObservationError, read_selected_bytes, valid_text_preview
from probe_staging import read_staged_input, staging_directory
from windows_job_probe import JobFailure, run_job
from jarvis.windows_file_effects import observe_read_candidate

WORD_LOCATION = "Word metni"
INPUT_BYTES = 64 * 1024
OUTPUT_BYTES = 16 * 1024
TEXT_LIMIT = 8192


def read_word(lab, raw):
    """Use the same private input staging and AppContainer as the fixture reader."""
    if type(raw) is not bytes or not 1 <= len(raw) <= INPUT_BYTES:
        raise FileObservationError("invalid_docling_word_input")
    profile = "Jarvis.Readers.Fixture"
    try:
        with staging_directory(profile, lab / "approved") as root:
            (root / "input.bin").write_bytes(raw)
            executable = lab / "py" / "python.exe"
            script = lab / "scripts" / "document_preparation" / "docling_word_fixture.py"
            outcome = run_job(executable, ("-I", "-B", str(script), str(len(raw))), cwd=root,
                              memory_bytes=512 * 1024 * 1024, timeout_ms=12000,
                              fresh_environment=True, appcontainer_profile=profile)
            if outcome != 0:
                raise FileObservationError("docling_word_failed")
            response = read_selected_bytes(observe_read_candidate(root / "docling.json"),
                                           byte_budget=OUTPUT_BYTES)
            rows, flags = decode_response(response, source_digest=digest(raw),
                                          output_budget=OUTPUT_BYTES, value_budget=1, character_budget=TEXT_LIMIT)
            if (flags or rows[0]["location"] != WORD_LOCATION or rows[0]["kind"] != "text"
                    or not valid_text_preview(rows[0]["text"])):
                raise FileObservationError("invalid_docling_word_result")
            return rows, flags
    except (OSError, ProbeProtocolError, JobFailure) as exc:
        raise FileObservationError("docling_word_failed") from exc


def _child(expected_bytes):
    from jarvis.structured_documents import StructuredLimits, _office_preflight

    if not 1 <= expected_bytes <= INPUT_BYTES:
        raise FileObservationError("invalid_docling_word_input")
    root = Path.cwd()
    raw = read_staged_input(root, "input.bin", expected_bytes=expected_bytes)
    _office_preflight(raw, StructuredLimits(4_000_000, 512, 32, TEXT_LIMIT, 1))
    # OpenBLAS must not fan out during the bounded AppContainer startup.
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    sys.path.insert(0, str(Path(__file__).with_name("docling_site")))
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.document import DocumentStream
    from docling.document_converter import DocumentConverter

    with BytesIO(raw) as data:
        converted = DocumentConverter(allowed_formats=[InputFormat.DOCX]).convert(
            DocumentStream(name="selected.docx", stream=data), raises_on_error=True,
            max_file_size=INPUT_BYTES)
    text = converted.document.export_to_markdown()
    if not 1 <= len(text) <= TEXT_LIMIT or not valid_text_preview(text):
        raise FileObservationError("docling_word_output_limit")
    rows = [{"location": WORD_LOCATION, "text": text, "kind": "text"}]
    with (root / "docling.json").open("xb") as output:
        output.write(encode_response(digest(raw), rows, [], output_budget=OUTPUT_BYTES))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isascii() or not sys.argv[1].isdigit():
        raise SystemExit(2)
    _child(int(sys.argv[1]))
