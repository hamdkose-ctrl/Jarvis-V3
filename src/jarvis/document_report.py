"""Local CSV report preview and lossless report payload. No file effects here."""
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum
from hashlib import sha256
from itertools import islice, zip_longest
import json
import sys
from pathlib import Path
from unicodedata import normalize

from jarvis.documents.document_analysis import (CitedValue, CombinedCsv, KeyedComparison, SearchReport, TableReport, _xlsx_records,
                                combine_csv, compare_keyed_tables, group_csv, literal_matches)
from .file_changes import (ChangeKind, ChangeObservation, ContentIdentity, FOLDER_PDF_MAX_BYTES,
                           checked_pdf_text_matches,
                           _selected_folder_inventory, prepare_create, select_folder_preview, word_preview_location)
from .file_identity import FileObservationError, FolderIdentity, SelectedFile, select_file
from .file_documents import (DocumentIsolationUnavailable, DocumentRead, LocalStructuredPreview, ReadFailure,
                             SelectedStructuredPreview, SourceValue, STRUCTURED_PREVIEW_MAX_BYTES,
                             display_name, local_search_key, read_selected_bytes,
                             select_text_preview, valid_text_preview)
from jarvis.documents.structured_documents import read_documents


class CsvOperation(StrEnum):
    GROUP = "group"
    COMPARE = "compare"
    COMBINE = "combine"


@dataclass(frozen=True, slots=True)
class CsvReportInput:
    sources: tuple[SelectedFile, ...] = field(repr=False)
    group_column: str = field(repr=False)
    amount_column: str = field(repr=False)
    operation: CsvOperation = CsvOperation.GROUP

    def __post_init__(self):
        fields = (self.group_column, self.amount_column)
        valid_fields = (fields == ("", "") if self.operation is CsvOperation.COMBINE
                        else fields[0] != fields[1]
                        and all(type(x) is str and 0 < len(x) <= 100 and x.isprintable() and x.strip()
                                for x in fields))
        if (not isinstance(self.operation, CsvOperation) or not valid_fields
                or type(self.sources) is not tuple or not 2 <= len(self.sources) <= 8
                or any(not isinstance(s, SelectedFile) or s.path.suffix.casefold() != ".csv" for s in self.sources)
                or len({s.path for s in self.sources}) != len(self.sources)):
            raise FileObservationError("invalid_csv_report_selection")


def select_csv_report(paths, group_column="", amount_column="", *, operation=CsvOperation.GROUP):
    if (type(paths) is not tuple or not 2 <= len(paths) <= 8
            or any(not isinstance(path, (str, Path)) or Path(path).suffix.casefold() != ".csv" for path in paths)):
        raise FileObservationError("invalid_csv_report_selection")
    return CsvReportInput(tuple(select_text_preview(path) for path in paths), group_column, amount_column, operation)


@dataclass(frozen=True, slots=True)
class WorkbookReportInput:
    sources: tuple[SelectedFile, ...] = field(repr=False)
    sheet: str
    key_column: str
    value_column: str
    decode: Callable[[bytes], tuple[SourceValue, ...]] = field(repr=False, compare=False)


def select_workbook_comparison(paths, sheet, key_column, value_column, *, decode):
    fields = (key_column, value_column)
    if (type(paths) is not tuple or not 2 <= len(paths) <= 8
            or any(not isinstance(path, (str, Path)) or Path(path).suffix.casefold() != ".xlsx"
                   for path in paths)
            or type(sheet) is not str or not 0 < len(sheet) <= 31 or not sheet.isprintable()
            or not sheet.strip() or ":" in sheet
            or not all(type(x) is str and 0 < len(x) <= 100 and x.isprintable() and x.strip() for x in fields)
            or key_column == value_column or not callable(decode)):
        raise FileObservationError("invalid_workbook_comparison")
    return WorkbookReportInput(_observe_report_sources(paths), sheet, key_column, value_column, decode)


def _observe_report_sources(paths):
    if sys.platform == "win32":
        from .windows_file_handles import observe_read_candidate
        observe = observe_read_candidate
    else:
        observe = select_file
    sources = tuple(observe(Path(path)) for path in paths)
    if len({(s.device, s.inode) for s in sources}) != len(sources):
        raise FileObservationError("duplicate_document_selection")
    return sources


def _literal_match_excerpt(text, query):
    """Use the same search key while displaying unchanged source characters."""
    folded_query = local_search_key(query)
    start = local_search_key(text).find(folded_query)
    if start < 0:
        raise FileObservationError("workbook_search_match_invalid")
    prefixes = range(1, len(text) + 1)

    def key_width(count):
        return len(local_search_key(text[:count]))

    first = bisect_left(prefixes, start + 1, key=key_width)
    last = bisect_left(prefixes, start + len(folded_query), key=key_width)
    left = max(0, first - 48)
    right = min(len(text), last + 1 + 48)
    return ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")


def _revision_word_paragraphs(values):
    return tuple(v for v in values if v.kind == "text"
                 and len(parts := v.location.split(":")) == 4
                 and parts[:2] == ["body", "block"]
                 and parts[2].isascii() and parts[2].isdecimal()
                 and parts[3] in ("text", "paragraph") and v.text.strip())


