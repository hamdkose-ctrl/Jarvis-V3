"""Bind observed values to their original document coordinates."""

from jarvis.documents.document_analysis import CitedValue
from jarvis.file_documents import DocumentRead
from jarvis.file_identity import FileObservationError


def coordinate_index(document):
    if not isinstance(document, DocumentRead):
        raise FileObservationError("observed_document_required")
    result = {}
    for value in document.values:
        if not value.location or value.location in result:
            raise FileObservationError("ambiguous_source_coordinate")
        result[value.location] = CitedValue(document.source, document.digest, value)
    return result
