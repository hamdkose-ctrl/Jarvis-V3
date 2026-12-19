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
    location: str | None = None


@dataclass(frozen=True, slots=True)
class TableSource:
    source: SelectedFile
    digest: str | None
    status: str
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TableReport:
    groups: tuple[GroupTotal, ...]
    duplicates: tuple[tuple[SelectedFile, ...], ...]
    problems: tuple[RowProblem, ...]
    sources: tuple[TableSource, ...]

    @property
    def complete(self):
        return not self.problems


@dataclass(frozen=True, slots=True)
class SearchReport:
    matches: tuple[CitedValue, ...]
    failures: tuple[ReadFailure, ...]
    limitations: tuple[tuple[SelectedFile, str], ...]

    @property
    def complete(self):
        return not self.failures and not self.limitations


def literal_matches(reads, needle):
    """Literal data search with original positions and explicit partial coverage."""
    if not isinstance(needle, str) or not needle:
        raise ValueError("nonempty_search_required")
    docs = tuple(reads)
    if not docs:
        raise ValueError("observed_documents_required")
    matches, failures, limitations = [], [], []
    query = needle.casefold()
    for doc in docs:
        if isinstance(doc, ReadFailure):
            failures.append(doc)
        elif isinstance(doc, DocumentRead):
            limitations.extend((doc.source, item) for item in doc.limitations)
            matches.extend(CitedValue(doc.source, doc.digest, value)
                           for value in doc.values if query in value.text.casefold())
        else:
            raise ValueError("observed_documents_required")
    return SearchReport(tuple(matches), tuple(failures), tuple(limitations))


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


def _table_header(records):
    header = records.get(1, {})
    width = len(header)
    if not width or set(header) != set(range(1, width + 1)):
        raise ValueError("missing_header")
    names = [header[i].text for i in range(1, width + 1)]
    if len(set(names)) != width or any(not name for name in names):
        raise ValueError("ambiguous_header")
    return tuple(names)


def _table_columns(records, first, second):
    names = _table_header(records)
    try:
        return len(names), names.index(first) + 1, names.index(second) + 1
    except ValueError as exc:
        raise ValueError("required_column_missing") from exc


@dataclass(frozen=True, slots=True)
class CombinedRow:
    source: SelectedFile
    record: int
    cells: tuple[SourceValue, ...]


@dataclass(frozen=True, slots=True)
class CombinedCsv:
    columns: tuple[str, ...]
    rows: tuple[CombinedRow, ...]
    problems: tuple[RowProblem, ...]
    sources: tuple[TableSource, ...]

    @property
    def complete(self):
        return not self.problems


def combine_csv(reads):
    """Append compatible tables by header identity without deduplication or coercion."""
    columns = ()
    rows, problems, sources = [], [], []
    for doc in reads:
        if isinstance(doc, ReadFailure):
            problems.append(RowProblem(doc.source, None, doc.reason))
            sources.append(TableSource(doc.source, None, "read_failed"))
            continue
        if not isinstance(doc, DocumentRead):
            raise ValueError("observed_documents_required")
        try:
            records = _csv_records(doc)
            header = _table_header(records)
            if columns and set(columns) != set(header):
                raise ValueError("mismatched_headers")
        except ValueError as exc:
            problems.append(RowProblem(doc.source, None, str(exc)))
            sources.append(TableSource(doc.source, doc.digest, "rejected_table", doc.limitations))
            continue
        if not columns:
            columns = header
        header_indices = {name: index for index, name in enumerate(header, 1)}
        positions = tuple(header_indices[name] for name in columns)
        expected = set(positions)
        sources.append(TableSource(doc.source, doc.digest, "analyzed", doc.limitations))
        for record, cells in sorted(records.items()):
            if record == 1:
                continue
            if cells.keys() != expected:
                problems.append(RowProblem(doc.source, record, "ragged_record"))
                continue
            rows.append(CombinedRow(doc.source, record, tuple(cells[i] for i in positions)))
    if not sources:
        raise ValueError("observed_documents_required")
    return CombinedCsv(columns, tuple(rows), tuple(problems), tuple(sources))


def group_csv(reads, *, group_column, amount_column, include_identical):
    """Group exact decimal values with evidence and explicit duplicate policy.

    Every input is accounted for, including unsupported/malformed sources.
    No locale guessing, formula evaluation or implicit currency conversion.
    """
    return _group_tables(reads, group_column=group_column, amount_column=amount_column,
                         include_identical=include_identical, suffix=".csv",
                         records_for=_csv_records, numeric_only=False)