def _verify_revision_sources(evidence):
    for source, limit, fingerprint in evidence:
        if sha256(read_selected_bytes(source, byte_budget=limit)).hexdigest() != fingerprint:
            raise FileObservationError("selection_changed")


def _word_revision_overview(old, new):
    before, after = (_revision_word_paragraphs(doc.values) for doc in (old, new))
    _verify_revision_sources((doc.source, STRUCTURED_PREVIEW_MAX_BYTES, doc.digest) for doc in (old, new))
    lines = ["Word sürüm farkı: yalnız önizleme paragrafları.",
             "Tablolar ve önizleme dışındaki bölümler karşılaştırılmadı."]
    if not before or not after:
        return "\n".join((*lines, "Sonuç bilinmiyor; iki sürümde de okunabilir paragraf gerekli."))
    def keys(rows):
        return [normalize("NFC", " ".join(row.text.split())) for row in rows]
    matcher = SequenceMatcher(None, keys(before), keys(after), autojunk=False)
    sections = []
    for tag, i, j, k, l in matcher.get_opcodes():
        if tag != "equal":
            sections.extend((label, doc.source, row)
                            for label, doc, rows in (("Eski", old, before[i:j]), ("Yeni", new, after[k:l]))
                            for row in rows)
    if not sections:
        return "\n".join((*lines, "Okunan paragraflarda metin farkı bulunmadı."))
    lines.append(f"{len(sections)} değişiklik satırı (eski ve yeni kaynaklar ayrı sayılır).")
    shown = 0
    for label, source, row in sections:
        loc = row.location.split(":")[2]
        line = f"{label}: {display_name(source.path.name)} (bölüm {loc})\n{row.text}"
        remaining = len(sections) - shown - 1
        tail = f"{remaining} değişiklik satırı çıktı sınırı nedeniyle gösterilmedi." if remaining else ""
        if shown >= 6 or not valid_text_preview("\n".join((*lines, line, tail))):
            break
        lines.append(line)
        shown += 1
    if shown < len(sections):
        lines.append(f"{len(sections) - shown} değişiklik satırı çıktı sınırı nedeniyle gösterilmedi.")
    return "\n".join(lines)


