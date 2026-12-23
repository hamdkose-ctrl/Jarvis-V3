"""Opt-in Windows synthetic-document preview through the existing Jarvis session."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from shutil import copyfileobj
from stat import S_ISREG
from tempfile import TemporaryFile
import json
import re

from jarvis.document_runtime.codec_protocol import ProbeProtocolError, decode_raster_response, decode_response, digest
from jarvis.document_runtime.prepare_wasm_readers import ASSETS
from jarvis.document_runtime.isolated_workspace import approved_directory, isolation_root, staging_directory
from jarvis.document_runtime.windows_job import JobFailure, run_job

from jarvis.document_conversion import OFFICE_PDF_MAX_BYTES, PDF_PNG_MAX_BYTES, PDF_PNG_MAX_PIXELS
from jarvis.documents.pdf_raster import PageRaster
from jarvis.file_documents import (LocalStructuredPreview, PdfTextMatches as PdfFixtureSearchResult,
                                   SourceValue, PDF_INDEX_RECEIPT_BYTES, PDF_INDEX_TEXT_BYTES,
                                   checked_pdf_index_pages, checked_pdf_page_range, read_selected_bytes)
from jarvis.file_identity import FileObservationError, SelectedFile
from jarvis.documents.structured_documents import StructuredLimits, _office_preflight
from jarvis.windows_file_handles import observe_read_candidate


HERE = Path(__file__).resolve().parent
INPUT_BUDGET = 64 * 1024
PDF_SEARCH_INPUT_BUDGET = 2 * 1024 * 1024
PDF_FULL_OCR_INPUT_BUDGET = 16 * 1024 * 1024
PDF_SEARCH_PAGE_LIMIT = 200
OUTPUT_BUDGET = 16 * 1024
# Source-built developer bundle from the pinned docx-rs revision; never fetched at runtime.
DOCX_WASM_SHA256 = "ba9ed4ac3fcb40c7d92d4226f3a3ca0f363c298b8da555c9f6d040f59321a169"
DOCX_LOCATION = re.compile(r"body:block:[1-9][0-9]{0,5}:(?:paragraph|row:[1-9][0-9]{0,5}:column:[1-9][0-9]{0,5})")


class _WordFixturePreview(LocalStructuredPreview):
    def supports(self, path):
        return super().supports(path) or Path(path).suffix.casefold() == ".docx"


def _column_label(n):
    result = ""
    while n:
        n, remainder = divmod(n - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _verified_module(root, kind):
    selection = observe_read_candidate(root / (kind + ".wasm"))
    module = read_selected_bytes(selection, byte_budget=8 * 1024 * 1024)
    expected = DOCX_WASM_SHA256 if kind == "docx" else ASSETS[kind].wasm_sha256
    if sha256(module).hexdigest() != expected:
        raise FileObservationError("unverified_preview_module")
    return module


NODE_SHA256 = "f5109dc868ec38703ad8f305e0aceece717cb60d4889873f434017af4e96cccb"
READER_BUNDLE_SHA256 = "51c57eede77764346dc65d2b64bec945b3045850deba4d98d7e97456fd7535f8"
READER_BOOTSTRAP = r"""
const fs = require('node:fs'), crypto = require('node:crypto'), vm = require('node:vm');
if (!process.permission || process.permission.has('net')) process.exit(21);
const [digest, ...args] = process.argv.slice(1);
const fd = fs.openSync('reader.bundle.cjs', 'r');
const data = Buffer.alloc(65537);
let length = 0;
try {
  while (length < data.length) {
    const count = fs.readSync(fd, data, length, data.length - length);
    if (!count) break;
    length += count;
  }
} finally { fs.closeSync(fd); }
const bundle = data.subarray(0, length);
if (!length || length === data.length || crypto.createHash('sha256').update(bundle).digest('hex') !== digest)
  process.exit(22);
