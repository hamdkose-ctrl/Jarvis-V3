"""Native PDFium adapter for the existing bounded PDF request and result frames."""

from base64 import b64encode
from contextlib import closing
from ctypes import byref, c_int
from io import RawIOBase
from json import dumps, loads
from math import isfinite, sqrt
from re import compile as re_compile, IGNORECASE, MULTILINE
from struct import pack, unpack

from .pdf_protocol import OCR_DIAGNOSTICS, PDF_HEADING_SCALE, PdfCommand, _literal, _object, _read_exact, _write


def read_control(stream, maximum):
    length, = unpack("<I", _read_exact(stream, 4))
    if not 1 <= length <= 16384:
        raise ValueError("invalid PDF control length")
    fields = loads(_read_exact(stream, length), object_pairs_hook=_object)
    if type(fields) is not dict or set(fields) != {"kind", "first", "last", "phrase", "sourceBytes"}:
        raise ValueError("invalid PDF control")
    size = fields.pop("sourceBytes")
    if type(size) is not int or not 5 <= size <= maximum:
        raise ValueError("invalid PDF source length")
    offset = stream.tell()
    if stream.seek(0, 2) != offset + size:
        raise ValueError("PDF frame size mismatch")
    stream.seek(offset)
    if _read_exact(stream, 5) != b"%PDF-":
        raise ValueError("invalid PDF header")
    stream.seek(offset)
    return PdfCommand(**fields), size


class _PdfSlice(RawIOBase):
    """Bound read-only PDFium source; the control header is never visible to it."""
    def __init__(self, source, size):
        self.source = source
        self.offset = source.tell()
        self.size = size
        self.position = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        base = (0, self.position, self.size)
        if whence not in (0, 1, 2) or not 0 <= base[whence] + offset <= self.size:
            raise ValueError("PDF seek outside input")
        self.position = base[whence] + offset
        return self.position

    def readinto(self, destination):
        length = min(len(destination), self.size - self.position)
        if not length:
            return 0
        self.source.seek(self.offset + self.position)
        count = self.source.readinto(memoryview(destination)[:length])
        self.position += count
        return count


def _json(value):
    return dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def text_result(count, command, output_bytes, get_text):
    find = command.kind in ("find", "ocr_find")
    first, last = (1, count) if command.kind == "find" else (command.first, command.last)
    if last > count:
        raise ValueError("PDF page outside document")
    result = (dict(pageCount=count, coveredThrough=first - 1, matches=[], unread=[], noText=[])
              if find else dict(pageCount=count, pages=[], unread=[]))
    remaining = output_bytes - len(_json(result)) - (len(str(count)) if find else 0)
    needle = _literal(command.phrase) if find else None
    for number in range(first, last + 1):
        value = get_text(number)
        key, row = "pages", [number, value]
        if value is None:
            key, row = "unread", number
        elif find and not value:
            key, row = "noText", number
        elif find:
            if needle not in _literal(value):
                result["coveredThrough"] = number
                continue
            key = "matches"
        cost = 1 + len(_json(row))
        if not find and key == "pages" and cost > remaining:
            key, row = "unread", number
            cost = 1 + len(_json(row))
        if cost > remaining:
            if not find:
                raise ValueError("PDF range exceeds result budget")
            break
        result[key].append(row)
        remaining -= cost
        if find:
            result["coveredThrough"] = number
    return result


def _page_text(engine, document, number, maximum):
    try:
        with closing(document[number - 1]) as page, closing(page.get_textpage()) as text:
            count = text.count_chars()
            if not 0 <= count or 2 * (count + 1) > maximum:
                return None
            return text.get_text_range(0, count, errors="replace") if count else ""
    except engine.PdfiumError:
        return None


# Only document structure is parsed here, never the user's intent.
_CLAUSE_HEADING = re_compile(
    r"^[^\S\r\n]*(Madde[^\S\r\n]+([0-9]{1,9}))(?=[^\S\r\n]*[-–—\uf02d][^\S\r\n]*\S)",
    IGNORECASE | MULTILINE,
)


def _numbered_clause(pages, number, phrase):
    """Find a locally bounded numbered article; the output is source pages, not a text excerpt."""
    lines = [(n, line.strip()) for n, text in pages for line in text.splitlines()
             if line.strip() and line.strip() != str(n)]
    needle = _literal(phrase)
    hits = [i for i, (n, line) in enumerate(lines) if n == number and needle in _literal(line)]
    if len(hits) != 1 or _literal(lines[hits[0]][1]).count(needle) != 1:
        return None
    starts = [(i, int(match[2])) for i, (_, line) in enumerate(lines)
              if (match := _CLAUSE_HEADING.match(line))]
    for (start, article), (end, following) in zip(starts, starts[1:]):
        if (0 < article and following == article + 1 and start <= hits[0] < end
                and sum(n == article for _, n in starts) == 1
                and sum(n == following for _, n in starts) == 1):
            return article, lines[start][0], lines[end - 1][0]
    return None