def _pdf_revision_overview(sources, reader):
    documents = []
    lines = ["PDF s\u00fcr\u00fcm fark\u0131: yaln\u0131z okunabilir metin sat\u0131rlar\u0131.",
             "Sayfa d\u00fczeni, sat\u0131r s\u0131ras\u0131, g\u00f6rseller ve OCR kar\u015f\u0131la\u015ft\u0131r\u0131lmad\u0131."]
    for label, source in zip(("Eski", "Yeni"), sources, strict=True):
        name = display_name(source.path.name)
        try:
            doc = SelectedStructuredPreview(source, reader, whole_pdf=True).observe()
        except DocumentIsolationUnavailable:
            raise
        except FileObservationError as exc:
            if str(exc) == "selection_changed":
                raise
            lines.append(f"{label}: {name} metni tam okunamad\u0131.")
            break
        pages = len(doc.values)
        lines.append(f"{label}: {name} ({pages}/{pages} sayfa okundu).")
        documents.append(doc)

    _verify_revision_sources((doc.source, FOLDER_PDF_MAX_BYTES, doc.digest) for doc in documents)
    if len(documents) != 2:
        return "\n".join((*lines, "Kar\u015f\u0131la\u015ft\u0131rma sonucu bilinmiyor; iki PDF de tam okunmal\u0131."))

    def index(doc):
        rows = {}
        for page, value in enumerate(doc.values, 1):
            for text in value.text.splitlines():
                key = normalize("NFC", " ".join(text.split()))
                if key:
                    count, example_page, example_text = rows.get(key, (0, page, text))
                    rows[key] = (count + 1, example_page, example_text)
        return rows

    old, new = map(index, documents)
    changes = []
    for label, doc, side, other in (("Eski", documents[0], old, new), ("Yeni", documents[1], new, old)):
        for key, (count, page, text) in side.items():
            other_count = other[key][0] if key in other else 0
            if count > other_count:
                name = display_name(doc.source.path.name)
                detail = f"{label}: {name} (sayfa {page})\n{text}"
                if count > 1 or other_count:
                    detail = f"Sat\u0131r adedi: {old.get(key, (0,))[0]} \u2192 {new.get(key, (0,))[0]}. Kaynak \u00f6rne\u011fi:\n{detail}"
                changes.append(detail)
    if not changes:
        return "\n".join((*lines, "Sat\u0131r metinlerinde ve adetlerinde fark bulunmad\u0131."))
    lines.append(f"{len(changes)} farkl\u0131 sat\u0131r metni bulundu.")
    for i, detail in enumerate(changes):
        tail = f"{len(changes) - i - 1} fark g\u00f6sterilmedi."
        if i >= 6 or not valid_text_preview("\n".join((*lines, detail, tail))):
            lines.append(f"{len(changes) - i} fark \u00e7\u0131kt\u0131 s\u0131n\u0131r\u0131 nedeniyle g\u00f6sterilmedi.")
            break
        lines.append(detail)
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class SelectedRevisionComparison:
    sources: tuple[SelectedFile, SelectedFile] = field(repr=False)
    query: str = field(repr=False)
    reader: LocalStructuredPreview = field(repr=False)
    word: tuple[SelectedStructuredPreview | None, SelectedStructuredPreview | None] = field(
        default=(None, None), repr=False)

    def read(self):
        if not self.query:
            if all(source.path.suffix.casefold() == ".pdf" for source in self.sources):
                return _pdf_revision_overview(self.sources, self.reader)
            old, new = self.word
            if old is None or new is None:
                raise FileObservationError("invalid_revision_selection")
            return _word_revision_overview(old.observe(), new.observe())
        lines = ["S\u00fcr\u00fcm kar\u015f\u0131la\u015ft\u0131rmas\u0131: sadece se\u00e7ilen metin al\u0131nt\u0131lar\u0131."]
        quotes, evidence = [], []
        for index, (label, source) in enumerate(zip(("Eski", "Yeni"), self.sources, strict=True)):
            title = f"{label}: {display_name(source.path.name)}"
            word = self.word[index]
            limit = STRUCTURED_PREVIEW_MAX_BYTES if word is not None else FOLDER_PDF_MAX_BYTES
            try:
                if word is not None:
                    read = word.observe()
                    fingerprint = read.digest
                    rows = tuple((v, location) for v in read.values
                                 if (location := word_preview_location(v)) is not None
                                 and self.query in local_search_key(v.text))
                    scope = ("Yalnız Word önizlemesindeki paragraflar ve tablo hücreleri; "
                             "kalan bölümler kapsanmıyor.")
                    many = len(rows) > 1
                else:
                    raw = read_selected_bytes(source, byte_budget=limit)
                    fingerprint = sha256(raw).hexdigest()
                    result = checked_pdf_text_matches(self.reader.pdf_folder_search(raw, self.query), self.query)
                    rows = tuple((row, f"sayfa {row.location.split(':')[1]}") for row in result.matches)
                    scope = (f"{result.page_count - result.unsearched_pages}/{result.page_count} metin sayfas\u0131 okundu;"
                             f" {result.unsearched_pages} sayfa okunamad\u0131. OCR ve tablo yap\u0131s\u0131 dahil de\u011fil.")
                    many = len(rows) > 1 or result.more_matches
            except DocumentIsolationUnavailable:
                raise
            except FileObservationError as exc:
                if str(exc) == "selection_changed":
                    raise
                lines.append(f"{title}: okunamad\u0131.")
                continue
            evidence.append((source, limit, fingerprint))
            if not rows or many:
                problem = "birden fazla b\u00f6l\u00fcm e\u015fle\u015fti" if many else "se\u00e7ili ifade bulunamad\u0131"
                lines.extend((f"{title}: {problem}.", scope))
                continue
            row, location = rows[0]
            quotes.append(len(lines) + 1)
            lines.extend((f"{title} ({location})", row.text, scope))
        # Keep both source versions bound through final delivery.
        _verify_revision_sources(evidence)
        if len(quotes) != 2:
            lines.append("Kar\u015f\u0131la\u015ft\u0131rma sonucu bilinmiyor; iki do\u011frulanabilir al\u0131nt\u0131 gerekli.")
        else:
            equal = " ".join(lines[quotes[0]].split()) == " ".join(lines[quotes[1]].split())
            if equal and any(word is None for word in self.word):
                lines.append("PDF alıntıları eşleşiyor; tam maddenin aynı olup olmadığı bilinmiyor.")
            else:
                lines.append("G\u00f6sterilen al\u0131nt\u0131lardaki metin ayn\u0131." if equal else
                             "G\u00f6sterilen al\u0131nt\u0131lardaki metin farkl\u0131.")
        output = "\n".join(lines)
        if not valid_text_preview(output):
            for index in quotes:
                if len(lines[index]) > 242:
                    lines[index] = _literal_match_excerpt(lines[index], self.query)
            lines[-1] = "Karşılaştırma sonucu bilinmiyor; alıntı ekrana sığması için kısaltıldı."
            output = "\n".join(lines)
            if not valid_text_preview(output):
                raise FileObservationError("revision_comparison_output_invalid")
        return output


