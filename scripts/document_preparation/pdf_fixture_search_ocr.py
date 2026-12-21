"""Bounded, opt-in OCR completion of a selected PDF in the offline fixture."""
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
import re
import unicodedata

from codec_protocol import digest
from jarvis.file_documents import FileObservationError, SourceValue
from jarvis.windows_file_effects import observe_read_candidate
from wasm_preview_session import (PDF_FULL_OCR_INPUT_BUDGET, PDF_SEARCH_INPUT_BUDGET, PdfFixtureSearchResult,
                                  parse_pdf_search_result, pdf_ocr_candidate_pages)

OCR_PAGE_LIMIT = 3
_WORD = re.compile(r"page:([0-9]+):ocr:block:([0-9]+):paragraph:([0-9]+):line:([0-9]+):word:([0-9]+):box:[0-9,]+")


def _search_key(text):
    return unicodedata.normalize("NFC", text).lower().replace("i\u0307", "i").replace("\u0131", "i")


def _ocr_excerpt(page, values, query):
    if not values:
        raise FileObservationError("ocr_no_text")
    lines = defaultdict(list)
    for word in values:
        match = _WORD.fullmatch(word.location)
        if (not match or int(match[1]) != page or word.kind != "ocr"
                or not word.text.isprintable()):
            raise FileObservationError("ocr_wrong_page_evidence")
        lines[match[2], match[3], match[4]].append((int(match[5]), word.text))
    needle = _search_key(query)
    for words in lines.values():
        line = " ".join(text for _, text in sorted(words))
        index = _search_key(line).find(needle)
        if index >= 0:
            start = max(0, index - 32)
            excerpt = line[start:start + 240].strip()
            if needle in _search_key(excerpt):
                return excerpt
            raise FileObservationError("ocr_excerpt_unavailable")
    return None


def merge_ocr_search(base, candidates, query, read_page, *, full=False, cancelled=None, progress=None):
    matches = {int(item.location.split(":")[1]): item for item in base.matches}
    if (tuple(sorted(set(candidates))) != candidates or len(candidates) > base.unsearched_pages
            or any(type(p) is not int or not 1 <= p <= base.page_count or p in matches for p in candidates)):
        raise FileObservationError("preview_source_mismatch")
    unsearched = base.unsearched_pages
    if progress is not None:
        progress(base.page_count - unsearched, base.page_count)
    pages = candidates if full else candidates[:OCR_PAGE_LIMIT]
    for page in pages:
        if cancelled is not None and cancelled():
            break
        try:
            excerpt = _ocr_excerpt(page, read_page(page), query)
        except FileObservationError:
            continue
        unsearched -= 1
        if progress is not None:
            progress(base.page_count - unsearched, base.page_count)
        if excerpt is not None:
            matches[page] = SourceValue(f"page:{page}:ocr", excerpt, "text")
    ordered = tuple(matches[page] for page in sorted(matches))
    return PdfFixtureSearchResult(ordered[:12], base.page_count, unsearched,
                                  base.more_matches or len(ordered) > 12)


def complete_pdf_ocr(lab, data, query, rows, flags, *, full=False, cancelled=None, progress=None):
    """Never called by the normal reader or with unapproved directories."""
    from probe_codec import ProbeProtocolError, probe_raster
    from probe_ocr import _observe_image
    from probe_staging import staging_directory
    from windows_job_probe import JobFailure

    base = parse_pdf_search_result(rows, flags, query)
    candidates = pdf_ocr_candidate_pages(flags, base)
    if not candidates:
        return rows, flags
    root = Path(lab)
    from sandbox_ocr_package import prepare_fixture_ocr
    try:
        prefix = prepare_fixture_ocr(root / "assets")
    except FileObservationError:
        return rows, flags
    engine = prefix / "bin" / "tesseract.exe"
    tessdata = prefix / "lang"
    profile = "Jarvis.Readers.Fixture"
    approved = root / "approved"
    # Only enabled by an explicitly prepared offline Sandbox. Image rasters
    # and OCR results remain bound to the selected bytes and physical page.
    identity = digest(data)
    budget = PDF_FULL_OCR_INPUT_BUDGET if full else PDF_SEARCH_INPUT_BUDGET

    def read_page(page):
        try:
            raster = probe_raster(selected, page=page, dpi=144, input_budget=budget,
                                  pixel_budget=2_000_000, png_budget=1_000_000,
                                  memory_bytes=512 * 1024 * 1024, timeout_ms=3500, fit_for_ocr=True,
                                  appcontainer_profile=profile, approved_root=approved)
            if raster.source_digest != identity or raster.page != page:
                raise FileObservationError("ocr_wrong_page_evidence")
            result = _observe_image(selected, raster.png, raster.width, raster.height,
                                    engine=engine, tessdata=tessdata, raster=raster,
                                    input_budget=budget, output_budget=80000, word_budget=200,
                                    timeout=4, memory_bytes=512 * 1024 * 1024,
                                    profile=profile, approved_root=approved)
            if result.digest != identity:
                raise FileObservationError("ocr_wrong_source_evidence")
            return result.values
        except (OSError, ProbeProtocolError, JobFailure) as error:
            raise FileObservationError("ocr_fixture_failed") from error
    with staging_directory(profile, approved) as staged:
        source = staged / "selected.pdf"
        with source.open("xb") as output:
            output.write(data)
        selected = observe_read_candidate(source)
        combined = merge_ocr_search(base, candidates, query, read_page,
                                    full=full, cancelled=cancelled, progress=progress)
    final = [flags[0], flags[1], f"unsearched:{combined.unsearched_pages}"]
    if combined.more_matches:
        final.append("more_matches")
    return [asdict(value) for value in combined.matches], final
