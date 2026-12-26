"""Bounded wire messages for the local, no-path PDF renderer."""

from base64 import b64decode
from dataclasses import dataclass, field
from json import loads, dumps
from struct import pack, unpack
from unicodedata import normalize

OCR_DIAGNOSTICS = "ocr-diagnostics.tmp"
PDF_HEADING_SCALE = 1000  # Relative vertical position, independent of preview size.


@dataclass(frozen=True, slots=True)
class PdfCommand:
    kind: str
    first: int | None = None
    last: int | None = None
    phrase: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.kind in ("find", "ocr_find") or (self.kind == "render" and self.phrase is not None):
            if type(self.phrase) is not str or not self.phrase.strip() or not self.phrase.isprintable():
                raise ValueError("enter a literal search phrase")
        if self.kind in ("find", "ocr_find"):
            if self.kind == "find" and (self.first is not None or self.last is not None):
                raise ValueError("text search uses the whole PDF")
            if self.kind == "ocr_find" and (type(self.first) is not int or type(self.last) is not int
                                             or not 1 <= self.first <= self.last):
                raise ValueError("enter a valid OCR page range")
        elif self.kind in ("read", "render"):
            if ((self.kind == "read" and self.phrase is not None) or type(self.first) is not int or type(self.last) is not int
                    or not 1 <= self.first <= self.last
                    or (self.kind == "render" and self.first != self.last)):
                raise ValueError("enter one physical PDF page or a valid range")
        else:
            raise ValueError("unknown PDF operation")


@dataclass(frozen=True, slots=True)
class PdfText:
    page_count: int
    covered_through: int
    pages: tuple[tuple[int, str], ...] = field(default=(), repr=False)
    matches: tuple[tuple[int, str], ...] = field(default=(), repr=False)
    unread: tuple[int, ...] = ()
    no_text: tuple[int, ...] = ()

    @property
    def complete(self):
        return self.covered_through == self.page_count and not self.unread


@dataclass(frozen=True, slots=True)
class PdfPreview:
    page_count: int
    page: int
    width: int
    height: int
    rgb: bytes = field(repr=False)
    marks: tuple[tuple[int, int, int, int], ...] = ()
    clause: tuple[int, int, int] | None = None
    heading_y: int | None = None


def _write(target, data):
    if target.write(data) != len(data):
        raise OSError("incomplete PDF transport write")


def write_request(target, command, source, *, source_size, max_input_bytes):
    """Send only typed options and the exact held file bytes, never a local path."""
    if (type(command) is not PdfCommand or type(source_size) is not int
            or type(max_input_bytes) is not int or not 0 < source_size <= max_input_bytes):
        raise ValueError("PDF source exceeds current transport capacity")
    header = dumps({"kind": command.kind, "first": command.first, "last": command.last,
                    "phrase": command.phrase, "sourceBytes": source_size}, ensure_ascii=False).encode()
    # A small wire-control frame limit, independent of the PDF/input resource budget.
    if len(header) > 16384:
        raise ValueError("PDF control frame is too large")
    _write(target, pack("<I", len(header)))
    _write(target, header)
    remaining = source_size
    while remaining:
        block = source.read(min(remaining, 1 << 20))
        if not block or len(block) > remaining:
            raise OSError("incomplete held PDF source")
        _write(target, block)
        remaining -= len(block)
    if source.read(1):
        raise OSError("held PDF size did not match")


def _read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            raise ValueError("truncated PDF result")
        data.extend(chunk)
    return data


def _complete_keys(value, *keys):
    if set(value) != set(keys) | {"pageCount"}:
        raise ValueError("unexpected PDF result fields")


def _pages(value, low, high, *, text=False):
    if type(value) is not list:
        raise ValueError("missing PDF source page numbers")
    numbers, result = [], []
    previous = low - 1
    for item in value:
        if text:
            if type(item) is not list or len(item) != 2 or type(item[1]) is not str:
                raise ValueError("invalid PDF page text")
            number = item[0]
        else:
            number = item
        if type(number) is not int or not previous < number <= high:
            raise ValueError("unexpected or duplicate PDF source page")
        previous = number
        numbers.append(number)
        result.append(tuple(item) if text else number)
    return tuple(result), set(numbers)


def _literal(value):
    # Match the renderer's Turkish, accent-sensitive lowercase normalization.
    return normalize("NFC", value).replace("I", "ı").replace("İ", "i").lower()


