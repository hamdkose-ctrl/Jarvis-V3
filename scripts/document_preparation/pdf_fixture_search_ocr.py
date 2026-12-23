"""Bounded, opt-in OCR completion of a selected PDF in the offline fixture."""
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
import re

from codec_protocol import digest
from jarvis.file_documents import (FileObservationError, SourceValue, checked_pdf_index_pages,
                                   PDF_INDEX_TEXT_BYTES, ocr_search_key as _search_key)
from wasm_preview_session import (PdfFixtureSearchResult, parse_pdf_search_result,
                                  pdf_ocr_candidate_pages, pdf_ocr_rasters)

OCR_PAGE_LIMIT = 3
_WORD = re.compile(r"page:([0-9]+):ocr:block:([0-9]+):paragraph:([0-9]+):line:([0-9]+):word:([0-9]+):box:[0-9,]+")


def _ocr_lines(page, values):
    if not values:
        raise FileObservationError("ocr_no_text")
    lines = defaultdict(list)
    for word in values:
        match = _WORD.fullmatch(word.location)
        if (not match or int(match[1]) != page or word.kind != "ocr"
                or not word.text.isprintable()):
            raise FileObservationError("ocr_wrong_page_evidence")
        lines[match[2], match[3], match[4]].append((int(match[5]), word.text))
    return tuple(" ".join(text for _, text in sorted(words)) for words in lines.values())


def _ocr_excerpt(lines, query):
    needle = _search_key(query)
    for line in lines:
        index = _search_key(line).find(needle)
        if index >= 0:
            start = max(0, index - 32)
            excerpt = line[start:start + 240].strip()
            if needle in _search_key(excerpt):
                return excerpt
            raise FileObservationError("ocr_excerpt_unavailable")
    return None


def merge_ocr_search(base, candidates, query, read_page, *, full=False, cancelled=None, progress=None,
                     index_pages=None, only_pages=None):
    matches = {int(item.location.split(":")[1]): item for item in base.matches}
    if (tuple(sorted(set(candidates))) != candidates or len(candidates) > base.unsearched_pages
            or any(type(p) is not int or not 1 <= p <= base.page_count or p in matches for p in candidates)):
        raise FileObservationError("preview_source_mismatch")
    unsearched = base.unsearched_pages
    pages = candidates if full else candidates[:OCR_PAGE_LIMIT]
    if only_pages is not None:
        if (not full or len(candidates) != base.page_count or base.unsearched_pages != base.page_count
                or not only_pages or tuple(sorted(set(only_pages))) != only_pages
                or any(type(page) is not int or page not in candidates for page in only_pages)):
            raise FileObservationError("ocr_index_coverage_changed")
        pages = only_pages
    total = len(pages) if only_pages is not None else base.page_count
    if progress is not None:
        progress(base.page_count - unsearched, total)
    collecting = index_pages is not None and full and len(candidates) == base.page_count == base.unsearched_pages
    captured, captured_bytes = [], 0
    for page in pages:
        if cancelled is not None and cancelled():
            break
        try:
            lines = _ocr_lines(page, read_page(page))
            excerpt = _ocr_excerpt(lines, query)
        except FileObservationError:
            continue
        unsearched -= 1
        if collecting:
            text = "\n".join(lines)
            captured_bytes += len(text.encode("utf-8"))
            if len(text) > 16384 or captured_bytes > PDF_INDEX_TEXT_BYTES:
                collecting = False
                captured.clear()
            else:
                captured.append(text)
        if progress is not None:
            progress(base.page_count - unsearched, total)
        if excerpt is not None:
            matches[page] = SourceValue(f"page:{page}:ocr", excerpt, "text")
    if collecting and not unsearched and not (cancelled and cancelled()):
        try:
            index_pages.extend(checked_pdf_index_pages(tuple(captured)))
        except FileObservationError:
            pass
    ordered = tuple(matches[page] for page in sorted(matches))
    return PdfFixtureSearchResult(ordered[:12], base.page_count, unsearched,
                                  base.more_matches or len(ordered) > 12)