def select_revision_comparison(paths, focus, *, reader):
    if (type(paths) is not tuple or len(paths) != 2
            or any(not isinstance(path, (str, Path)) for path in paths)
            or type(focus) is not str or len(focus.strip()) > 160 or (focus and not focus.isprintable())
            or not isinstance(reader, LocalStructuredPreview)):
        raise FileObservationError("invalid_revision_selection")
    formats = tuple(Path(path).suffix.casefold() for path in paths)
    pdf_overview = formats == (".pdf", ".pdf") and not focus.strip() and callable(reader.pdf_folder_index)
    if (any(kind not in (".pdf", ".docx") for kind in formats)
            or (".pdf" in formats and not pdf_overview
                and (not focus.strip() or not callable(reader.pdf_folder_search)))
            or any(kind == ".docx" and not reader.supports(path)
                   for path, kind in zip(paths, formats, strict=True))):
        raise FileObservationError("invalid_revision_selection")
    sources = _observe_report_sources(paths)
    word = tuple(reader.select(path) if kind == ".docx" else None
                 for path, kind in zip(paths, formats, strict=True))
    if any(item is not None and item.source != source for item, source in zip(word, sources, strict=True)):
        raise FileObservationError("selection_changed")
    return SelectedRevisionComparison(sources, local_search_key(focus.strip()), reader, word)


@dataclass(frozen=True, slots=True)
class WorkbookRowFilter:
    conditions: tuple[tuple[str, str], ...] = field(repr=False)
    result_column: str = field(repr=False)

    def __post_init__(self):
        def valid(value):
            return type(value) is str and 0 < len(value) <= 80 and value.isprintable() and value == value.strip()
        if (not valid(self.result_column) or type(self.conditions) is not tuple or not 1 <= len(self.conditions) <= 4
                or any(type(pair) is not tuple or len(pair) != 2 or not all(valid(x) for x in pair)
                       for pair in self.conditions)
                or len({local_search_key(key) for key, _ in self.conditions}) != len(self.conditions)):
            raise FileObservationError("invalid_workbook_row_filter")


def _exact_cell_value_key(value):
    # Headings and search text are forgiving, but exact conditions must not
    # treat Turkish dotted and dotless spellings as the same row value.
    return normalize("NFC", value.strip()).replace("I", "ı").replace("İ", "i").lower()


def _filtered_workbook_rows(reads, row_filter):
    matches, failures, limits = [], [], []
    evidence = {}
    keys = tuple(local_search_key(name) for name, _ in row_filter.conditions)
    wanted = tuple(_exact_cell_value_key(value) for _, value in row_filter.conditions)
    output_key = local_search_key(row_filter.result_column)
    for doc in reads:
        if isinstance(doc, ReadFailure):
            failures.append(doc)
            continue
        uncertain = False
        sheets = tuple(dict.fromkeys(parts[2] for value in doc.values
                                     if len(parts := value.location.split(":", 3)) == 4 and parts[0] == "sheet"))
        if not sheets:
            uncertain = True
        for sheet in sheets:
            try:
                records = _xlsx_records(doc, sheet)
                headings = tuple((local_search_key(cell.text.strip()), column)
                                 for column, cell in records.pop(1, {}).items())
                header = dict(headings)
                if len(header) != len(headings) or any(key not in header for key in (*keys, output_key)):
                    raise ValueError("required_header_missing_or_ambiguous")
            except ValueError:
                uncertain = True
                continue
            columns = tuple(header[key] for key in keys)
            for row in records.values():
                terms = [row.get(column) for column in columns]
                actual = tuple(_exact_cell_value_key(cell.text) if cell and cell.kind not in ("formula", "error")
                               and cell.text.strip() else None for cell in terms)
                if any(got is not None and got != expected for got, expected in zip(actual, wanted, strict=True)):
                    continue
                result = row.get(header[output_key])
                if None in actual or result is None or result.kind in ("formula", "error") or not result.text.strip():
                    uncertain = True
                    continue
                matches.append(CitedValue(doc.source, doc.digest, result))
                evidence[doc.source, result.location] = tuple(terms)
        limits.extend((doc.source, limitation) for limitation in doc.limitations)
        if uncertain:
            limits.append((doc.source, "row_filter_evidence_missing"))
    return SearchReport(tuple(matches), tuple(failures), tuple(limits)), evidence


def _workbook_cell_location(location):
    parts = location.split(":", 2)
    if len(parts) == 3 and parts[0] == "sheet" and parts[1].isdigit():
        sheet, sep, cell = parts[2].rpartition(":")
        if sep:
            return f"{sheet}!{cell}"
    return location


