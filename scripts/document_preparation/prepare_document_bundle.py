"""Build a pinned, offline developer document bundle without installing it."""
import argparse
from hashlib import file_digest, sha256
from io import BytesIO
import json
from ntpath import isreserved
from pathlib import Path, PurePosixPath
from shutil import copytree
import re
from stat import S_IFMT, S_IFREG, S_ISREG
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from jarvis.installed_documents import BRIDGE_FILES as HOST_BRIDGE_FILES
from probe_staging import approved_directory
from sandbox_fixture_lifecycle import _stage_verified_package
from wasm_preview_session import DOCX_WASM_SHA256

HERE = Path(__file__).resolve().parent
PACKAGE_LIMIT = 256 * 1024 * 1024
GUEST_SOURCE_FILES = (
    *(f"src/jarvis/{name}.py" for name in (
        "__init__", "document_analysis", "document_conversion", "document_report",
        "file_changes", "file_documents", "image_pdf", "ocr_evidence", "pdf_raster",
        "structured_documents", "windows_file_effects", "windows_file_notification", "workbook_conversion",
    )),
    *(f"scripts/document_preparation/{name}" for name in (
        "codec_protocol.py", "image_pdf_component.py", "office_pdf_component.py",
        "pdf_editable_docx_codec.py", "pdf_fixture_search_ocr.py", "prepare_wasm_readers.py",
        "probe_codec.py", "probe_staging.py", "sandbox_ocr_package.py",
        "sandbox_preview_bridge.py", "wasm_preview_session.py", "windows_job_probe.py",
        "probe_docx_wasm.cjs", "probe_pdfium_wasm.cjs", "probe_xlsx_wasm.cjs", "wasm_preview_child.cjs",
    )),
)


def _guest_source_archive_entries(entries):
    try:
        return {name: entries[name] for name in GUEST_SOURCE_FILES}
    except KeyError as exc:
        raise ValueError("guest_runtime_source_missing") from exc



def _checked_file(path, digest):
    info = path.lstat()
    if not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("unsafe_bundle_entry")
    with path.open("rb") as stream:
        raw = stream.read(PACKAGE_LIMIT + 1)
    if len(raw) > PACKAGE_LIMIT or sha256(raw).hexdigest() != digest:
        raise ValueError("component_digest_mismatch")
    return raw


def _wheel_files(raw, digest):
    if sha256(raw).hexdigest() != digest:
        raise ValueError("component_digest_mismatch")
    with ZipFile(BytesIO(raw)) as wheel:
        results, seen = [], set()
        for item in wheel.infolist():
            name = item.filename
            parts = PurePosixPath(name).parts
            if (not parts or any(x in ("", ".", "..") or isreserved(x) for x in name.rstrip("/").split("/"))
                    or any(ord(ch) < 32 for ch in name) or chr(92) in name
                    or name.startswith("/") or ":" in name or name.casefold() in seen
                    or (not item.is_dir() and S_IFMT(item.external_attr >> 16) not in (0, S_IFREG))):
                raise ValueError("unsafe_bundle_entry")
            seen.add(name.casefold())
            if not item.is_dir():
                results.append((name, wheel.read(item)))
        return results


def _write_source(stream, entries):
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as target:
        for name, data in sorted(entries.items()):
            target.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def _source_files(repo, revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("full_source_revision_required")
    # Component pins refer to the committed bytes, not to Windows checkout line endings.
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                             "archive", "--format=zip", revision, "src", "scripts/document_preparation"],
                            cwd=repo, capture_output=True, check=True)
    with ZipFile(BytesIO(result.stdout)) as source:
        return {item.filename: source.read(item) for item in source.infolist()
                if not item.is_dir() and not PurePosixPath(item.filename).name.startswith("test_")
                and not item.filename.endswith("/ready_document_components.json")}


