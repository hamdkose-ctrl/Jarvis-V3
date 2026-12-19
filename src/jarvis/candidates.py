"""Observed candidate set for references and small catalogs. No semantic routing."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .request import ContextReference, require_references, require_text, require_utc


class CandidateKind(StrEnum):
    SELECTED_FILE = "selected_file"
    SELECTED_CSV_SET = "selected_csv_set"
    SELECTED_FOLDER = "selected_folder"
    LAST_OUTPUT = "last_output"
    PERSON = "person"
    APPLICATION = "application"
    CAPABILITY = "capability"


@dataclass(frozen=True, slots=True)
class Candidate:
    """Observed fact from a trusted owner. It is never permission by itself."""

    kind: CandidateKind
    candidate_id: str
    label: str = field(repr=False)
    provenance: str
    version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CandidateKind):
            raise ValueError("invalid candidate kind")
        require_text(self.candidate_id, "candidate id")
        require_text(self.label, "candidate label")
        require_text(self.provenance, "candidate provenance")
        if type(self.version) is not int or self.version < 1:
            raise ValueError("invalid candidate version")

    def reference(self) -> ContextReference:
        return ContextReference(self.kind.value, self.candidate_id)


@dataclass(frozen=True, slots=True)
class CandidateSnapshot:
    """One observation from one trusted owner at one UTC time."""

    owner_id: str
    profile_id: str
    observed_at: datetime
    candidates: tuple[Candidate, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        require_text(self.owner_id, "owner id")
        require_text(self.profile_id, "profile id")
        require_utc(self.observed_at)
        if type(self.candidates) is not tuple or not all(
                isinstance(item, Candidate) for item in self.candidates):
            raise ValueError("invalid context candidates")
        ids = [(item.kind, item.candidate_id) for item in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate context candidate")

    def references(self) -> tuple[ContextReference, ...]:
        return tuple(item.reference() for item in self.candidates)

    def of(self, kind: CandidateKind) -> tuple[Candidate, ...]:
        if not isinstance(kind, CandidateKind):
            raise ValueError("invalid candidate kind")
        return tuple(item for item in self.candidates if item.kind is kind)


class Resolution(StrEnum):
    RESOLVED = "resolved"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class ReferenceResolution:
    """Only a Brain-selected reference is materialized; equality comes from the snapshot."""

    status: Resolution
    reference: ContextReference | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, Resolution):
            raise ValueError("invalid resolution status")
        if (self.status is Resolution.RESOLVED) != isinstance(self.reference, ContextReference):
            raise ValueError("resolved status requires exactly one reference")


def resolve_reference(reference: ContextReference,
                      snapshot: CandidateSnapshot) -> ReferenceResolution:
    """A model cannot invent a reference: it must equal an observed candidate exactly."""
    require_references((reference,))
    if not isinstance(snapshot, CandidateSnapshot):
        raise ValueError("trusted candidate snapshot required")
    if reference in snapshot.references():
        return ReferenceResolution(Resolution.RESOLVED, reference)
    if any(item.kind == reference.kind for item in snapshot.candidates):
        return ReferenceResolution(Resolution.AMBIGUOUS)
    return ReferenceResolution(Resolution.NOT_FOUND)