@dataclass(frozen=True, slots=True)
class SelectedWorkbookSearch:
    sources: tuple[SelectedFile, ...] = field(repr=False)
    query: str = field(repr=False)
    decode: Callable[[bytes], tuple[SourceValue, ...]] = field(repr=False, compare=False)

    folder: FolderIdentity | None = field(default=None, repr=False)
    row_filter: WorkbookRowFilter | None = field(default=None, repr=False)
    index_mode: str | None = None
    index_path: Path | None = field(default=None, repr=False)

    def read(self):
        if self.index_mode is None:
            return self._read()
        from .document_index import DocumentFolderIndex
        import sqlite3

        if self.folder is None or self.index_path is None:
            raise FileObservationError("document_index_profile_unavailable")
        try:
            with DocumentFolderIndex(self.index_path, self.folder, ".xlsx") as index:
                if self.index_mode == "clear":
                    index.clear()
                    return self._read(index_cleared=True)
                return self._read(index=index)
        except sqlite3.Error as exc:
            raise FileObservationError("document_index_unavailable") from exc

    def _read(self, *, index=None, index_cleared=False):
        sources, skipped = self.sources, 0
        title = "Seçili Excel dosyalarında birebir metin araması (formüller hariç)."
        if self.folder is not None:
            files, rejected = _selected_folder_inventory(self.folder)
            candidates = tuple(file for file in files if file.path.suffix.casefold() == ".xlsx")
            skipped = max(0, len(candidates) - 8) + sum(
                Path(name).suffix.casefold() == ".xlsx" for name, _ in rejected)
            sources = candidates[:8]
            title = "Seçili klasörde Excel hücrelerinde birebir arama (alt klasörler ve formüller hariç)."
            if self.row_filter is not None:
                title = "Excel satır filtresi: tüm şartlar aynı satırda (başlıklar ilk satırda olmalı)."
            if not sources:
                notice = "\nİndeks temizlendi." if index_cleared else ""
                if skipped:
                    return f"{title}\nDurum: Kısmi; {skipped} Excel adayı atlandı. Arama sonucu bilinmiyor." + notice
                return f"{title}\nKlasörün bu düzeyinde Excel (.xlsx) dosyası yok." + notice
        reads = _read_workbooks(sources, self.decode, reject_isolation_loss=True,
                                index=index, query=self.query)
        sealed = []
        for doc in reads:
            if isinstance(doc, ReadFailure):
                sealed.append(doc)
                continue
            try:
                current = read_selected_bytes(doc.source, byte_budget=doc.source.size)
                if sha256(current).hexdigest() != doc.digest:
                    raise FileObservationError("workbook_source_changed")
            except (OSError, ValueError):
                if index is not None:
                    index.forget(doc.source.path.name)
                sealed.append(ReadFailure(doc.source, "workbook_source_changed"))
            else:
                values = doc.values if self.row_filter is not None else tuple(
                    value for value in doc.values if value.kind != "formula")
                sealed.append(DocumentRead(doc.source, doc.digest, values, doc.limitations))
        if self.folder is not None and select_folder_preview(self.folder.path) != self.folder:
            raise FileObservationError("selected_folder_changed")
        if self.row_filter is None:
            report, evidence = literal_matches(sealed, self.query), {}
        else:
            report, evidence = _filtered_workbook_rows(sealed, self.row_filter)
        lines = [title, "Durum: Tam" if report.complete and not skipped else
                 "Durum: Kısmi; bazı kaynaklar veya kanıtlar eksik."]
        if index is not None:
            lines.append(f"Yerel Excel indeksi: {index.eliminated} indeks adayı elendi; eşleşmeler özgün hücrelerden yeniden doğrulandı.")
        if index_cleared:
            lines.append("İndeks temizlendi.")
        if self.row_filter is not None:
            lines.append("Şartlar: " + "; ".join(f"{key} = {value}" for key, value in self.row_filter.conditions))
        if skipped:
            lines.append(f"{skipped} Excel adayı atlandı; bunlar için sonuç bilinmiyor.")
        labels = {source: f"[{i}] {display_name(source.path.name)}"
                  for i, source in enumerate(sources, 1)}
        lines.extend(f"{labels[failure.source]}: okunamadı; aramaya dahil değil."
                     for failure in report.failures)
        for source, limitation in report.limitations:
            if limitation == "row_filter_evidence_missing":
                lines.append(f"{labels[source]}: sütun veya satır kanıtı eksik.")
        by_source = {}
        for item in report.matches:
            by_source.setdefault(item.source, []).append(item)
        if by_source:
            lines.append(f"{len(by_source)} dosyada eşleşme; hiçbir dosya otomatik seçilmedi.")
        else:
            lines.append("Doğrulanmış eşleşme yok.")
        if self.row_filter is not None and len(report.matches) > 1:
            lines.append("Birden fazla aday ayn\u0131 \u015fartlar\u0131 kar\u015f\u0131l\u0131yor; tek sonu\u00e7 kesinle\u015fmedi.")
        # Show each source's first matching cell before spending the budget on
        # more matches from one file. Source order remains deterministic.
        balanced = (item for group in zip_longest(*by_source.values()) for item in group if item is not None)
        displayed = 0
        for item in islice(balanced, 12):
            loc = _workbook_cell_location(item.value.location)
            if self.row_filter is not None:
                original = item.value.text
                excerpt = original[:250] + ("…" if len(original) > 250 else "")
            else:
                excerpt = _literal_match_excerpt(item.value.text, self.query)
            row = f"{labels[item.source]} · {loc}: {excerpt}"
            if self.row_filter is not None:
                values = evidence[item.source, item.value.location]
                proof = "; ".join(f'{_workbook_cell_location(cell.location)}: "{cell.text}"' for cell in values)
                row += " | Ayn\u0131 sat\u0131rdaki kan\u0131t: " + proof
            notice = f"{len(report.matches)} eşleşmeden {displayed + 1} tanesi gösteriliyor."
            if not valid_text_preview("\n".join((*lines, row, notice))):
                break
            lines.append(row)
            displayed += 1
        if len(report.matches) > displayed:
            lines.append(f"{len(report.matches)} eşleşmeden {displayed} tanesi gösteriliyor.")
        output = "\n".join(lines)
        if not valid_text_preview(output):
            raise FileObservationError("workbook_search_output_invalid")
        return output