def _group_tables(reads, *, group_column, amount_column, include_identical,
                  suffix, records_for, numeric_only):
    if (not isinstance(group_column, str) or not group_column
            or not isinstance(amount_column, str) or not amount_column
            or group_column == amount_column or type(include_identical) is not bool):
        raise ValueError("explicit_table_schema_required")
    docs = tuple(reads)
    if not docs:
        raise ValueError("observed_documents_required")
    seen = {}
    for doc in docs:
        if isinstance(doc, DocumentRead):
            # Same bytes under a different parser/format are not duplicates
            # for this analysis.
            if doc.source.path.suffix.casefold() == suffix:
                seen.setdefault(doc.digest, []).append(doc.source)
        elif not isinstance(doc, ReadFailure):
            raise ValueError("observed_documents_required")
    duplicates = tuple(tuple(sources) for sources in seen.values() if len(sources) > 1)
    problems, sources, groups, processed = [], [], {}, set()
    for doc in docs:
        if isinstance(doc, ReadFailure):
            problems.append(RowProblem(doc.source, None, doc.reason))
            sources.append(TableSource(doc.source, None, "read_failed"))
            continue
        try:
            records = records_for(doc)
            width, group_index, amount_index = _table_columns(records, group_column, amount_column)
        except ValueError as exc:
            problems.append(RowProblem(doc.source, None, str(exc)))
            sources.append(TableSource(doc.source, doc.digest, "rejected_table", doc.limitations))
            continue
        if doc.digest in processed and not include_identical:
            sources.append(TableSource(doc.source, doc.digest, "duplicate_excluded", doc.limitations))
            continue
        sources.append(TableSource(doc.source, doc.digest, "analyzed", doc.limitations))
        processed.add(doc.digest)
        for row, cells in sorted(records.items()):
            if row == 1:
                continue
            if ((not numeric_only and set(cells) != set(range(1, width + 1)))
                    or group_index not in cells or amount_index not in cells
                    or any(i > width for i in cells)):
                problems.append(RowProblem(doc.source, row, "ragged_record"))
                continue
            group = cells[group_index].text
            if not group or (numeric_only and cells[group_index].kind not in ("text", "number")):
                problems.append(RowProblem(doc.source, row, "empty_group",
                                           cells[group_index].location))
                continue
            try:
                if numeric_only and cells[amount_index].kind != "number":
                    raise ValueError("invalid_number")
                amount = _amount(cells[amount_index].text)
            except ValueError:
                problems.append(RowProblem(doc.source, row, "invalid_number",
                                           cells[amount_index].location))
                continue
            total, count, evidence = groups.setdefault(group, [Fraction(), 0, []])
            evidence.extend(CitedValue(doc.source, doc.digest, cells[i])
                            for i in (group_index, amount_index))
            groups[group][:2] = [total + amount, count + 1]
    return TableReport(tuple(GroupTotal(group, total, count, tuple(evidence))
                             for group, (total, count, evidence) in sorted(groups.items())),
                       duplicates, tuple(problems), tuple(sources))


def _xlsx_records(doc, sheet_name):
    if doc.source.path.suffix.casefold() != ".xlsx":
        raise ValueError("not_xlsx")
    records = {}
    sheet_numbers = set()
    for value in doc.values:
        location = value.location.split(":", 3)
        if len(location) != 4 or location[0] != "sheet" or location[2] != sheet_name:
            continue
        sheet_numbers.add(location[1])
        coordinate = location[3].removesuffix(":formula")
        split = 0
        while split < len(coordinate) and "A" <= coordinate[split] <= "Z":
            split += 1
        letters, digits = coordinate[:split], coordinate[split:]
        if not letters or not digits.isascii() or not digits.isdecimal():
            raise ValueError("invalid_cell_location")
        col = 0
        for letter in letters:
            col = col * 26 + ord(letter) - ord("A") + 1
        row = int(digits)
        if not 1 <= row <= 1048576 or not 1 <= col <= 16384 or col in records.get(row, {}):
            raise ValueError("invalid_cell_location")
        records.setdefault(row, {})[col] = value
    if len(sheet_numbers) != 1:
        raise ValueError("sheet_missing_or_ambiguous")
    if any(value.kind != "text" for value in records.get(1, {}).values()):
        raise ValueError("non_text_header")
    return records


