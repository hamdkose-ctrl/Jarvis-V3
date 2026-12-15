"""15.2: explicit lossy, source-labelled text export, not layout conversion."""
from dataclasses import dataclass
import json

from .file_documents import DocumentRead, FileObservationError
from .file_changes import prepare_create


@dataclass(frozen=True, slots=True)
class TextExport:
    data: bytes
    limitations: tuple[str, ...]


def prepare_text_export(document, folder, name, *, byte_budget):
    """Create a new UTF-8 text export; keep original source intact."""
    if not isinstance(document, DocumentRead) or not document.values:
        raise FileObservationError("observed_document_required")
    if not isinstance(name, str) or not name.casefold().endswith(".txt"):
        raise FileObservationError("text_destination_required")
    if type(byte_budget) is not int or byte_budget <= 0:
        raise FileObservationError("invalid_budget")
    limitations = (*document.limitations, "text_export_does_not_preserve_layout")
    out = bytearray()

    def emit(text):
        encoded = (text + "\n").encode("utf-8")
        if len(out) + len(encoded) > byte_budget:
            raise FileObservationError("budget_exceeded")
        out.extend(encoded)

    emit("SOURCE SHA256: " + document.digest)
    emit("LIMITATIONS: " + json.dumps(limitations, ensure_ascii=False))
    for value in document.values:
        # JSON strings keep embedded newlines and control characters from
        # impersonating new source labels in the exported text.
        emit(json.dumps({"location": value.location, "text": value.text},
                        ensure_ascii=False, allow_nan=False))
    payload = TextExport(bytes(out), limitations)
    return prepare_create(folder, name, payload.data, byte_budget=byte_budget), payload