def select_workbook_search(paths, query, *, decode, row_filter=None, index_mode=None):
    if (index_mode not in (None, "use", "clear")
            or index_mode is not None and not isinstance(paths, (str, Path))
            or index_mode == "use" and row_filter is not None):
        raise FileObservationError("invalid_document_index_mode")
    if not callable(decode):
        raise FileObservationError("invalid_workbook_search")
    if row_filter is not None:
        if type(row_filter) is not WorkbookRowFilter or query != "" or not isinstance(paths, (str, Path)):
            raise FileObservationError("invalid_workbook_row_filter")
    elif type(query) is not str or not 0 < len(query.strip()) <= 160 or not query.isprintable():
        raise FileObservationError("invalid_workbook_search")
    if isinstance(paths, (str, Path)):
        return SelectedWorkbookSearch((), query.strip(), decode, select_folder_preview(paths), row_filter, index_mode)
    if (type(paths) is not tuple or not 1 <= len(paths) <= 8
            or any(not isinstance(path, (str, Path)) or Path(path).suffix.casefold() != ".xlsx"
                   for path in paths)):
        raise FileObservationError("invalid_workbook_search")
    return SelectedWorkbookSearch(_observe_report_sources(paths), query.strip(), decode)


def observe_workbook_cells(source, decode):
    if not 0 < source.size <= 64 * 1024:
        raise FileObservationError("workbook_input_budget")
    data = read_selected_bytes(source, byte_budget=source.size)
    values = decode(data)
    if (type(values) is not tuple or not 1 <= len(values) <= 512
            or any(type(v) is not SourceValue or type(v.location) is not str
                   or not 0 < len(v.location) <= 160 or not v.location.isprintable()
                   or not valid_text_preview(v.text)
                   or v.kind not in ("text", "number", "formula", "error", "boolean", "date")
                   for v in values)
            or len({v.location for v in values}) != len(values)
            or sum(len(v.text.encode("utf-8")) for v in values) > 16 * 1024):
        raise FileObservationError("workbook_response_invalid")
    return DocumentRead(source, sha256(data).hexdigest(), values)


def _read_workbooks(sources, decode, *, reject_isolation_loss=False, index=None, query=None):
    remaining = 128 * 1024
    reads = []
    for source in sources:
        if not 0 < source.size <= min(remaining, 64 * 1024):
            reads.append(ReadFailure(source, "workbook_input_budget"))
            continue
        remaining -= source.size
        try:
            if index is not None:
                digest = sha256(read_selected_bytes(source, byte_budget=source.size)).hexdigest()
                if index.misses(source.path.name, digest, (local_search_key(query),)):
                    reads.append(DocumentRead(source, digest, ()))
                    continue
            doc = observe_workbook_cells(source, decode)
            if index is not None:
                if doc.digest != digest:
                    raise FileObservationError("workbook_source_changed")
                index.remember(source.path.name, digest, tuple(local_search_key(v.text)
                               for v in doc.values if v.kind != "formula"))
            reads.append(doc)
        except DocumentIsolationUnavailable:
            if reject_isolation_loss:
                raise
            reads.append(ReadFailure(source, "workbook_unavailable"))
        except (OSError, ValueError):
            if index is not None:
                index.forget(source.path.name)
            reads.append(ReadFailure(source, "workbook_unavailable"))
    return reads


def _compare_workbooks(selection):
    return compare_keyed_tables(_read_workbooks(selection.sources, selection.decode), sheet_name=selection.sheet,
                                key_column=selection.key_column, value_column=selection.value_column)


CSV_REPORT_FILE_MAX_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CsvReportPreview:
    selection: CsvReportInput | WorkbookReportInput = field(repr=False)
    digest: str = field(repr=False)
    text: str = field(repr=False)


@dataclass(slots=True)
class CsvReportRead:
    selection: CsvReportInput | WorkbookReportInput = field(repr=False)
    preview: CsvReportPreview | None = field(default=None, init=False, repr=False)


@dataclass(frozen=True, slots=True)
class SavedCsvReport:
    identity: ContentIdentity = field(repr=False)
    preview: str = field(repr=False)


def read_saved_csv_report(saved):
    """Reopen the original report by identity and digest; display only its bounded local summary."""
    selection = saved.identity.selection
    if selection.path.suffix.casefold() != ".json" or not valid_text_preview(saved.preview):
        raise FileObservationError("saved_csv_report_invalid")
    raw = read_selected_bytes(selection, byte_budget=CSV_REPORT_FILE_MAX_BYTES)
    if sha256(raw).hexdigest() != saved.identity.digest:
        raise FileObservationError("saved_csv_report_changed")
    return saved.preview


@dataclass(slots=True)
class CsvReportSave:
    preview: CsvReportPreview = field(repr=False)
    folder: FolderIdentity = field(repr=False)
    name: str = field(repr=False)
    observed: SavedCsvReport | None = field(default=None, init=False, repr=False)

    @property
    def path(self):
        return self.folder.path / self.name


