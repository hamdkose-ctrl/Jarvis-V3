"""Optional pinned Office-to-PDF tool for the offline developer Sandbox."""
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
import os
import shutil
from stat import S_ISREG
import subprocess
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from jarvis.document_conversion import OFFICE_PDF_MAX_BYTES, OFFICE_PDF_SOURCE_MAX_BYTES
from jarvis.file_documents import FileObservationError
from jarvis.structured_documents import StructuredLimits, _office_preflight
from probe_staging import approved_directory

ARCHIVE = "writer-engine.zip"
ARCHIVE_PIN = "f55f36318740174b4729144ddd2014ba9950d0921a460ad413ee1b54b4506c5f"
ARCHIVE_SIZE = 502_163_475
MOUNT = r"C:\JarvisOffice"
FILTERS = {".docx": "writer_pdf_Export", ".xlsx": "calc_pdf_Export"}
# Exact local runtime used in the fixture; do not redistribute with Jarvis.
RUNTIME = {
    "concrt140.dll": "8efda0374a4b4df975feeefbea3d86cafdd36802a0144c3d261295bd268071c7",
    "msvcp140.dll": "59d325227321d52b9a523ea401ce6787a5d59f78229a0ff3a6f124e5d3445685",
    "msvcp140_1.dll": "1c6522f4d005539109aa040f063659704bfda94a224142f50942573cfbcf7ec9",
    "msvcp140_2.dll": "56318c983acc3914f8523be61f6b1f1c91e6c1ae4b6c531169882aa59baaec6b",
    "vcruntime140.dll": "eb1ee979bf02324712346e5bdbfc59c785388bc50d18cc2688aae4b0734915a0",
    "vcruntime140_1.dll": "a14b4a42a2c6df04d6d53a8340816023d953406f7f3d94996c7cab30c414ff63",
}


def _checked_copy(source, destination, expected, limit, *, exact_size=None):
    info = source.lstat()
    if (not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or not 0 < info.st_size <= limit or (exact_size is not None and info.st_size != exact_size)):
        raise FileObservationError("office_component_invalid")
    h = sha256()
    with source.open("rb") as stream, destination.open("xb") as output:
        for block in iter(lambda: stream.read(1024**2), b""):
            limit -= len(block)
            if limit < 0:
                raise FileObservationError("office_component_invalid")
            h.update(block)
            output.write(block)
    if h.hexdigest() != expected:
        raise FileObservationError("office_component_mismatch")


def stage_office(archive, destination):
    archive = Path(archive)
    approved_directory(archive.parent)
    destination.mkdir()
    _checked_copy(archive, destination / ARCHIVE, ARCHIVE_PIN, ARCHIVE_SIZE, exact_size=ARCHIVE_SIZE)
    system = Path(os.environ["SystemRoot"]) / "System32"
    for name, pin in RUNTIME.items():
        _checked_copy(system / name, destination / name, pin, 2 * 1024**2)


def _engine(lab):
    mount = Path(MOUNT)
    archive = mount / ARCHIVE
    # Recheck the fixed, previously inventoried image in the read-only mapping.
    if archive.stat().st_size != ARCHIVE_SIZE:
        raise FileObservationError("office_component_invalid")
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != ARCHIVE_PIN:
            raise FileObservationError("office_component_mismatch")
    image, complete = lab / "office-engine", lab / "office-engine.ready"
    program = image / "program"
    if not complete.is_file():
        image.mkdir()
        tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
        subprocess.run([str(tar), "-xf", str(archive), "-C", str(image)], check=True,
                       timeout=60, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        for name, pin in RUNTIME.items():
            _checked_copy(mount / name, program / name, pin, 2 * 1024**2)
        if not (program / "soffice.com").is_file() or not (image / "share").is_dir():
            raise FileObservationError("office_component_incomplete")
        complete.touch(exist_ok=False)
    return program / "soffice.com"


def _preflight(raw, suffix):
    if suffix not in FILTERS or not 0 < len(raw) <= OFFICE_PDF_SOURCE_MAX_BYTES:
        raise FileObservationError("office_pdf_input_invalid")
    _office_preflight(raw, StructuredLimits(16 * 1024**2, 512, 1, 1, 1))
    with ZipFile(BytesIO(raw)) as document:
        names = set(document.namelist())
        main = "word/document.xml" if suffix == ".docx" else "xl/workbook.xml"
        if main not in names or any(n.casefold().startswith(("xl/embeddings/", "xl/querytables/"))
                                    or n.casefold() == "xl/connections.xml" for n in names):
            raise FileObservationError("office_pdf_input_invalid")
        for name in names:
            if name.casefold().endswith(".rels"):
                if any((node.get("TargetMode") or "").strip().casefold() == "external"
                       for node in fromstring(document.read(name))):
                    raise FileObservationError("office_pdf_external_relationship")


def render_office(lab, suffix, raw):
    _preflight(raw, suffix)
    import pypdfium2

    executable = _engine(lab)
    with TemporaryDirectory(prefix="office-", dir=lab) as directory:
        work = Path(directory)
        source = work / ("selected" + suffix)
        source.write_bytes(raw)
        profile = work / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
            '</item></oor:items>', encoding="utf-8")
        subprocess.run([str(executable), "-env:UserInstallation=" + profile.as_uri(), "--headless",
                        "--norestore", "--convert-to", "pdf:" + FILTERS[suffix],
                        "--outdir", str(work), str(source)], cwd=work, check=True, timeout=35,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        with (work / "selected.pdf").open("rb") as output:
            payload = output.read(OFFICE_PDF_MAX_BYTES + 1)
        if not 16 <= len(payload) <= OFFICE_PDF_MAX_BYTES or source.read_bytes() != raw:
            raise FileObservationError("office_pdf_output_invalid")
        with pypdfium2.PdfDocument(payload) as pdf:
            if not 1 <= len(pdf) <= 100:
                raise FileObservationError("office_pdf_pages_invalid")
        return payload
