"""Open only the pinned optional OCR asset inside the disposable document guest."""
from hashlib import file_digest, sha256
import json
from ntpath import isreserved
from pathlib import Path
import re
from shutil import rmtree
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from jarvis.file_identity import FileObservationError

OCR_MANIFEST = "ocr-fixture-manifest.json"
_ARCHIVE = "ocr-fixture.zip"
_READY = "ready.sha256"
_EXPANDED_LIMIT = 180 * 1024 * 1024
_ARCHIVE_LIMIT = 100 * 1024 * 1024
_MANIFEST_LIMIT = 32768

_HASH = re.compile(r"[0-9a-f]{64}")
_ENGINE = "engine/tesseract-core-lstm.wasm.js"
_LANGUAGES = ("tur", "eng")
_REQUIRED = {_ENGINE, "licenses/tesseract-core.txt",
             *(f"lang/{language}.traineddata" for language in _LANGUAGES)}


def _fail():
    return FileObservationError("unverified_fixture_ocr_package")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _fail()
        out[key] = value
    return out


def _ordinary(path):
    info = path.lstat()
    if path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
        raise _fail()
    return info


def _manifest(path):
    _ordinary(path)
    with path.open("rb") as stream:
        raw = stream.read(_MANIFEST_LIMIT + 1)
    if not 1 <= len(raw) <= _MANIFEST_LIMIT:
        raise _fail()
    spec = json.loads(raw, object_pairs_hook=_unique)
    if (type(spec) is not dict or set(spec) != {"sha256", "files"}
            or type(spec["sha256"]) is not str or not _HASH.fullmatch(spec["sha256"])):
        raise _fail()
    files = spec["files"]
    if (type(files) is not dict or files.keys() != _REQUIRED
            or len({name.casefold() for name in files}) != len(files)):
        raise _fail()
    total = 0
    for name, row in files.items():
        if (len(name) > 128 or isreserved(Path(name).name)
                or type(row) is not list or len(row) != 2 or type(row[0]) is not int
                or row[0] <= 0 or type(row[1]) is not str or not _HASH.fullmatch(row[1])):
            raise _fail()
        total += row[0]
    if total > _EXPANDED_LIMIT:
        raise _fail()
    return spec, sha256(raw).hexdigest()


def _extract(archive, staging, manifest):
    files = manifest["files"]
    info = archive.infolist()
    if len(info) != len(files) or {item.filename for item in info} != files.keys():
        raise _fail()
    for item in info:
        length, expected = files[item.filename]
        if item.file_size != length:
            raise _fail()
        output = staging / item.filename
        output.parent.mkdir(exist_ok=True)
        seen, h = 0, sha256()
        with archive.open(item) as source, output.open("xb") as sink:
            while chunk := source.read(1024 * 1024):
                seen += len(chunk)
                if seen > length:
                    raise _fail()
                h.update(chunk)
                sink.write(chunk)
        if seen != length or h.hexdigest() != expected:
            raise _fail()


def prepare_fixture_ocr(assets):
    """Reuse a successful private preparation; never publish partial output."""
    assets = Path(assets)
    target = assets / "ocr"
    try:
        _ordinary(assets)
        manifest, signature = _manifest(assets / OCR_MANIFEST)
        if target.exists():
            _ordinary(target)
            marker = target / _READY
            _ordinary(marker)
            with marker.open("rb") as stream:
                if stream.read(65) != signature.encode("ascii"):
                    raise _fail()
            return target
        path = assets / _ARCHIVE
        if not 1 <= _ordinary(path).st_size <= _ARCHIVE_LIMIT:
            raise _fail()
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != manifest["sha256"]:
                raise _fail()
            stream.seek(0)
            # Use the owned assets folder's existing guest-only ACL: a 0700
            # tempfile parent would hide the binary from the AppContainer.
            parent = assets.resolve(strict=True)
            work = parent / ("ocr-stage-" + uuid4().hex)
            work.mkdir()
            try:
                with ZipFile(stream) as archive:
                    _extract(archive, work, manifest)
                (work / _READY).write_bytes(signature.encode("ascii"))
                work.rename(target)
            finally:
                if work.is_dir() and work.resolve(strict=True).parent == parent:
                    rmtree(work)
    except (OSError, ValueError, BadZipFile, RuntimeError, NotImplementedError) as error:
        raise _fail() from error
    return target


def stage_verified_ocr(assets, target):
    """Copy the approved unpacked engine and language files into the private job."""
    from jarvis.file_documents import read_selected_bytes
    from jarvis.windows_file_handles import observe_read_candidate

    assets = Path(assets)
    manifest_path = assets / OCR_MANIFEST
    manifest, signature = _manifest(manifest_path)
    if signature != "c86071c3162d905387ab4946e7c2d9f85d9c00ef368e60d9ec3262e7f1c3293a":
        raise _fail()
    installed = assets / "ocr"
    _ordinary(installed)
    for relative, (size, expected) in manifest["files"].items():
        source = installed / relative
        _ordinary(source.parent)
        raw = read_selected_bytes(observe_read_candidate(source), byte_budget=size)
        if len(raw) != size or sha256(raw).hexdigest() != expected:
            raise _fail()
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(raw)