def select_csv_report_destination(path, preview):
    target = Path(path)
    if not isinstance(preview, CsvReportPreview) or not target.is_absolute() or target.suffix.casefold() != ".json":
        raise FileObservationError("csv_report_destination_required")
    return CsvReportSave(preview, select_folder_preview(target.parent), target.name)


def _calculate_csv_report(selection):
    if isinstance(selection, WorkbookReportInput):
        return _compare_workbooks(selection)
    if not isinstance(selection, CsvReportInput):
        raise FileObservationError("invalid_csv_report_selection")
    reads = read_documents(selection.sources, byte_budget=128 * 1024)
    if selection.operation is CsvOperation.COMBINE:
        return combine_csv(reads)
    if selection.operation is CsvOperation.COMPARE:
        return compare_keyed_tables(reads, key_column=selection.group_column, value_column=selection.amount_column)
    return group_csv(reads, group_column=selection.group_column,
                     amount_column=selection.amount_column, include_identical=False)


def read_csv_report_preview(binding):
    if not isinstance(binding, CsvReportRead):
        raise FileObservationError("invalid_csv_report_selection")
    binding.preview = None
    selection = binding.selection
    report = _calculate_csv_report(selection)
    has_rows = bool(report.rows if isinstance(report, CombinedCsv) else report.groups)
    if not has_rows:
        lines = ["Sonuç yok: geçerli veri satırı yok."]
    else:
        lines = ["Durum: Tam" if report.complete else "Durum: Kısmi - bazı kaynaklar veya satırlar işlenemedi."]
    if isinstance(report, KeyedComparison):
        lines.append(f"{len(report.conflicts)} farklı değer grubu. Sürüm seçilmedi; birim dönüşümü yapılmadı.")
    elif isinstance(report, CombinedCsv):
        lines.append(f"{len(report.rows)} satır, {len(report.columns)} sütun. Tekrarlar korunur; hücreler çalıştırılmaz.")
    else:
        lines.append("Birebir kopyalar bir kez sayılır.")
    key = {source: i for i, source in enumerate(selection.sources, 1)}
    for entry in report.sources:
        lines.append(f"[{key[entry.source]}] {display_name(entry.source.path.name)}: {entry.status}")
    if isinstance(report, KeyedComparison):
        lines.extend(_comparison_preview(report, key))
    elif isinstance(report, CombinedCsv):
        shown = ", ".join(_short_label(column) for column in report.columns[:8])
        if shown:
            lines.append(f"Sütunlar: {shown}" + ("…" if len(report.columns) > 8 else ""))
    else:
        for group in report.groups[:12]:
            label = _short_label(group.group)
            cited = group.evidence[-1]
            lines.append(f"{label}: {group.total} ({group.count} satır; "
                         f"örnek kaynak [{key[cited.source]}] {cited.value.location})")
        if len(report.groups) > 12:
            lines.append(f"{len(report.groups)-12} grup daha var; önizleme sınırında gösterilmedi.")
    for problem in report.problems[:12]:
        row = f" satır {problem.record}" if problem.record is not None else ""
        lines.append(f"[{key[problem.source]}]{row}: {problem.reason}")
    if len(report.problems) > 12:
        lines.append(f"{len(report.problems)-12} sorun daha var; önizleme sınırında gösterilmedi.")
    preview = "\n".join(lines)
    if not valid_text_preview(preview):
        raise FileObservationError("csv_report_preview_too_large")
    if not has_rows:
        return preview
    try:
        payload = encode_report(report, byte_budget=CSV_REPORT_FILE_MAX_BYTES)
    except FileObservationError:
        return preview
    binding.preview = CsvReportPreview(selection, payload.digest, preview)
    return preview


def _short_label(text):
    return display_name(text[:80]) + ("…" if len(text) > 80 else "")


def _comparison_preview(report, source_number):
    lines = []
    conflicts = report.conflicts
    for group in conflicts[:8]:
        variants = {}
        for row in group.rows:
            cited = row.value
            variants.setdefault((cited.value.kind, cited.value.text), cited)
        examples = "; ".join(f"{_short_label(c.value.text)} [{source_number[c.source]}] {c.value.location}"
                             for c in tuple(variants.values())[:3])
        omitted = f"; {len(variants) - 3} farklı değer daha" if len(variants) > 3 else ""
        lines.append(f"{_short_label(group.key)}: {examples}{omitted}")
    if len(conflicts) > 8:
        lines.append(f"{len(conflicts) - 8} farklı grup daha var; önizleme sınırında gösterilmedi.")
    lines.append(f"{len(report.groups)} anahtar grubu; önizlemede yalnız farklar gösteriliyor.")
    return lines


