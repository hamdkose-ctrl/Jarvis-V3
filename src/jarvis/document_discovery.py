"""Bound a semantic shortlist to explicitly observed document excerpts.

This module does not read a folder, call a model, create an index, or grant
authority to open a source. The caller must supply the selected folder and
documents already observed through the approved reader and data policy.
"""
from dataclasses import dataclass, field
from hashlib import sha256

from .document_analysis import CitedValue
from .document_versions import coordinate_index
from .file_changes import FolderIdentity, observe_folder
from .file_documents import DocumentRead, FileObservationError, SelectedFile, SourceValue, read_selected_bytes


MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 8
MAX_EXCERPTS = 24
MAX_CHARACTERS = 8_000
MAX_EXCERPT = 1_000
MAX_QUOTE = 320
ALLOWED = (".txt", ".md", ".csv", ".pdf", ".docx", ".xlsx")


@dataclass(frozen=True, slots=True)
class SearchCandidates:
    folder: FolderIdentity = field(repr=False)
    sources: tuple[tuple[SelectedFile, str], ...] = field(repr=False)
    excerpts: tuple[CitedValue, ...] = field(repr=False)
    limitations: tuple[str, ...]

    def model_rows(self):
        """Share only bounded excerpt IDs and content, not filenames or paths."""
        return tuple({"id": i, "format": item.source.path.suffix.casefold(),
                      "text": item.value.text} for i,item in enumerate(self.excerpts, 1))


@dataclass(frozen=True, slots=True)
class SemanticSearchMatch:
    excerpt_id: int
    quote: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class BoundSearchMatch:
    citation: CitedValue = field(repr=False)
    quote: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class BoundSearchResult:
    status: str
    matches: tuple[BoundSearchMatch, ...] = field(repr=False)
    limitations: tuple[str, ...] = ()


def _check_folder(folder):
    if not isinstance(folder, FolderIdentity) or observe_folder(folder.path) != folder:
        raise FileObservationError("selected_folder_changed")


def search_candidates(folder, documents):
    _check_folder(folder)
    if type(documents) is not tuple or not 1 <= len(documents) <= MAX_DOCUMENTS:
        raise FileObservationError("semantic_document_budget")
    sources = []
    excerpts = []
    names = set()
    count = 0
    limitations = ["bounded_observed_excerpts_only"]
    for doc in documents:
        if (type(doc) is not DocumentRead or not isinstance(doc.source, SelectedFile)
                or doc.source.path.parent != folder.path or doc.source.path.suffix.casefold() not in ALLOWED
                or not 0 < doc.source.size <= MAX_SOURCE_BYTES or doc.source.path in names
                or type(doc.digest) is not str or len(doc.digest) != 64
                or any(ch not in "0123456789abcdef" for ch in doc.digest)
                or type(doc.values) is not tuple or not all(type(v) is SourceValue for v in doc.values)):
            raise FileObservationError("semantic_source_out_of_scope")
        names.add(doc.source.path)
        sources.append((doc.source, doc.digest))
        limitations.extend(doc.limitations)
        for item in coordinate_index(doc).values():
            value = item.value
            if type(value.text) is not str:
                raise FileObservationError("invalid_semantic_excerpt")
            if not value.text.strip():
                continue
            count += len(value.text)
            if len(value.text) > MAX_EXCERPT or len(excerpts) == MAX_EXCERPTS or count > MAX_CHARACTERS:
                raise FileObservationError("semantic_excerpt_budget")
            excerpts.append(item)
    _check_folder(folder)
    return SearchCandidates(folder, tuple(sources), tuple(excerpts), tuple(dict.fromkeys(limitations)))


def bind_search_matches(candidates, proposals):
    """Accept at most two distinct files, with exact source quotes and identity."""
    if type(candidates) is not SearchCandidates or type(proposals) is not tuple or len(proposals) > 2:
        raise FileObservationError("invalid_semantic_shortlist")
    _check_folder(candidates.folder)
    matches = []
    used = set()
    for proposal in proposals:
        if (type(proposal) is not SemanticSearchMatch or type(proposal.excerpt_id) is not int
                or not 1 <= proposal.excerpt_id <= len(candidates.excerpts)
                or type(proposal.quote) is not str or not 1 <= len(proposal.quote.strip()) <= MAX_QUOTE
                or len(proposal.quote) > MAX_QUOTE):
            raise FileObservationError("invalid_semantic_search_reference")
        item = candidates.excerpts[proposal.excerpt_id - 1]
        if item.source.path.parent != candidates.folder.path or item.source.path in used:
            raise FileObservationError("invalid_semantic_search_reference")
        if proposal.quote not in item.value.text:
            raise FileObservationError("quote_not_in_observed_location")
        used.add(item.source.path)
        matches.append(BoundSearchMatch(item,proposal.quote))
    # A changed unranked or empty file can also invalidate a shortlist or no-match.
    for source, digest in candidates.sources:
        data = read_selected_bytes(source, byte_budget=MAX_SOURCE_BYTES)
        if sha256(data).hexdigest() != digest:
            raise FileObservationError("semantic_source_changed")
    _check_folder(candidates.folder)
    status = ("no_verified_match","candidate","ambiguous")[len(matches)]
    return BoundSearchResult(status,tuple(matches),candidates.limitations)

