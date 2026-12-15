"""15.1/15.3: source-coordinate index and explicit version comparison.

The caller chooses which documents are versions of the same logical document.
No filename/date heuristic, semantic contradiction claim, or background index.
"""
from dataclasses import dataclass
from enum import StrEnum

from .document_analysis import CitedValue
from .file_documents import DocumentRead, FileObservationError, ReadFailure


class DifferenceKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class CoordinateDifference:
    location: str
    kind: DifferenceKind
    before: CitedValue | None
    after: CitedValue | None


@dataclass(frozen=True, slots=True)
class VersionComparison:
    identical_bytes: bool
    differences: tuple[CoordinateDifference, ...]
    limitations: tuple[str, ...]


def coordinate_index(document):
    if not isinstance(document, DocumentRead):
        raise FileObservationError("observed_document_required")
    result = {}
    for value in document.values:
        if not value.location or value.location in result:
            raise FileObservationError("ambiguous_source_coordinate")
        result[value.location] = CitedValue(document.source, document.digest, value)
    return result


def compare_versions(before, after):
    """Compare aligned locations, not inferred semantic equivalence."""
    old, new = coordinate_index(before), coordinate_index(after)
    if before.source.path.suffix.casefold() != after.source.path.suffix.casefold():
        raise FileObservationError("different_coordinate_formats")
    differences = []
    for location in sorted(old.keys() | new.keys()):
        left, right = old.get(location), new.get(location)
        if left is None:
            kind = DifferenceKind.ADDED
        elif right is None:
            kind = DifferenceKind.REMOVED
        elif left.value != right.value:
            kind = DifferenceKind.CHANGED
        else:
            continue
        differences.append(CoordinateDifference(location, kind, left, right))
    if before.digest == after.digest and differences:
        raise FileObservationError("inconsistent_observation")
    limitations = tuple(dict.fromkeys((*before.limitations, *after.limitations,
                                      "coordinate_alignment_not_semantic_conflict",
                                      "unextracted_content_not_compared")))
    return VersionComparison(before.digest == after.digest, tuple(differences), limitations)