const holder = {exports: {}};
// Only the fixed, verified application bundle is compiled. Document bytes
// are always separate input data. OS and Node permissions enforce isolation.
vm.compileFunction(bundle.toString('utf8'), ['module'], {filename: 'verified-reader-bundle'})(holder);
const allowed = Object.freeze({'node:fs': fs, 'node:crypto': crypto, 'node:zlib': require('node:zlib')});
const loaded = new Map();
function load(name) {
  if (Object.hasOwn(allowed, name)) return allowed[name];
  if (loaded.has(name)) return loaded.get(name).exports;
  if (!Object.hasOwn(holder.exports, name)) throw Error('unapproved_local_reader_module');
  const module = {exports: {}};
  loaded.set(name, module);
  holder.exports[name](load, module, module.exports);
  return module.exports;
}
process.argv = [process.argv[0], 'verified-reader-bundle', ...args];
load('main');
"""


def _verified_reader_bundle():
    """Deterministically assemble only the fixed, reviewed fixture source modules."""
    modules = (
        ("main", "wasm_preview_child.cjs"),
        ("./pdfium_wasm_reader.cjs", "pdfium_wasm_reader.cjs"),
        ("./xlsx_wasm_reader.cjs", "xlsx_wasm_reader.cjs"),
        ("./docx_wasm_reader.cjs", "docx_wasm_reader.cjs"),
    )
    bundle = ("module.exports = {" + ",".join(
        json.dumps(key) + ": function(require,module,exports){\n"
        + (HERE / leaf).read_text(encoding="utf-8") + "\n}"
        for key, leaf in modules) + "};\n").encode("utf-8")
    if len(bundle) > 65536 or sha256(bundle).hexdigest() != READER_BUNDLE_SHA256:
        raise FileObservationError("unverified_reader_bundle")
    return bundle


@contextmanager
def _preview_reader(node, assets, kind, data, *, query=None, appcontainer_profile=None, approved_root=None):
    """Stage one set of verified inputs; each invocation gets a fresh receipt."""
    try:
        with staging_directory(appcontainer_profile, approved_root) as root:
            package, source, module = root / "reader.bundle.cjs", root / "input.bin", root / (kind + ".wasm")
            module.write_bytes(_verified_module(assets, kind))
            source.write_bytes(data)
            package.write_bytes(_verified_reader_bundle())
            readable = (package, source, module)
            if query is not None:
                query_file = root / "query.txt"
                query_file.write_bytes(query)
                readable += (query_file,)
            identity = digest(data)

            def read(selector, *, full=False, raster=False, alternatives=False, geometry=False, indexing=False):
                mode = ("pdf-full-ocr" if full else "pdf-search") if query is not None else kind
                if alternatives:
                    mode = "pdf-alternatives"
                if geometry:
                    mode = "pdf-geometry"
                if indexing:
                    mode = "pdf-index"
                receipt = root / "preview.json"
                outputs = (receipt,)
                if raster:
                    mode = "pdf-render-full" if full else "pdf-render"
                    outputs += (root / "raster.png",)
                args = ("--permission", *(f"--allow-fs-read={path}" for path in readable),
                        *(f"--allow-fs-write={path}" for path in outputs), "-e", READER_BOOTSTRAP,
                        READER_BUNDLE_SHA256, mode, *selector)
                try:
                    if run_job(node, args, cwd=root, memory_bytes=192 * 1024 * 1024,
                               timeout_ms=10000 if indexing else 7500 if geometry else 3000, fresh_environment=True,
                               appcontainer_profile=appcontainer_profile) != 0:
                        raise FileObservationError("preview_child_failed")
                    output = observe_read_candidate(receipt)
                    if geometry:
                        payload = json.loads(read_selected_bytes(output, byte_budget=2 * 1024 * 1024))
                        if (type(payload) is not dict or set(payload) != {"source_sha256", "pages", "total"}
                                or payload["source_sha256"] != identity):
                            raise FileObservationError("preview_source_mismatch")
                        return payload
                    if raster:
                        evidence = read_selected_bytes(output, byte_budget=4096)
                        png = read_selected_bytes(observe_read_candidate(outputs[1]), byte_budget=PDF_PNG_MAX_BYTES)
                        width, height = decode_raster_response(evidence, png, source_digest=identity,
                                                              page=int(selector[0]), pixel_budget=PDF_PNG_MAX_PIXELS,
                                                              png_budget=PDF_PNG_MAX_BYTES)
                        return width, height, png
                    budget = PDF_INDEX_RECEIPT_BYTES if indexing else OUTPUT_BUDGET
                    evidence = read_selected_bytes(output, byte_budget=budget)
                    return decode_response(evidence, source_digest=identity,
                                           output_budget=budget, value_budget=200 if indexing else 32,
                                           character_budget=PDF_INDEX_TEXT_BYTES if indexing else 8192,
                                           allow_empty=query is not None)
                except (OSError, ProbeProtocolError, JobFailure) as error:
                    raise FileObservationError("preview_child_failed") from error
                finally:
                    for output_path in outputs:
                        output_path.unlink(missing_ok=True)

            yield read, source, identity
    except (OSError, ProbeProtocolError, JobFailure) as error:
        raise FileObservationError("preview_child_failed") from error


def _preview_rows(node, assets, kind, data, selector, *, query=None, full=False, raster=False,
                  appcontainer_profile=None, approved_root=None):
    with _preview_reader(node, assets, kind, data, query=query,
                         appcontainer_profile=appcontainer_profile, approved_root=approved_root) as (read, _, _):
        return read(selector, full=full, raster=raster)


def stage_selected_preview_runtime(guest, destination, *, xlsx_module=None):
    """Take an allowlisted snapshot for a private, empty staging directory."""
    guest = approved_directory(guest)
    destination = approved_directory(destination)
    if any(destination.iterdir()):
        raise FileObservationError("preview_runtime_destination_not_empty")
    assets = approved_directory(guest / "assets")
    modules = {kind + ".wasm": _verified_module(assets, kind) for kind in ("pdf", "docx")}
    if xlsx_module is None:
        modules["xlsx.wasm"] = _verified_module(assets, "xlsx")
    else:
        xlsx = read_selected_bytes(observe_read_candidate(xlsx_module), byte_budget=8 * 1024 * 1024)
        if sha256(xlsx).hexdigest() != ASSETS["xlsx"].wasm_sha256:
            raise FileObservationError("unverified_preview_module")
        modules["xlsx.wasm"] = xlsx
    modules["reader.bundle.cjs"] = _verified_reader_bundle()
    node = approved_directory(guest / "bin") / "node.exe"
    try:
        info = node.lstat()
        remaining = info.st_size
        if (not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or not 0 < remaining <= 112 * 1024 * 1024):
            raise FileObservationError("unverified_preview_node")
        check = sha256()
        with node.open("rb") as source, TemporaryFile() as snapshot:
            while remaining:
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    raise FileObservationError("unverified_preview_node")
                remaining -= len(block)
                check.update(block)
                snapshot.write(block)
            if source.read(1) or check.hexdigest() != NODE_SHA256:
                raise FileObservationError("unverified_preview_node")
            snapshot.seek(0)
            with (destination / "node.exe").open("xb") as target:
                copyfileobj(snapshot, target, 1024 * 1024)
        for name, data in modules.items():
            with (destination / name).open("xb") as output:
                output.write(data)
    except OSError as exc:
        raise FileObservationError("preview_runtime_snapshot_failed") from exc


def _fixture_runtime(node, assets):
    node = Path(node)
    if not node.is_absolute() or node.name.casefold() != "node.exe" or not node.is_file():
        raise ValueError("explicit_local_node_required")
    return node, approved_directory(assets)


def render_pdf_fixture(lab, selection, page, *, full=False, for_ocr=False):
    """Return one source-bound raster from the verified offline child."""
    if (not isinstance(selection, SelectedFile) or selection.path.suffix.casefold() != ".pdf"
            or type(page) is not int or not 1 <= page <= (200 if for_ocr else 100)
            or type(full) is not bool or type(for_ocr) is not bool or (full and not for_ocr)):
        raise ProbeProtocolError("invalid_pdf_raster_request")
    lab = Path(lab)
    node, assets = _fixture_runtime(lab / "bin/node.exe", lab / "assets")
    budget = PDF_FULL_OCR_INPUT_BUDGET if full else PDF_SEARCH_INPUT_BUDGET
    raw = read_selected_bytes(selection, byte_budget=budget)
    width, height, png = _preview_rows(node, assets, "pdf", raw, (str(page), "ocr" if for_ocr else "page"),
                                      full=full, raster=True, appcontainer_profile="Jarvis.Readers.Fixture",
                                      approved_root=lab / "approved")
    if read_selected_bytes(selection, byte_budget=budget) != raw:
        raise ProbeProtocolError("original_source_changed")
    return PageRaster(selection, digest(raw), page, width, height, png)


@contextmanager
def pdf_ocr_rasters(lab, data, *, full=False):
    """Bind each raster to one staged snapshot; recheck before publishing results."""
    budget = PDF_FULL_OCR_INPUT_BUDGET if full is True else PDF_SEARCH_INPUT_BUDGET
    if type(full) is not bool or type(data) is not bytes or not 1 <= len(data) <= budget:
        raise FileObservationError("invalid_preview_input")
    lab = Path(lab)
    node, assets = _fixture_runtime(lab / "bin/node.exe", lab / "assets")
    with _preview_reader(node, assets, "pdf", data, appcontainer_profile="Jarvis.Readers.Fixture",
                         approved_root=lab / "approved") as (read, source, identity):
        selected = observe_read_candidate(source)

        def render(page):
            if type(page) is not int or not 1 <= page <= PDF_SEARCH_PAGE_LIMIT:
                raise FileObservationError("invalid_pdf_raster_request")
            width, height, png = read((str(page), "ocr"), full=full, raster=True)
            return PageRaster(selected, identity, page, width, height, png)

        yield render
        if read_selected_bytes(selected, byte_budget=budget) != data:
            raise FileObservationError("original_source_changed")


def pdf_export_geometry(lab, data, selected):
    """Collect source-bound glyphs and paths using the existing verified PDF reader."""
    lab = Path(lab)
    node, assets = _fixture_runtime(lab / "bin/node.exe", lab / "assets")
    return verified_pdf_geometry(node, assets, data, selected, profile="Jarvis.Readers.Fixture",
                                 approved=lab / "approved")


def verified_pdf_geometry(node, assets, data, selected, *, profile, approved):
    if (type(data) is not bytes or not 8 <= len(data) <= PDF_SEARCH_INPUT_BUDGET
            or not data.startswith(b"%PDF-") or type(selected) is not int or not 0 <= selected <= PDF_SEARCH_PAGE_LIMIT):
        raise FileObservationError("invalid_pdf_export_input")
    with _preview_reader(node, assets, "pdf", data, appcontainer_profile=profile,
                         approved_root=approved) as (read, _, _):
        return read((str(selected),), geometry=True)


def office_pdf_page_count(lab, data):
    """Reopen a generated Office PDF in the existing pinned, bounded reader."""
    lab = Path(lab)
    node, assets = _fixture_runtime(lab / "bin/node.exe", lab / "assets")
    return verified_pdf_page_count(node, assets, data, profile="Jarvis.Readers.Fixture", approved=lab / "approved")


def verified_pdf_page_count(node, assets, data, *, profile, approved):
    if type(data) is not bytes or not 16 <= len(data) <= OFFICE_PDF_MAX_BYTES:
        raise FileObservationError("office_pdf_output_invalid")
    rows, flags = _preview_rows(node, assets, "pdf", data, ("pages",),
                               appcontainer_profile=profile, approved_root=approved)
    if (flags or len(rows) != 1 or rows[0]["location"] != "document:pages" or rows[0]["kind"] != "text"
            or not re.fullmatch(r"[1-9][0-9]{0,2}", rows[0]["text"])
            or int(rows[0]["text"]) > PDF_SEARCH_PAGE_LIMIT):
        raise FileObservationError("office_pdf_pages_invalid")
    return int(rows[0]["text"])


def parse_pdf_index_result(rows, flags):
    if (type(flags) is not list or len(flags) != 2 or flags[0] != "pdf_index_complete"
            or not re.fullmatch(r"pages:[1-9][0-9]{0,2}", flags[1])
            or type(rows) is not list or len(rows) != int(flags[1].split(":")[1])
            or any(row["location"] != f"page:{i}" or row["kind"] != "text"
                   for i, row in enumerate(rows, 1))):
        raise FileObservationError("pdf_index_incomplete")
    return checked_pdf_index_pages(tuple(row["text"] for row in rows))


def pdf_index_rows(node, assets, data, *, appcontainer_profile, approved_root):
    with _preview_reader(node, assets, "pdf", data, appcontainer_profile=appcontainer_profile,
                         approved_root=approved_root) as (read, _, _):
        rows, flags = read((), indexing=True)
    parse_pdf_index_result(rows, flags)
    return rows, flags


def pdf_range_text(node, assets, data, first, last, *, profile, approved):
    first, last = checked_pdf_page_range(first, last)
    if type(data) is not bytes or not 1 <= len(data) <= PDF_SEARCH_INPUT_BUDGET:
        raise FileObservationError("invalid_preview_input")
    with _preview_reader(node, assets, "pdf", data, appcontainer_profile=profile,
                         approved_root=approved) as (read, _, _):
        rows, flags = read((str(first), str(last)), indexing=True)
    if (flags != ["pdf_text_range"] or len(rows) != last - first + 1
            or any(row["location"] != f"page:{i}" or
                   (row["kind"], bool(row["text"].strip())) not in {("text", True), ("error", False)}
                   for i, row in enumerate(rows, first))):
        raise FileObservationError("pdf_text_range_incomplete")
    return tuple(row["text"] if row["kind"] == "text" else None for row in rows)


def pdf_search_query_bytes(query):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160 or not query.isprintable():
        raise FileObservationError("invalid_pdf_search_query")
    return query.strip().encode("utf-8")


def pdf_search_rows(node, assets, data, query, *, full=False, appcontainer_profile=None, approved_root=None):
    node, assets = _fixture_runtime(node, assets)
    budget = PDF_FULL_OCR_INPUT_BUDGET if full is True else PDF_SEARCH_INPUT_BUDGET
    if type(full) is not bool or type(data) is not bytes or not 1 <= len(data) <= budget:
        raise FileObservationError("invalid_preview_input")
    return _preview_rows(node, assets, "pdf", data, (), query=pdf_search_query_bytes(query), full=full,
                         appcontainer_profile=appcontainer_profile, approved_root=approved_root)


def pdf_search_alternatives_bytes(phrases):
    if type(phrases) not in (tuple, list) or not 2 <= len(phrases) <= 3:
        raise FileObservationError("invalid_pdf_search_alternatives")
    canonical = tuple(pdf_search_query_bytes(phrase).decode("utf-8") for phrase in phrases)
    if len(set(canonical)) != len(canonical):
        raise FileObservationError("invalid_pdf_search_alternatives")
    return json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def pdf_search_alternatives_rows(node, assets, data, phrases, *, appcontainer_profile, approved_root):
    node, assets = _fixture_runtime(node, assets)
    if type(data) is not bytes or not 1 <= len(data) <= PDF_SEARCH_INPUT_BUDGET:
        raise FileObservationError("invalid_preview_input")
    query = pdf_search_alternatives_bytes(phrases)
    with _preview_reader(node, assets, "pdf", data, query=query, appcontainer_profile=appcontainer_profile,
                         approved_root=approved_root) as (read, _, _):
        return read((), alternatives=True)


def parse_pdf_alternatives_result(rows, flags, phrases):
    encoded = pdf_search_alternatives_bytes(phrases)
    if (len(flags) not in (5, 6) or flags[-2] != "queries:" + digest(encoded)
            or not re.fullmatch(r"matched:[0-2]", flags[-1])):
        raise FileObservationError("preview_source_mismatch")
    index = int(flags[-1][-1])
    if not 0 <= index < len(phrases) or (not rows and index != 0):
        raise FileObservationError("preview_source_mismatch")
    result = parse_pdf_search_result(rows, flags[:-2], phrases[index])
    if any(not row.location.removeprefix("page:").isdigit() for row in result.matches):
        raise FileObservationError("preview_source_mismatch")
    return index, result


def pdf_ocr_candidate_pages(flags, result):
    if not flags or not flags[-1].startswith('ocr_candidates:'):
        return ()
    raw = flags[-1].removeprefix('ocr_candidates:')
    if not re.fullmatch(rf'[1-9][0-9]{{0,2}}(?:,[1-9][0-9]{{0,2}}){{0,{PDF_SEARCH_PAGE_LIMIT - 1}}}', raw):
        raise FileObservationError('preview_source_mismatch')
    pages = tuple(map(int, raw.split(',')))
    matched = {int(row.location.split(':')[1]) for row in result.matches}
    if (len(pages) > result.unsearched_pages or tuple(sorted(set(pages))) != pages
            or any(page > result.page_count or page in matched for page in pages)):
        raise FileObservationError('preview_source_mismatch')
    return pages


def parse_pdf_search_result(rows, flags, query):
    original_flags = flags
    if flags and flags[-1].startswith('ocr_candidates:'):
        flags = flags[:-1]
    encoded_query = pdf_search_query_bytes(query)
    if (len(flags) not in (3, 4) or flags[0] != f"query:{digest(encoded_query)}"
            or not re.fullmatch(r"pages:[1-9][0-9]{0,2}", flags[1])
            or not re.fullmatch(r"unsearched:(?:0|[1-9][0-9]{0,2})", flags[2])
            or (len(flags) == 4 and (flags[3] != "more_matches" or not rows))):
        raise FileObservationError("preview_source_mismatch")
    count, unsearched = int(flags[1].split(":")[1]), int(flags[2].split(":")[1])
    if not 1 <= count <= PDF_SEARCH_PAGE_LIMIT or unsearched + len(rows) > count or len(rows) > 12:
        raise FileObservationError("preview_source_mismatch")
    previous = 0
    for row in rows:
        if (row["kind"] != "text" or not 1 <= len(row["text"]) <= 242 or not row["text"].isprintable()
                or not re.fullmatch(r"page:[1-9][0-9]{0,2}(?::ocr)?", row["location"])):
            raise FileObservationError("preview_source_mismatch")
        page = int(row["location"].split(":")[1])
        if not previous < page <= count:
            raise FileObservationError("preview_source_mismatch")
        previous = page
    result = PdfFixtureSearchResult(tuple(SourceValue(**row) for row in rows), count, unsearched, len(flags) == 4)
    pdf_ocr_candidate_pages(original_flags, result)
    return result

def search_pdf_fixture(node, assets, selection, query, *, appcontainer_profile=None, approved_root=None):
    """Search one explicitly selected PDF fixture without changing the normal preview path."""
    if not isinstance(selection, SelectedFile) or selection.path.suffix.casefold() != ".pdf":
        raise FileObservationError("selected_pdf_required")
    pdf_search_query_bytes(query)
    data = read_selected_bytes(selection, byte_budget=PDF_SEARCH_INPUT_BUDGET)
    rows, flags = pdf_search_rows(node, assets, data, query, appcontainer_profile=appcontainer_profile,
                                  approved_root=approved_root)
    result = parse_pdf_search_result(rows, flags, query)
    if read_selected_bytes(selection, byte_budget=PDF_SEARCH_INPUT_BUDGET) != data:
        raise FileObservationError("selection_changed")
    return result



def render_pdf_search_result(result):
    count = len(result.matches)
    header = (f"En az {count}" if result.more_matches else str(count)) + " e\u015fle\u015fen sayfa"
    coverage = f"{result.page_count - result.unsearched_pages}/{result.page_count} sayfa tarand\u0131"
    lines = [f"{header}; {coverage}; {result.unsearched_pages} taranamayan sayfa."]
    for item in result.matches:
        if item.location.endswith(":ocr"):
            lines.append(f"{item.location[:-4]}: [OCR tahmini] {item.text}")
        else:
            lines.append(f"{item.location}: {item.text}")
    return "\n".join(lines)


def synthetic_preview(node, assets, *, pdf_page, xlsx_sheet, xlsx_range, include_docx=False, pdf_ocr=None,
                      appcontainer_profile=None, approved_root=None):
    """Build a reader for generated fixtures, never load it at normal startup."""
    node, assets = _fixture_runtime(node, assets)
    isolation_root(appcontainer_profile, approved_root)
    if appcontainer_profile is not None and pdf_ocr is not None:
        raise ValueError("separate_ocr_isolation_acceptance_required")
    if type(include_docx) is not bool:
        raise ValueError("explicit_docx_fixture_flag_required")
    if pdf_ocr is not None and not callable(pdf_ocr):
        raise ValueError("explicit_pdf_ocr_reader_required")
    if type(pdf_page) is not int or not 1 <= pdf_page <= 100:
        raise ValueError("explicit_pdf_page_required")
    if (not isinstance(xlsx_sheet, str) or not 1 <= len(xlsx_sheet) <= 31 or not xlsx_sheet.isprintable()
            or type(xlsx_range) is not tuple or len(xlsx_range) != 4
            or any(type(n) is not int for n in xlsx_range)):
        raise ValueError("explicit_xlsx_range_required")
    r1, c1, r2, c2 = xlsx_range
    if (not 1 <= r1 <= r2 <= 1048576 or not 1 <= c1 <= c2 <= 16384
            or (r2 - r1 + 1) * (c2 - c1 + 1) > 32):
        raise ValueError("explicit_xlsx_range_required")
    locations = {f"{xlsx_sheet}!{_column_label(c)}{r}"
                 for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)}

    def decode(suffix, data):
        if type(data) is not bytes or not 1 <= len(data) <= INPUT_BUDGET:
            raise FileObservationError("invalid_preview_input")
        if suffix == ".pdf":
            kind, selector, allowed = "pdf", (str(pdf_page),), {f"page:{pdf_page}"}
        elif suffix == ".xlsx":
            kind, selector, allowed = "xlsx", (xlsx_sheet, *map(str, xlsx_range)), locations
        elif suffix == ".docx" and include_docx:
            _office_preflight(data, StructuredLimits(4_000_000, 256, 32, 8192, 10))
            kind, selector, allowed = "docx", (), None
        else:
            raise FileObservationError("unsupported_preview_format")
        rows, limitations = _preview_rows(node, assets, kind, data, selector,
                                          appcontainer_profile=appcontainer_profile,
                                          approved_root=approved_root)
        if kind == "docx":
            valid = all(row["kind"] == "text" and DOCX_LOCATION.fullmatch(row["location"]) for row in rows)
        else:
            valid = all(row["location"] in allowed for row in rows)
        if not valid:
            raise FileObservationError("preview_source_mismatch")
        if kind == "pdf" and limitations == ["pdf_selected_page_no_text"]:
            if rows != [{"location": f"page:{pdf_page}", "text": "", "kind": "text"}]:
                raise FileObservationError("preview_source_mismatch")
            if pdf_ocr is None:
                raise FileObservationError("pdf_preview_text_unavailable")
            result = pdf_ocr(data, pdf_page)
            if (type(result) is not tuple or not result or any(
                    type(row) is not SourceValue or not row.location.startswith(f"page:{pdf_page}:ocr:")
                    for row in result)):
                raise FileObservationError("preview_source_mismatch")
            return result
        return tuple(SourceValue(**row) for row in rows)

    def render_pdf_search(selection, query):
        result = search_pdf_fixture(node, assets, selection, query,
                                    appcontainer_profile=appcontainer_profile, approved_root=approved_root)
        return render_pdf_search_result(result)

    return (_WordFixturePreview if include_docx else LocalStructuredPreview)(decode, render_pdf_search)