def complete_pdf_ocr(lab, data, query, rows, flags, *, full=False, cancelled=None, progress=None, index_pages=None, only_pages=None):
    """Never called by the normal reader or with unapproved directories."""
    from codec_protocol import ProbeProtocolError
    from windows_job_probe import JobFailure

    base = parse_pdf_search_result(rows, flags, query)
    candidates = pdf_ocr_candidate_pages(flags, base)
    if not candidates:
        if only_pages is not None:
            raise FileObservationError("ocr_index_coverage_changed")
        return rows, flags
    root = Path(lab)
    from sandbox_ocr_package import observe_pdf_raster_ocr, prepare_fixture_ocr
    try:
        prefix = prepare_fixture_ocr(root / "assets")
    except FileObservationError:
        return rows, flags
    # Only enabled by an explicitly prepared offline Sandbox. Image rasters
    # and OCR results remain bound to the selected bytes and physical page.
    identity = digest(data)

    def read_page(page):
        try:
            raster = render(page)
            if raster.source_digest != identity or raster.page != page:
                raise FileObservationError("ocr_wrong_page_evidence")
            result = observe_pdf_raster_ocr(root, prefix, raster)
            if result.digest != identity:
                raise FileObservationError("ocr_wrong_source_evidence")
            return result.values
        except (OSError, ProbeProtocolError, JobFailure) as error:
            raise FileObservationError("ocr_fixture_failed") from error
    with pdf_ocr_rasters(root, data, full=full) as render:
        combined = merge_ocr_search(base, candidates, query, read_page,
                                    full=full, cancelled=cancelled, progress=progress, index_pages=index_pages, only_pages=only_pages)
    final = [flags[0], flags[1], f"unsearched:{combined.unsearched_pages}"]
    if combined.more_matches:
        final.append("more_matches")
    return [asdict(value) for value in combined.matches], final


def lightweight_pdf_search(guest, xlsx_module, selection, query, *, full=False,
                           cancelled=None, progress=None, index_path=None):
    """Search one selected document with the existing bounded reader and OCR."""
    from jarvis.file_documents import DocumentIsolationUnavailable, read_selected_bytes
    from jarvis.pdf_raster import PageRaster
    from jarvis.windows_file_effects import observe_read_candidate
    from probe_staging import temporary_reader_scope
    from sandbox_ocr_package import observe_raster_ocr, prepare_fixture_ocr
    from wasm_preview_session import (_preview_reader, pdf_search_rows, render_pdf_search_result,
                                      stage_selected_preview_runtime, PDF_FULL_OCR_INPUT_BUDGET,
                                      PDF_SEARCH_INPUT_BUDGET)
    if index_path is not None:
        raise FileObservationError("ocr_index_unavailable")
    stop = "Tarama durduruldu."
    if cancelled is not None and cancelled():
        return stop
    budget = PDF_FULL_OCR_INPUT_BUDGET if full else PDF_SEARCH_INPUT_BUDGET
    data = read_selected_bytes(selection, byte_budget=budget)
    identity = digest(data)

    def stage(target):
        stage_selected_preview_runtime(guest, target, xlsx_module=xlsx_module)
        if not full:
            return
        for leaf, pin, limit in (
            ("ocr-fixture-manifest.json", "c86071c3162d905387ab4946e7c2d9f85d9c00ef368e60d9ec3262e7f1c3293a", 32768),
            ("ocr-fixture.zip", "9d1757a2a219141cda428891e07de61d43b2a44cd566a136d64bd7186fb52b6f", 8 * 1024 * 1024),
        ):
            candidate = observe_read_candidate(Path(guest) / "assets" / leaf)
            payload = read_selected_bytes(candidate, byte_budget=limit)
            if digest(payload) != pin:
                raise FileObservationError("unverified_fixture_ocr_package")
            with (target / leaf).open("xb") as out:
                out.write(payload)
        prepare_fixture_ocr(target)

    try:
        with temporary_reader_scope(stage) as (runtime, workspace, profile):
            node = runtime / "node.exe"
            rows, flags = pdf_search_rows(node, runtime, data, query, full=full,
                                          appcontainer_profile=profile, approved_root=workspace)
            result = parse_pdf_search_result(rows, flags, query)
            candidates = pdf_ocr_candidate_pages(flags, result) if full else ()
            if candidates:
                with _preview_reader(node, runtime, "pdf", data, appcontainer_profile=profile,
                                     approved_root=workspace) as (render, _, _):
                    def read_page(number):
                        width, height, png = render((str(number), "ocr"), full=True, raster=True)
                        raster = PageRaster(selection, identity, number, width, height, png)
                        proof = observe_raster_ocr(node, workspace, profile, runtime / "ocr", raster)
                        if proof.digest != identity:
                            raise FileObservationError("ocr_wrong_source_evidence")
                        return proof.values
                    result = merge_ocr_search(result, candidates, query, read_page, full=True,
                                              cancelled=cancelled, progress=progress)
    except OSError as exc:
        raise DocumentIsolationUnavailable("selected_preview_isolation_unavailable") from exc
    if read_selected_bytes(selection, byte_budget=budget) != data:
        raise FileObservationError("selection_changed")
    label = stop + "\n" if cancelled is not None and cancelled() and result.unsearched_pages else ""
    return label + render_pdf_search_result(result)
