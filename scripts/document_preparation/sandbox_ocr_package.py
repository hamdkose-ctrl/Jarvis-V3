"""Open only the pinned optional OCR asset inside the disposable document guest."""
from hashlib import file_digest, sha256
import json
from ntpath import isreserved
from pathlib import Path
import re
from shutil import rmtree
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from jarvis.file_documents import FileObservationError

OCR_MANIFEST = "ocr-fixture-manifest.json"
_ARCHIVE = "ocr-fixture.zip"
_READY = "ready.sha256"
_EXPANDED_LIMIT = 180 * 1024 * 1024
_ARCHIVE_LIMIT = 100 * 1024 * 1024
_MANIFEST_LIMIT = 32768
_LEAF = re.compile(r"(?:bin/[A-Za-z0-9_+-][A-Za-z0-9._+-]*[.]dll|bin/tesseract[.]exe|lang/(?:tur|eng)[.]traineddata)")
_HASH = re.compile(r"[0-9a-f]{64}")
_REQUIRED = {"bin/tesseract.exe", "lang/tur.traineddata", "lang/eng.traineddata"}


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
    if (type(files) is not dict or not _REQUIRED <= files.keys() or len(files) > 128
            or len({name.casefold() for name in files}) != len(files)):
        raise _fail()
    total = 0
    for name, row in files.items():
        if (len(name) > 128 or not _LEAF.fullmatch(name) or isreserved(Path(name).name)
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