def _host_bridge_archive(entries):
    prefix = "scripts/document_preparation/"
    try:
        files = {leaf: entries[prefix + leaf] for leaf in HOST_BRIDGE_FILES}
    except KeyError as exc:
        raise ValueError("host_bridge_source_missing") from exc
    stream = BytesIO()
    _write_source(stream, files)
    return stream.getvalue()


def prepare_host_bridge(repo, revision, destination):
    """Build only the host-side fixture bridge; do not install or activate it."""
    repo = approved_directory(Path(repo).absolute())
    destination = Path(destination).absolute()
    approved_directory(destination.parent)
    if isreserved(destination.name) or destination.suffix.casefold() != ".zip":
        raise ValueError("host_bridge_destination_invalid")
    payload = _host_bridge_archive(_source_files(repo, revision))
    with destination.open("xb") as output:
        output.write(payload)
    return sha256(payload).hexdigest()


def _stage_word_archive(archive, stage, expected):
    approved_directory(archive.parent)
    raw = _checked_file(archive, expected)
    files = dict(_wheel_files(raw, expected))
    asset = files.pop("docx.wasm", b"")
    if sha256(asset).hexdigest() != DOCX_WASM_SHA256 or "manifest.json" not in files:
        raise ValueError("invalid_word_bundle")
    if not files or any(name != "manifest.json" and not name.startswith("notices/") for name in files):
        raise ValueError("invalid_word_bundle")
    (stage / "assets" / "docx.wasm").write_bytes(asset)
    for name, data in files.items():
        path = stage / "licenses" / "docx-source" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)


def prepare_bundle(base, wheelhouse, ocr, word, repo, revision, destination):
    pins = json.loads((HERE / "ready_document_components.json").read_text(encoding="ascii"))
    roots = [approved_directory(Path(p).absolute()) for p in (base, wheelhouse, ocr, repo)]
    base, wheelhouse, ocr, repo = roots
    destination = Path(destination).absolute()
    approved_directory(destination.parent)
    if destination.exists() or destination.is_symlink() or isreserved(destination.name):
        raise ValueError("bundle_destination_unavailable")
    entries = _guest_source_archive_entries(_source_files(repo, revision))
    claimed = {name.casefold() for name in entries}
    with TemporaryDirectory(prefix="jarvis-doc-build-", dir=destination.parent) as scratch:
        stage = Path(scratch) / "package"
        _stage_verified_package(base, stage, pins["base"])
        # Word uses the verified source build; Excel uses OpenPyXL.
        (stage / "assets" / "xlsx.wasm").unlink()
        _stage_word_archive(Path(word).absolute(), stage, pins["word"])
        for name, expected in sorted(pins["wheels"].items()):
            native = name.startswith(("pillow-", "pypdfium2-"))
            for member, data in _wheel_files(_checked_file(wheelhouse / name, expected), expected):
                if native:
                    leaf = stage / "py" / member
                    leaf.parent.mkdir(parents=True, exist_ok=True)
                    with leaf.open("xb") as stream:
                        stream.write(data)
                else:
                    key = "scripts/document_preparation/docling_site/" + member
                    if key.casefold() in claimed:
                        raise ValueError("unsafe_bundle_entry")
                    claimed.add(key.casefold())
                    entries[key] = data
        for name, expected in (pins["image"] | pins["word_export"]).items():
            target = stage / ("licenses" if name.endswith(".txt") else "assets") / name
            with target.open("xb") as stream:
                stream.write(_checked_file(wheelhouse / name, expected))
        for name, expected in pins["ocr"].items():
            with (stage / "assets" / name).open("xb") as stream:
                stream.write(_checked_file(ocr / name, expected))
        with (stage / "source.zip").open("wb") as stream:
            _write_source(stream, entries)
        rows = []
        for leaf in stage.rglob("*"):
            if leaf.is_file():
                with leaf.open("rb") as stream:
                    rows.append((leaf.relative_to(stage).as_posix(), leaf.stat().st_size,
                                 file_digest(stream, "sha256").hexdigest()))
        if sum(row[1] for row in rows) > PACKAGE_LIMIT:
            raise ValueError("bundle_size_exceeded")
        fingerprint = sha256(json.dumps(sorted(rows), separators=(",", ":")).encode("ascii")).hexdigest()
        stage.rename(destination)
    return fingerprint