# Only trusted application code and pinned OCR assets are loadable. The PNG is
# data, and the only writable Node path is the bounded evidence receipt.
_OCR_CHILD = r"""
const fs = require('node:fs'), crypto = require('node:crypto'), vm = require('node:vm');
const [engine, tur, eng] = process.argv.slice(1);
if (!process.permission || process.permission.has('net') || process.permission.has('worker'))
  process.exit(21);
(async () => {
  if (fs.statSync(engine).size !== 3896484) process.exit(22);
  const bundle = fs.readFileSync(engine);
  // Fixed upstream tesseract.js-core 7.0.0 (non-threaded, embedded WASM).
  if (crypto.createHash('sha256').update(bundle).digest('hex') !==
      'eef5f8b2f8e20e150680b20adaec4a60babafee3adbe8a94583c81fee46e8680') process.exit(22);
  const modules = Object.freeze({fs, crypto});
  const holder = {exports: {}};
  const load = name => {
    if (!Object.hasOwn(modules, name)) throw Error('unapproved_ocr_module');
    return modules[name];
  };
  vm.compileFunction(bundle.toString('utf8'), ['require', 'module', '__filename', '__dirname'],
      {filename: 'verified-ocr-engine'})(load, holder, engine, engine.slice(0, engine.lastIndexOf('\\')));
  const core = await holder.exports();
  core.FS.writeFile('/tur.traineddata', fs.readFileSync(tur));
  core.FS.writeFile('/eng.traineddata', fs.readFileSync(eng));
  core.FS.writeFile('/ocr-config', 'tessedit_pageseg_mode 6\n');
  const api = new core.TessBaseAPI();
  try {
    if (api.Init(null, 'tur+eng', 1, '/ocr-config') !== 0) process.exit(23);
    if (fs.statSync('fixture.png').size > 1000000) process.exit(23);
    const image = fs.readFileSync('fixture.png');
    core.FS.writeFile('/input', image);
    if (api.SetImageFile(1, 0) !== 0 || api.Recognize(null) !== 0) process.exit(24);
    const header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n';
    const table = api.GetTSVText();
    const tsv = table.startsWith(header) ? table : header + table;
    if (Buffer.byteLength(tsv) > 80000) process.exit(25);
    const fingerprint = crypto.createHash('sha256').update(image).digest('hex');
    fs.writeFileSync('output.tsv', fingerprint + '\n' + tsv, {flag: 'wx'});
  } finally { api.End(); }
})().catch(() => process.exit(26));
"""


def observe_pdf_raster_ocr(lab, prepared, raster):
    """Run the unchanged OCR transport inside the existing offline guest job."""
    return observe_raster_ocr(lab / "bin/node.exe", lab / "approved", "Jarvis.Readers.Fixture",
                              prepared, raster)


def observe_raster_ocr(node, workspace, profile, prepared, raster):
    """Run the pinned non-threaded engine only in an already owned scope."""
    if not profile or workspace is None:
        raise FileObservationError("ocr_isolation_required")
    from jarvis.file_documents import read_selected_bytes
    from jarvis.documents.pdf_raster import bind_page_ocr
    from jarvis.windows_file_handles import observe_read_candidate
    from jarvis.document_runtime.isolated_workspace import staging_directory
    from jarvis.document_runtime.windows_job import JobFailure, run_job


    try:
        with staging_directory(profile, workspace) as root:
            source, output = root / "fixture.png", root / "output.tsv"
            source.write_bytes(raster.png)
            engine = prepared / _ENGINE
            languages = tuple(prepared / "lang" / (name + ".traineddata") for name in _LANGUAGES)
            files = (source, engine, *languages)
            args = ("--permission", *(f"--allow-fs-read={file}" for file in files),
                    f"--allow-fs-write={output}", "-e", _OCR_CHILD, str(engine),
                    *(str(file) for file in languages))
            if run_job(node, args, cwd=root, memory_bytes=512 * 1024 * 1024,
                       timeout_ms=4000, fresh_environment=True, appcontainer_profile=profile) != 0:
                raise FileObservationError("ocr_fixture_failed")
            raw = read_selected_bytes(observe_read_candidate(output), byte_budget=80065)
            observed_hash, separator, tsv = raw.partition(b"\n")
            if not separator or not re.fullmatch(rb"[0-9a-f]{64}", observed_hash):
                raise FileObservationError("invalid_ocr_receipt")
            return bind_page_ocr(raster, tsv, observed_raster_digest=observed_hash.decode("ascii"),
                                 byte_budget=80000, word_budget=200)
    except (OSError, JobFailure) as error:
        raise FileObservationError("ocr_fixture_failed") from error