def group_xlsx(reads, *, sheet_name, group_column, amount_column, include_identical):
    """Explicit sheet and columns; only observed numeric cells are summed.

    A formula, even one that looks like a number, is not a calculated value.
    Sparse optional cells are allowed; missing required cells are reported.
    """
    if not isinstance(sheet_name, str) or not sheet_name or ":" in sheet_name:
        raise ValueError("explicit_sheet_required")
    return _group_tables(reads, group_column=group_column, amount_column=amount_column,
                         include_identical=include_identical, suffix=".xlsx",
                         records_for=lambda doc: _xlsx_records(doc, sheet_name),
                         numeric_only=True)


@dataclass(frozen=True, slots=True)
class KeyedRow:
    key: CitedValue
    value: CitedValue


@dataclass(frozen=True, slots=True)
class KeyedGroup:
    key_kind: str
    key: str
    rows: tuple[KeyedRow, ...]

    @property
    def conflicting(self):
        return len({(r.value.value.kind, r.value.value.text) for r in self.rows}) > 1


@dataclass(frozen=True, slots=True)
class KeyedComparison:
    groups: tuple[KeyedGroup, ...]
    problems: tuple[RowProblem, ...]
    limitations: tuple[str, ...]
    sources: tuple[TableSource, ...]

    @property
    def conflicts(self):
        return tuple(group for group in self.groups if group.conflicting)

    @property
    def complete(self):
        return not self.problems


def compare_keyed_tables(reads, *, key_column, value_column, sheet_name=None):
    """Combine explicitly aligned records and report differing literal values.

    No version winner, semantic contradiction, unit/date normalization or
    deduplication is inferred. All conflicting rows remain source-bearing.
    CSV or an explicitly named XLSX sheet; mixed formats remain visible errors.
    """
    if (not isinstance(key_column, str) or not key_column
            or not isinstance(value_column, str) or not value_column
            or key_column == value_column
            or (sheet_name is not None and (not isinstance(sheet_name, str)
                                            or not sheet_name or ":" in sheet_name))):
        raise ValueError("explicit_table_schema_required")
    docs = tuple(reads)
    if not docs:
        raise ValueError("observed_documents_required")
    groups, problems, limitations, sources = {}, [], [], []
    for doc in docs:
        if isinstance(doc, ReadFailure):
            problems.append(RowProblem(doc.source, None, doc.reason))
            sources.append(TableSource(doc.source, None, "read_failed"))
            continue
        if not isinstance(doc, DocumentRead):
            raise ValueError("observed_documents_required")
        limitations.extend(doc.limitations)
        try:
            records = _csv_records(doc) if sheet_name is None else _xlsx_records(doc, sheet_name)
            width, key_index, value_index = _table_columns(records, key_column, value_column)
        except ValueError as exc:
            problems.append(RowProblem(doc.source, None, str(exc)))
            sources.append(TableSource(doc.source, doc.digest, "rejected_table", doc.limitations))
            continue
        sources.append(TableSource(doc.source, doc.digest, "analyzed", doc.limitations))
        for record, cells in sorted(records.items()):
            if record == 1:
                continue
            if (key_index not in cells or value_index not in cells
                    or any(col > width for col in cells)
                    or (sheet_name is None and set(cells) != set(range(1, width + 1)))):
                problems.append(RowProblem(doc.source, record, "ragged_record"))
                continue
            key, value = cells[key_index], cells[value_index]
            if not key.text or key.kind not in ("text", "number"):
                problems.append(RowProblem(doc.source, record, "invalid_key"))
                continue
            if not value.text or value.kind not in ("text", "number", "date", "boolean"):
                problems.append(RowProblem(doc.source, record, "invalid_comparison_value"))
                continue
            row = KeyedRow(CitedValue(doc.source, doc.digest, key),
                           CitedValue(doc.source, doc.digest, value))
            groups.setdefault((key.kind, key.text), []).append(row)
    limitations.extend(("literal_values_not_semantic_contradiction",
                        "no_implicit_version_winner_or_unit_conversion"))
    return KeyedComparison(tuple(KeyedGroup(kind, key, tuple(rows))
                                 for (kind, key), rows in sorted(groups.items())),
                           tuple(problems), tuple(dict.fromkeys(limitations)), tuple(sources))