def prepare_installed_bundle(guest, xlsx_release, repo, revision, destination, *, office_wasm=None):
    """Assemble one pinned install source; leave the existing guest bytes unchanged."""
    from jarvis.installed_documents import BRIDGE_SHA256, GUEST_SHA256
    from prepare_wasm_readers import ASSETS, _verified_members

    guest = approved_directory(Path(guest).absolute())
    repo = approved_directory(Path(repo).absolute())
    destination = Path(destination).absolute()
    approved_directory(destination.parent)
    if destination.exists() or destination.is_symlink() or isreserved(destination.name):
        raise ValueError("bundle_destination_unavailable")
    bridge = _host_bridge_archive(_source_files(repo, revision))
    if sha256(bridge).hexdigest() != BRIDGE_SHA256:
        raise ValueError("document_package_bridge_mismatch")
    spec = ASSETS["xlsx"]
    xlsx_release = Path(xlsx_release).absolute()
    approved_directory(xlsx_release.parent)
    if not S_ISREG(xlsx_release.lstat().st_mode) or getattr(xlsx_release.lstat(), "st_file_attributes", 0) & 0x400:
        raise ValueError("unsafe_bundle_entry")
    wasm, license_text, third_party = _verified_members(xlsx_release, spec)
    with TemporaryDirectory(prefix="jarvis-doc-install-source-", dir=destination.parent) as scratch:
        staged = Path(scratch) / "package"
        _stage_verified_package(guest, staged / "guest", GUEST_SHA256)
        (staged / "bridge.zip").write_bytes(bridge)
        (staged / "preview-xlsx.wasm").write_bytes(wasm)
        notices = staged / "licenses"
        notices.mkdir()
        (notices / "xlsx-LICENSE.txt").write_bytes(license_text)
        (notices / "xlsx-THIRD-PARTY-NOTICES.md").write_bytes(third_party)
        if office_wasm is not None:
            from office_pdf_component import verified_wasm_office_assets
            with verified_wasm_office_assets(Path(office_wasm).absolute()) as assets:
                copytree(assets, staged / "office-wasm")
        staged.rename(destination)
    return sha256(bridge).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--host-bridge", action="store_true")
    mode.add_argument("--installed-bundle", action="store_true")
    parser.add_argument("--guest", type=Path)
    parser.add_argument("--xlsx-release", type=Path)
    parser.add_argument("--office-wasm", type=Path,
                        help="Optional local, pinned Office WASM engine directory for an installed bundle")
    for key in ("repo", "destination"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("base", "wheelhouse", "ocr", "word"):
        parser.add_argument("--" + key, type=Path)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    guest_paths = (args.base, args.wheelhouse, args.ocr, args.word)
    if args.installed_bundle:
        if args.guest is None or args.xlsx_release is None or any(x is not None for x in guest_paths):
            parser.error("--installed-bundle requires --guest and --xlsx-release only for components")
        print(prepare_installed_bundle(args.guest, args.xlsx_release, args.repo, args.revision,
                                       args.destination, office_wasm=args.office_wasm))
        return
    if any(x is not None for x in (args.guest, args.xlsx_release, args.office_wasm)):
        parser.error("--guest, --xlsx-release and --office-wasm require --installed-bundle")
    if args.host_bridge:
        if any(path is not None for path in guest_paths):
            parser.error("--host-bridge does not accept guest component paths")
        print(prepare_host_bridge(args.repo, args.revision, args.destination))
    else:
        if any(path is None for path in guest_paths):
            parser.error("guest bundle requires --base, --wheelhouse, --ocr and --word")
        print(prepare_bundle(*guest_paths, args.repo, args.revision, args.destination))


if __name__ == "__main__":
    main()