def _clause_at(engine, document, number, phrase, budget):
    pages = []
    for n in range(max(1, number - 1), min(len(document), number + 1) + 1):
        value = _page_text(engine, document, n, budget)
        if not value:
            return None
        budget -= len(value.encode("utf-16-le"))
        pages.append((n, value))
    return _numbered_clause(pages, number, phrase)


def _source_marks(engine, page, phrase, width, height, text_budget, mark_budget, *, heading=None):
    api = engine.raw
    with closing(page.get_textpage()) as text:
        count = text.count_chars()
        if count < 1 or 2 * (count + 1) > text_budget:
            return []
        source = text.get_text_range(0, count, errors="replace")
        if heading is not None:
            spans = [m.span(1) for m in _CLAUSE_HEADING.finditer(source) if int(m[2]) == heading]
            if len(spans) != 1:
                return []
            offset, end = spans[0]
            needle = _literal(source[offset:end])
        else:
            needle = _literal(phrase)
            offset = _literal(source).find(needle)
            end = offset + len(needle)
            # Decline a mark if normalized offsets cannot be mapped back exactly.
            if (offset < 0 or len(_literal(source[:offset])) != offset
                    or _literal(source[offset:end]) != needle):
                return []
        start = len(source[:offset].encode("utf-16-le")) // 2
        tail = start + len(source[offset:end].encode("utf-16-le")) // 2 - 1
        first = api.FPDFText_GetCharIndexFromTextIndex(text, start)
        last = api.FPDFText_GetCharIndexFromTextIndex(text, tail)
        length = last - first + 1
        if not 0 <= first <= last < count or _literal(text.get_text_range(first, length)) != needle:
            return []
        rect_count = text.count_rects(first, length)
        if not 0 < rect_count <= mark_budget // len("[0,0,1,1],"):
            return []
        marks = []
        for n in range(rect_count):
            left, bottom, right, top = text.get_rect(n)
            if not all(map(isfinite, (left, bottom, right, top))):
                return []
            points = []
            for x, y in ((left, bottom), (right, top)):
                px, py = c_int(), c_int()
                if not api.FPDF_PageToDevice(page, 0, 0, width, height, 0, x, y, byref(px), byref(py)):
                    return []
                points.append((min(width, max(0, px.value)), min(height, max(0, py.value))))
            xs, ys = zip(*points)
            box = (min(xs), min(ys), max(xs), max(ys))
            if box[0] == box[2] or box[1] == box[3]:
                return []
            marks.append(box)
        return list(dict.fromkeys(marks))


def _heading_position(engine, document, clause, budget):
    article, first, _ = clause
    try:
        with closing(document[first - 1]) as page:
            boxes = _source_marks(engine, page, None, PDF_HEADING_SCALE, PDF_HEADING_SCALE,
                                  budget, budget, heading=article)
    except engine.PdfiumError:
        return None
    return boxes[0][1] if boxes else None