def save_csv_report(binding, *, admit):
    """Revalidate the exact preview then create and reopen, through native file effects."""
    from jarvis.windows.windows_file_effects import EffectUncertain, execute_candidate

    if not isinstance(binding, CsvReportSave):
        raise FileObservationError("csv_report_destination_required")
    binding.observed = None
    report = _calculate_csv_report(binding.preview.selection)
    change, payload = prepare_report_output(report, binding.folder, binding.name,
                                            byte_budget=CSV_REPORT_FILE_MAX_BYTES)
    if payload.digest != binding.preview.digest:
        raise FileObservationError("csv_report_sources_changed")

    def fence(actual):
        if actual != change or not admit(str(change.output_path)):
            return False
        # Recheck bounded source bytes after admission, without decoding or
        # recalculating the report while the native write fence is active.
        try:
            for entry in report.sources:
                source = entry.source
                if entry.digest is None:
                    if select_file(source.path) != source:
                        break
                elif sha256(read_selected_bytes(source, byte_budget=source.size)).hexdigest() != entry.digest:
                    break
            else:
                return True
        except FileObservationError as exc:
            raise FileObservationError("csv_report_sources_changed") from exc
        raise FileObservationError("csv_report_sources_changed")

    observed = execute_candidate(change, data=payload.data, byte_budget=CSV_REPORT_FILE_MAX_BYTES, fence=fence)
    if not report_output_matches(observed, payload):
        raise EffectUncertain("csv_report_reopen_unverified")
    binding.observed = SavedCsvReport(observed.output, binding.preview.text)
    return str(change.output_path)



@dataclass(frozen=True, slots=True)
class ReportPayload:
    data: bytes
    digest: str


def _source(selection):
    return {"path": str(selection.path), "device": selection.device,
            "inode": selection.inode, "bytes": selection.size,
            "modified_ns": selection.modified_ns, "changed_ns": selection.changed_ns}


def _report_value(report):
    return {
        "schema": 1, "complete": report.complete,
        "sources": [{"source": _source(entry.source), "digest": entry.digest,
                     "status": entry.status, "limitations": entry.limitations}
                    for entry in report.sources],
        "problems": [{"source": _source(problem.source), "record": problem.record,
                      "reason": problem.reason, "location": problem.location}
                     for problem in report.problems],
    }


def _table_report_value(report):
    return {
        **_report_value(report),
        "groups": [
            {"group": group.group, "count": group.count,
             "total": {"numerator": str(group.total.numerator),
                       "denominator": str(group.total.denominator)},
             "evidence": [{"source": _source(cited.source), "digest": cited.digest,
                           "location": cited.value.location, "text": cited.value.text}
                          for cited in group.evidence]}
            for group in report.groups],
        "duplicates": [[_source(source) for source in sources]
                       for sources in report.duplicates],
    }


def _cited(value):
    return {"source": _source(value.source), "digest": value.digest, "location": value.value.location,
            "kind": value.value.kind, "text": value.value.text}


def _comparison_value(report):
    return {
        **_report_value(report),
        "kind": "keyed_comparison", "limitations": report.limitations,
        "groups": [{"key": group.key, "key_kind": group.key_kind, "conflicting": group.conflicting,
                    "rows": [{"key": _cited(row.key), "value": _cited(row.value)} for row in group.rows]}
                   for group in report.groups],
    }


def _combined_value(report):
    source_index = {entry.source: i for i, entry in enumerate(report.sources, 1)}
    return {
        **_report_value(report), "kind": "combined_csv", "columns": report.columns,
        "rows": [{"source_index": source_index[row.source], "record": row.record,
                  "cells": [{"location": cell.location, "text": cell.text} for cell in row.cells]}
                 for row in report.rows],
    }


def encode_report(report, *, byte_budget=None):
    """Keep exact totals or aligned values with original source coordinates."""
    if isinstance(report, TableReport):
        value = _table_report_value(report)
    elif isinstance(report, KeyedComparison):
        value = _comparison_value(report)
    elif isinstance(report, CombinedCsv):
        value = _combined_value(report)
    else:
        raise ValueError("table_report_required")
    encoded = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
    for chunk in encoder.iterencode(value):
        encoded.extend(chunk.encode("utf-8"))
        if byte_budget is not None and len(encoded) >= byte_budget:
            raise FileObservationError("csv_report_output_too_large")
    encoded.extend(b"\n")
    data = bytes(encoded)
    return ReportPayload(data, sha256(data).hexdigest())


def prepare_report_output(report, folder, name, *, byte_budget):
    """A new JSON file only, never an overwrite or automatic external transfer."""
    if not isinstance(name, str) or not name.casefold().endswith(".json"):
        raise ValueError("json_output_required")
    payload = encode_report(report, byte_budget=byte_budget)
    return prepare_create(folder, name, payload.data, byte_budget=byte_budget), payload


def report_output_matches(observation, payload):
    """Domain check only; Core still needs the attempt receipt and ownership."""
    return (isinstance(observation, ChangeObservation)
            and isinstance(payload, ReportPayload)
            and observation.change.kind is ChangeKind.CREATE
            and observation.output.digest == payload.digest == sha256(payload.data).hexdigest()
            and observation.output.selection.size == len(payload.data)
            and observation.output.selection.path == observation.change.output_path
            and observation.change.digest == payload.digest
            and observation.change.size == len(payload.data))
