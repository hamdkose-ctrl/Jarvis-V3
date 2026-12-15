"""15.3: deterministic, source-bearing analysis of observed documents.

No selection, permissions, model routing, task state or physical effects here.
Duplicate exclusion and table schema are explicit inputs, not inferred intent.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from .file_documents import DocumentRead, ReadFailure, SelectedFile, SourceValue


@dataclass(frozen=True, slots=True)
class CitedValue:
    source: SelectedFile
    digest: str
    value: SourceValue


@dataclass(frozen=True, slots=True)
class GroupTotal:
    group: str
    total: Fraction
    count: int
    evidence: tuple[CitedValue, ...]


@dataclass(frozen=True, slots=True)
class RowProblem:
    source: SelectedFile
    record: int | None
    reason: str


@dataclass(frozen=True, slots=True)
class TableReport:
    groups: tuple[GroupTotal, ...]
    duplicates: tuple[tuple[SelectedFile, ...], ...]
    problems: tuple[RowProblem, ...]

    @property
    def complete(self):
        return not self.problems


def literal_matches(reads, needle):
    """Literal data search, not semantic routing; report original positions."""
    if not isinstance(needle, str) or not needle:
        raise ValueError("nonempty_search_required")
    return tuple(CitedValue(doc.source, doc.digest, value)
                 for doc in reads if isinstance(doc, DocumentRead)
                 for value in doc.values if needle.casefold() in value.text.casefold())


def _csv_records(doc):
    if doc.source.path.suffix.casefold() != ".csv":
        raise ValueError("not_csv")
    records = {}
    for value in doc.values:
        labels = value.location.split(":")
        if len(labels) != 4 or labels[0] != "record" or labels[2] != "column":
            raise ValueError("invalid_cell_location")
        try:
            row, col = int(labels[1]), int(labels[3])
        except ValueError as exc:
            raise ValueError("invalid_cell_location") from exc
        if row < 1 or col < 1 or col in records.get(row, {}):
            raise ValueError("invalid_cell_location")
        records.setdefault(row, {})[col] = value
    return records


def _amount(text):
    # Bound hostile numeric expansion independently of machine resources.
    # This is a data-validation limit, not an application RAM budget.
    if len(text) > 256:
        raise ValueError("invalid_number")
    try:
        value = Decimal(text)
        if not value.is_finite() or abs(value.as_tuple().exponent) > 256:
            raise ValueError("invalid_number")
        return Fraction(value)
    except InvalidOperation as exc:
        raise ValueError("invalid_number") from exc


def group_csv(reads, *, group_column, amount_column, include_identical):
    """Group exact decimal values with evidence and explicit duplicate policy.

    Every input is accounted for, including unsupported/malformed sources.
    No locale guessing, formula evaluation or implicit currency conversion.
    """
    if (not isinstance(group_column, str) or not group_column
            or not isinstance(amount_column, str) or not amount_column
            or group_column == amount_column or type(include_identical) is not bool):
        raise ValueError("explicit_table_schema_required")
    docs = tuple(reads)
    seen = {}
    for doc in docs:
        if isinstance(doc, DocumentRead):
            # Same bytes under a different parser/format are not duplicates
            # for this analysis.
            if doc.source.path.suffix.casefold() == ".csv":
                seen.setdefault(doc.digest, []).append(doc.source)
        elif not isinstance(doc, ReadFailure):
            raise ValueError("observed_documents_required")
    duplicates = tuple(tuple(sources) for sources in seen.values() if len(sources) > 1)
    problems, groups, processed = [], {}, set()
    for doc in docs:
        if isinstance(doc, ReadFailure):
            problems.append(RowProblem(doc.source, None, doc.reason))
            continue
        try:
            records = _csv_records(doc)
            header = records.get(1, {})
            width = len(header)
            if not width or set(header) != set(range(1, width + 1)):
                raise ValueError("missing_header")
            names = [header[i].text for i in range(1, width + 1)]
            if len(set(names)) != width or any(not name for name in names):
                raise ValueError("ambiguous_header")
            try:
                group_index = names.index(group_column) + 1
                amount_index = names.index(amount_column) + 1
            except ValueError as exc:
                raise ValueError("required_column_missing") from exc
        except ValueError as exc:
            problems.append(RowProblem(doc.source, None, str(exc)))
            continue
        if doc.digest in processed and not include_identical:
            continue
        processed.add(doc.digest)
        for row, cells in sorted(records.items()):
            if row == 1:
                continue
            if set(cells) != set(range(1, width + 1)):
                problems.append(RowProblem(doc.source, row, "ragged_record"))
                continue
            group = cells[group_index].text
            if not group:
                problems.append(RowProblem(doc.source, row, "empty_group"))
                continue
            try:
                amount = _amount(cells[amount_index].text)
            except ValueError:
                problems.append(RowProblem(doc.source, row, "invalid_number"))
                continue
            total, count, evidence = groups.setdefault(group, [Fraction(), 0, []])
            evidence.extend(CitedValue(doc.source, doc.digest, cells[i])
                            for i in (group_index, amount_index))
            groups[group][:2] = [total + amount, count + 1]
    return TableReport(tuple(GroupTotal(group, total, count, tuple(evidence))
                             for group, (total, count, evidence) in sorted(groups.items())),
                       duplicates, tuple(problems))
