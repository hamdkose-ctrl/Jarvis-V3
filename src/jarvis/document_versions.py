"""15.1/15.3: source-coordinate index and explicit version comparison.

The caller chooses which documents are versions of the same logical document.
No filename/date heuristic, semantic contradiction claim, or background index.
"""
from dataclasses import dataclass, field
from enum import StrEnum

from .document_analysis import CitedValue
from .file_documents import DocumentRead, FileObservationError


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


class SemanticRelation(StrEnum):
    CONTRADICTS = "contradicts"
    CONSISTENT = "consistent"
    INCOMPARABLE = "incomparable"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class QuoteReference:
    digest: str
    location: str
    quote: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class SemanticPairProposal:
    """A judgment proposed by the existing model path, not a proven fact."""
    relation: SemanticRelation
    left: QuoteReference = field(repr=False)
    right: QuoteReference = field(repr=False)
    reason: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class BoundSemanticPair:
    proposal: SemanticPairProposal = field(repr=False)
    left: CitedValue = field(repr=False)
    right: CitedValue = field(repr=False)
    limitations: tuple[str, ...]


def bind_semantic_pair(left, right, proposal, *, character_budget):
    """Bind a proposed relation to two explicitly supplied document versions.

    Only reference integrity is checked, not entailment, model quality or
    coverage of other documents. This has no model call, router or authority.
    The caller must supply Core-scoped, observed documents under data policy.
    """
    if (not isinstance(proposal, SemanticPairProposal)
            or not isinstance(proposal.relation, SemanticRelation)
            or not isinstance(proposal.reason, str) or not proposal.reason.strip()
            or type(character_budget) is not int or character_budget <= 0):
        raise FileObservationError("invalid_semantic_proposal")
    if not isinstance(left, DocumentRead) or not isinstance(right, DocumentRead):
        raise FileObservationError("observed_document_required")
    for document in (left, right):
        if (not isinstance(document.digest, str) or len(document.digest) != 64
                or any(c not in "0123456789abcdef" for c in document.digest)):
            raise FileObservationError("invalid_document_digest")
    if left.digest == right.digest:
        raise FileObservationError("distinct_document_contents_required")

    def bind(document, reference):
        if (not isinstance(reference, QuoteReference)
                or reference.digest != document.digest
                or not isinstance(reference.location, str) or not reference.location
                or not isinstance(reference.quote, str) or not reference.quote.strip()):
            raise FileObservationError("invalid_quote_reference")
        cited = coordinate_index(document).get(reference.location)
        if cited is None or reference.quote not in cited.value.text:
            raise FileObservationError("quote_not_in_observed_location")
        return cited

    for reference in (proposal.left, proposal.right):
        if not isinstance(reference, QuoteReference) or not isinstance(reference.quote, str):
            raise FileObservationError("invalid_quote_reference")
    if len(proposal.reason) + len(proposal.left.quote) + len(proposal.right.quote) > character_budget:
        raise FileObservationError("semantic_proposal_budget_exceeded")
    first, second = bind(left, proposal.left), bind(right, proposal.right)
    return BoundSemanticPair(proposal, first, second, tuple(dict.fromkeys((
        *left.limitations, *right.limitations, "model_relation_not_independently_verified",
        "selected_pair_only_not_full_document_coverage"))))
