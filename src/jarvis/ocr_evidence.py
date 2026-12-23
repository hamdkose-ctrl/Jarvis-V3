"""15.2 OCR domain evidence: parse the selected local engine's TSV output.

This is not an OCR process owner, scheduler, or permission boundary. Raster
generation and the isolated native engine invocation belong to the worker.
"""
from dataclasses import dataclass
from hashlib import sha256
from decimal import Decimal, InvalidOperation
import csv
import io

from .file_documents import DocumentRead, SourceValue
from .file_identity import FileObservationError, SelectedFile

_COLUMNS = ("level", "page_num", "block_num", "par_num", "line_num",
            "word_num", "left", "top", "width", "height", "conf", "text")


@dataclass(frozen=True, slots=True)
class OCRWord:
    page: int
    block: int
    paragraph: int
    line: int
    word: int
    left: int
    top: int
    width: int
    height: int
    confidence: Decimal
    text: str

    @property
    def location(self):
        return (f"page:{self.page}:ocr:block:{self.block}:paragraph:{self.paragraph}:"
                f"line:{self.line}:word:{self.word}:box:{self.left},{self.top},"
                f"{self.width},{self.height}")


def parse_tsv(raw, *, page, image_width, image_height, byte_budget, word_budget):
    """Coordinates refer to the original selected page's raster, not PDF points."""
    if any(type(n) is not int or n <= 0 for n in
           (page, image_width, image_height, byte_budget, word_budget)):
        raise FileObservationError("invalid_ocr_limits")
    if not isinstance(raw, bytes) or len(raw) > byte_budget:
        raise FileObservationError("ocr_output_budget_exceeded")
    words, seen = [], set()
    try:
        rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""),
                          delimiter="\t", quoting=csv.QUOTE_NONE)
        if tuple(next(rows, ())) != _COLUMNS:
            raise FileObservationError("invalid_ocr_header")
        for row in rows:
            if len(row) != len(_COLUMNS):
                raise FileObservationError("invalid_ocr_row")
            level, local_page, block, para, line, word, left, top, width, height = map(int, row[:10])
            if level not in (1, 2, 3, 4, 5) or local_page != 1:
                raise FileObservationError("invalid_ocr_page")
            if level != 5:
                continue
            if min(block, para, line, word, width, height) <= 0 or min(left, top) < 0:
                raise FileObservationError("invalid_ocr_coordinates")
            if left + width > image_width or top + height > image_height:
                raise FileObservationError("invalid_ocr_coordinates")
            confidence = Decimal(row[10])
            if not confidence.is_finite() or not 0 <= confidence <= 100:
                raise FileObservationError("invalid_ocr_confidence")
            key = block, para, line, word
            if key in seen:
                raise FileObservationError("duplicate_ocr_word")
            seen.add(key)
            if not row[11].strip():
                raise FileObservationError("empty_ocr_word")
            if len(words) >= word_budget:
                raise FileObservationError("ocr_word_budget_exceeded")
            words.append(OCRWord(page, block, para, line, word, left, top, width,
                                 height, confidence, row[11]))
    except FileObservationError:
        raise
    except (UnicodeError, ValueError, InvalidOperation, csv.Error) as exc:
        raise FileObservationError("invalid_ocr_output") from exc
    if not words:
        raise FileObservationError("ocr_no_text")
    return tuple(words)


def image_document(selection, image_bytes, words):
    """Bind OCR evidence to the exact observed image. Not proof of engine causality."""
    if (not isinstance(selection, SelectedFile) or not isinstance(image_bytes, bytes)
            or len(image_bytes) != selection.size or not words
            or any(not isinstance(word, OCRWord) or word.page != 1 for word in words)):
        raise FileObservationError("invalid_ocr_observation")
    return DocumentRead(selection, sha256(image_bytes).hexdigest(),
                        tuple(SourceValue(word.location, word.text) for word in words),
                        ("ocr_estimate_not_verified_transcription",
                         "ocr_boxes_are_raster_pixels"))