def _text(value, command, count):
    if command.kind in ("find", "ocr_find"):
        _complete_keys(value, "matches", "unread", "noText", "coveredThrough")
        first, last = (1, count) if command.kind == "find" else (command.first, command.last)
        covered = value["coveredThrough"]
        if type(covered) is not int or not first - 1 <= covered <= last <= count:
            raise ValueError("invalid PDF search coverage")
        matches, found = _pages(value["matches"], first, covered, text=True)
        unread, missed = _pages(value["unread"], first, covered)
        no_text, empty = _pages(value["noText"], first, covered)
        needle = _literal(command.phrase)
        if (found & (missed | empty) or missed & empty
                or any(needle not in _literal(text) for _, text in matches)):
            raise ValueError("PDF result does not support the literal match")
        return PdfText(count, covered, matches=matches, unread=unread, no_text=no_text)
    _complete_keys(value, "pages", "unread")
    pages, found = _pages(value["pages"], command.first, command.last, text=True)
    unread, missed = _pages(value["unread"], command.first, command.last)
    if command.last > count or found & missed or len(found | missed) != command.last - command.first + 1:
        raise ValueError("PDF range result does not cover the requested pages")
    return PdfText(count, command.last, pages=pages, unread=unread)


def _preview(value, command, count, max_pixels):
    keys = ("page", "width", "height", "rgb")
    if command.phrase is not None:
        keys += ("marks",)
        if "clause" in value:
            keys += ("clause",)
            if "heading_y" in value:
                keys += ("heading_y",)
    _complete_keys(value, *keys)
    width, height, page, rgb = (value[key] for key in ("width", "height", "page", "rgb"))
    if (type(width) is not int or type(height) is not int or type(page) is not int
            or not 1 <= page <= count or page != command.first
            or width < 1 or height < 1 or width * height > max_pixels or type(rgb) is not str):
        raise ValueError("unverified or oversized PDF source page")
    expected = 3 * width * height
    if len(rgb) != 4 * ((expected + 2) // 3):
        raise ValueError("invalid PDF bitmap length")
    data = b64decode(rgb, validate=True)
    if len(data) != expected:
        raise ValueError("invalid PDF bitmap length")
    marks = value.get("marks", [])
    if type(marks) is not list:
        raise ValueError("invalid PDF source marks")
    checked = set()
    for box in marks:
        if type(box) is not list or len(box) != 4 or any(type(n) is not int for n in box):
            raise ValueError("invalid PDF source mark coordinates")
        x0, y0, x1, y1 = box
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height) or tuple(box) in checked:
            raise ValueError("duplicate or out-of-page PDF source mark")
        checked.add(tuple(box))
    clause = None
    if "clause" in value:
        raw = value["clause"]
        if (not marks or type(raw) is not list or len(raw) != 3 or any(type(n) is not int for n in raw)
                or not 0 < raw[0] <= 999_999_999
                or not max(1, page - 1) <= raw[1] <= page <= raw[2] <= min(count, page + 1)):
            raise ValueError("invalid numbered PDF source range")
        clause = tuple(raw)
    heading_y = value.get("heading_y")
    if "heading_y" in value and (clause is None or clause[1] >= page
                                  or type(heading_y) is not int or not 0 <= heading_y < PDF_HEADING_SCALE):
        raise ValueError("invalid PDF heading anchor")
    return PdfPreview(count, page, width, height, data, tuple(map(tuple, marks)), clause, heading_y)


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate PDF result field")
    return value


def read_response(stream, command, *, max_result_bytes, max_pixels):
    """Accept one finite frame with no file, browser or execution instructions."""
    if (type(command) is not PdfCommand or type(max_result_bytes) is not int
            or type(max_pixels) is not int or max_result_bytes < 1 or max_pixels < 0):
        raise ValueError("invalid PDF response budget")
    size, = unpack("<I", _read_exact(stream, 4))
    if not 1 <= size <= max_result_bytes:
        raise ValueError("PDF result outside current output budget")
    try:
        value = loads(_read_exact(stream, size), object_pairs_hook=_object)
    except (UnicodeError, RecursionError) as error:
        raise ValueError("invalid PDF result data") from error
    if type(value) is not dict or type(value.get("pageCount")) is not int or value["pageCount"] < 1:
        raise ValueError("unverified PDF page count")
    return (_preview(value, command, value["pageCount"], max_pixels) if command.kind == "render"
            else _text(value, command, value["pageCount"]))