def _render(engine, document, number, output_bytes, pixels, phrase):
    api = engine.raw
    limit = min(pixels, (output_bytes - 128) // 4)
    if limit < 1:
        raise ValueError("PDF preview budget unavailable")
    with closing(document[number - 1]) as page:
        w, h = page.get_size()
        if not (isfinite(w) and isfinite(h) and w > 0 and h > 0):
            raise ValueError("invalid PDF page dimensions")
        scale = min(1, sqrt(limit) / sqrt(w) / sqrt(h), limit / w, limit / h)
        width, height = max(1, int(w * scale)), max(1, int(h * scale))
        if width * height > limit:
            raise ValueError("PDF preview exceeds pixel budget")
        with closing(engine.PdfBitmap.new_native(width, height, api.FPDFBitmap_BGR)) as bitmap:
            bitmap.fill_rect((255, 255, 255, 255), 0, 0, width, height)
            api.FPDF_RenderPageBitmap(bitmap, page, 0, 0, width, height, 0, 0)
            rgb = bytearray(3 * width * height)
            for y in range(height):
                start = y * 3 * width
                row = bytes(bitmap.buffer[y * bitmap.stride:y * bitmap.stride + 3 * width])
                rgb[start:start + 3 * width:3] = row[2::3]
                rgb[start + 1:start + 3 * width:3] = row[1::3]
                rgb[start + 2:start + 3 * width:3] = row[0::3]
        result = dict(pageCount=len(document), page=number, width=width, height=height,
                      rgb="")
        if phrase is not None:
            result["marks"] = []
            space = output_bytes - len(_json(result)) - 4 * ((len(rgb) + 2) // 3) + 2
            try:
                marks = _source_marks(engine, page, phrase, width, height, output_bytes, space)
            except engine.PdfiumError:
                marks = []
            if len(_json(marks)) <= space:
                result["marks"] = marks
    if result.get("marks"):
        clause = _clause_at(engine, document, number, phrase, output_bytes)
        if clause is not None and len(_json(result["marks"])) + len(_json(clause)) + len(',"clause":') <= space:
            result["clause"] = clause
            if clause[1] < number:
                anchor = _heading_position(engine, document, clause, output_bytes)
                if (anchor is not None and len(_json(result)) + 4 * ((len(rgb) + 2) // 3)
                        + len(',"heading_y":') + len(str(anchor)) <= output_bytes):
                    result["heading_y"] = anchor
    result["rgb"] = b64encode(rgb).decode("ascii")
    return result


def _ocr_text(engine, document, recognizer, number, pixels):
    # 150 DPI is the measured pilot configuration; never silently downsample.
    dpi = 150
    with closing(document[number - 1]) as page:
        w, h = page.get_size()
        if not (isfinite(w) and isfinite(h) and w > 0 and h > 0 and w <= pixels and h <= pixels):
            return None
        width, height = max(1, int(w * dpi / 72)), max(1, int(h * dpi / 72))
        if width * height > pixels:
            return None
        api = engine.raw
        with closing(engine.PdfBitmap.new_native(width, height, api.FPDFBitmap_Gray)) as bitmap:
            bitmap.fill_rect((255, 255, 255, 255), 0, 0, width, height)
            api.FPDF_RenderPageBitmap(bitmap, page, 0, 0, width, height, 0, 0)
            image = bytes(bitmap.buffer)
            recognizer.SetImageBytes(image, width, height, 1, bitmap.stride)
        try:
            recognizer.SetSourceResolution(dpi)
            return " ".join(recognizer.GetUTF8Text().split())
        finally:
            recognizer.Clear()


def _ocr_search(engine, document, command, output_bytes, pixels):
    from os import environ
    from pathlib import Path

    environ["OMP_THREAD_LIMIT"] = "1"
    import tesserocr

    model = Path(__file__).resolve().parents[1] / "ocr-tessdata"
    with tesserocr.PyTessBaseAPI(path=str(model), lang="tur",
                                 oem=tesserocr.OEM.LSTM_ONLY, psm=tesserocr.PSM.AUTO) as recognizer:
        # Tesseract cannot write to the detached stderr on some Windows 10 hosts.
        # This fixed job-private sink is never included in the result or saved.
        if not recognizer.SetVariable("debug_file", OCR_DIAGNOSTICS):
            raise OSError("OCR diagnostics unavailable")

        def page(number):
            try:
                return _ocr_text(engine, document, recognizer, number, pixels)
            except engine.PdfiumError:
                return None

        return text_result(len(document), command, output_bytes, page)


def native_response(stream, target, input_bytes, output_bytes, pixels):
    import pypdfium2 as engine

    command, size = read_control(stream, input_bytes)
    with closing(_PdfSlice(stream, size)) as source, closing(engine.PdfDocument(source)) as document:
        count = len(document)
        if count < 1 or (command.last is not None and command.last > count):
            raise ValueError("unavailable PDF page")
        if command.kind == "render":
            result = _render(engine, document, command.first, output_bytes, pixels, command.phrase)
        elif command.kind == "ocr_find":
            result = _ocr_search(engine, document, command, output_bytes, pixels)
        else:
            result = text_result(count, command, output_bytes,
                                 lambda number: _page_text(engine, document, number, output_bytes))
    response = _json(result)
    if not 0 < len(response) <= output_bytes:
        raise ValueError("PDF result exceeds output budget")
    _write(target, pack("<I", len(response)))
    _write(target, response)


def main():
    from pathlib import Path
    from sys import argv

    if len(argv) != 4:
        return 2
    try:
        limits = tuple(int(x) for x in argv[1:])
        if not all(limit >= 1 for limit in limits):
            return 2
        with Path("request.bin").open("rb") as source, Path("result.bin").open("wb") as output:
            native_response(source, output, *limits)
        return 0
    except Exception:
        # The guest never emits document content as diagnostic output.
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
