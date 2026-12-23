"""Opt-in installed document bridge. No discovery on PATH or automatic install."""
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import os
from pathlib import Path
from shutil import copytree
from stat import S_ISDIR, S_ISREG
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

# The profile cannot substitute the pinned offline bridge or guest.
OCR_BRIDGE_SHA256 = 'e2f65d875035b425169ddad6244af497df8ee0e2b5fa3b77f2296f2c5c18f1fe'
RASTER_BRIDGE_SHA256 = 'f9ee09c71a7fed8d7ac1ca9b7edaa0543c9a51d74cae80f6a474d4582828c3bc'
IMAGE_BRIDGE_SHA256 = 'dc8d5056725f5da0d7359d0fc738a49f32519cd11ee2c8919a3673efaf14da85'
DOCX_BRIDGE_SHA256 = '15ea16df80cf4ed9e909fd843fe170abd6e6d41e66375760ddc417fca3bb2a23'
TABLE_BRIDGE_SHA256 = '49e8f89235518855c4856ed112786bd0f73f76b33661ec5788012bffcc212bee'
CSV_BRIDGE_SHA256 = '3ac8592ab55e210eaa505932add5751d619b71669b9b1aa2bb11b7ca9862f8f8'
OFFICE_WASM_BRIDGE_SHA256 = "7b5f4655b91548984d4882179263b8fb6406ac831347adc93cd1f5c3d5acb7e2"
RANGE_DEMO_BRIDGE_SHA256 = "cda34113348ed9de9ca0befb69e08ef38ba39ba67f0c1411c8181deaed603f03"
BRIDGE_SHA256 = "da4f73e8756dad810a6eabe1f4704ec5745f6abce61b19e2e6c31bf44c33a7df"
GUEST_SHA256 = "65c2a05b66b44ae7bbceb762ae8834049ea6476417ba7dca350ebb681f542ea3"
PREVIOUS_BRIDGE_SHA256 = "e6f6b50e67fb90efe671ea6e2ae17a9fe10254f6331ebe3082fb6d3b4f793b72"
SELECTED_XLSX_SHA256 = "e0ba69748ce97ff694ef6053ecdc26b8e9bae20a944176a15526dc6f5c3558dc"
LEGACY_BRIDGE_FILES = (
    "codec_protocol.py", "office_pdf_component.py", "prepare_wasm_readers.py",
    "probe_staging.py", "run_document_desktop.py", "sandbox_fixture_boot.ps1",
    "sandbox_fixture_lifecycle.py", "sandbox_preview_bridge.py", "wasm_preview_session.py",
    "windows_job_probe.py",
)


PREVIEW_BRIDGE_SHA256 = "9e4c6d9894ded1a7347a4f88029ebf6aeda3e1755e2b8aa9dc0a732a624efccf"
PREVIEW_BRIDGE_FILES = (*LEGACY_BRIDGE_FILES, "wasm_preview_child.cjs", "probe_pdfium_wasm.cjs",
                        "probe_docx_wasm.cjs", "probe_xlsx_wasm.cjs")
OCR_BRIDGE_FILES = (*PREVIEW_BRIDGE_FILES, "pdf_fixture_search_ocr.py", "sandbox_ocr_package.py")
IMAGE_BRIDGE_FILES = (*OCR_BRIDGE_FILES, "image_pdf_component.py")
CSV_BRIDGE_FILES = (*IMAGE_BRIDGE_FILES, "pdf_editable_docx_codec.py")
BRIDGE_FILES = (*CSV_BRIDGE_FILES, "office_wasm_driver.cjs")


def _sandbox_cli():
    if sys.platform != "win32":
        return None
    from ctypes import WinDLL, create_unicode_buffer

    # OS-resolved Local AppData, not a profile's override, PATH or cwd.
    local = create_unicode_buffer(260)
    if WinDLL("shell32").SHGetFolderPathW(None, 28, None, 0, local) != 0:
        return None
    cli = (Path(local.value) / "Microsoft" / "WindowsApps"
           / "MicrosoftWindows.WindowsSandbox_cw5n1h2txyewy" / "wsb.exe")
    try:
        if getattr(cli.lstat(), "st_reparse_tag", 0) == 0x8000001B:
            return cli
    except OSError:
        pass
    return None


def _plain(path, predicate):
    info = path.lstat()
    return predicate(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _verified_component(path, expected, maximum, *, exact_size=None):
    try:
        if not _plain(path, S_ISREG):
            return False
        digest = sha256()
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if not 0 < size <= maximum or (exact_size is not None and size != exact_size):
                return False
            remaining = size
            while remaining:
                block = stream.read(min(remaining, 1024**2))
                if not block:
                    return False
                digest.update(block)
                remaining -= len(block)
            return not stream.read(1) and digest.hexdigest() == expected
    except OSError:
        return False


def _optional_office(slot, fallback=None):
    # Pin and limits come from the already verified bridge, never from the profile.
    office = import_module("office_pdf_component")
    path = slot / office.ARCHIVE
    try:
        path.lstat()
    except FileNotFoundError:
        try:
            if fallback is not None and _plain(fallback, S_ISDIR):
                path = fallback / office.ARCHIVE
        except OSError:
            return {}
    except OSError:
        return {}
    if not _verified_component(path, office.ARCHIVE_PIN, office.ARCHIVE_SIZE, exact_size=office.ARCHIVE_SIZE):
        return {}
    if office.RUNTIME:
        windows = os.environ.get("SystemRoot")
        if not windows or not all(_verified_component(Path(windows) / "System32" / name, pin, 2 * 1024**2)
                                  for name, pin in office.RUNTIME.items()):
            return {}
    return {"office_archive": path}


def _verified_bridge(slot):
    bridge, guest = slot / "bridge.zip", slot / "guest"
    try:
        if not (_plain(slot, S_ISDIR) and _plain(guest, S_ISDIR) and _plain(bridge, S_ISREG)):
            return None
        with bridge.open("rb") as stream:
            data = stream.read(128 * 1024 + 1)
    except OSError:
        return None
    pin = sha256(data).hexdigest()
    expected = {PREVIOUS_BRIDGE_SHA256: LEGACY_BRIDGE_FILES,
                PREVIEW_BRIDGE_SHA256: PREVIEW_BRIDGE_FILES, OCR_BRIDGE_SHA256: OCR_BRIDGE_FILES,
                RASTER_BRIDGE_SHA256: OCR_BRIDGE_FILES,
                IMAGE_BRIDGE_SHA256: IMAGE_BRIDGE_FILES, DOCX_BRIDGE_SHA256: CSV_BRIDGE_FILES,
                TABLE_BRIDGE_SHA256: CSV_BRIDGE_FILES, CSV_BRIDGE_SHA256: CSV_BRIDGE_FILES,
                OFFICE_WASM_BRIDGE_SHA256: BRIDGE_FILES, RANGE_DEMO_BRIDGE_SHA256: BRIDGE_FILES,
                BRIDGE_SHA256: BRIDGE_FILES}.get(pin)
    if len(data) > 128 * 1024 or expected is None:
        return None
    with ZipFile(BytesIO(data)) as archive:
        members = archive.namelist()
        if len(members) != len(expected) or set(members) != set(expected):
            return None
        return data, {name: archive.read(name) for name in expected}


@contextmanager
def _loaded_bridge(files, directory):
    module_names = {Path(name).stem for name in files if name.endswith(".py")}
    if module_names.intersection(sys.modules):
        raise ValueError("document_bridge_already_loaded")
    for name, payload in files.items():
        with (Path(directory) / name).open("xb") as stream:
            stream.write(payload)
    sys.path.insert(0, directory)
    try:
        yield module_names
    finally:
        sys.path.remove(directory)
        for name in module_names:
            sys.modules.pop(name, None)


def _selected_preview_asset(slot, files):
    if "wasm_preview_child.cjs" not in files:
        return None
    path = slot / "preview-xlsx.wasm"
    try:
        if not _plain(path, S_ISREG):
            raise ValueError("document_preview_asset_mismatch")
        with path.open("rb") as stream:
            data = stream.read(8 * 1024 * 1024 + 1)
    except FileNotFoundError:
        return None
    if len(data) > 8 * 1024 * 1024 or sha256(data).hexdigest() != SELECTED_XLSX_SHA256:
        raise ValueError("document_preview_asset_mismatch")
    return data


def installed_document_runner(slot, *, office_fallback=None):
    """Return the installed bridge only when its exact trusted archive is present."""
    bridge = _verified_bridge(slot)
    if bridge is None:
        return None
    _, files = bridge
    cli = _sandbox_cli()
    try:
        selected = _selected_preview_asset(slot, files)
    except (OSError, ValueError):
        return None
    if (cli is None and selected is None) or any(Path(name).stem in sys.modules for name in files if name.endswith(".py")):
        return None

    wasm = slot / "office-wasm"
    use_wasm = cli is None and "office_wasm_driver.cjs" in files and wasm.is_dir()

    def run(root, session):
        with TemporaryDirectory(prefix="Jarvis-DocumentBridge-") as directory:
            with _loaded_bridge(files, directory) as module_names:
                runner = import_module("run_document_desktop").document_desktop(
                    cli, slot / "guest", expected_digest=GUEST_SHA256, editable_pdf=True,
                    **({"selected_xlsx": slot / "preview-xlsx.wasm"} if selected is not None else {}),
                    **({"office_wasm_assets": wasm} if use_wasm else {}),
                    **(_optional_office(slot, office_fallback)
                       if cli is not None and "office_pdf_component" in module_names else {}),
                )
                return runner(root, session)

    return run


def document_package_slot(profile_root):
    # The application, not profile state, selects the exact compatible slot.
    version = sha256(bytes.fromhex(BRIDGE_SHA256 + GUEST_SHA256)).hexdigest()
    return profile_root / f"documents-{version[:24]}"


def profile_document_runner(profile_root):
    current = document_package_slot(profile_root)
    legacy = profile_root / "documents"
    try:
        current.lstat()
    except FileNotFoundError:
        # Keep verified old installations usable until the new package is installed.
        for pin in (RANGE_DEMO_BRIDGE_SHA256, OFFICE_WASM_BRIDGE_SHA256, CSV_BRIDGE_SHA256, TABLE_BRIDGE_SHA256, DOCX_BRIDGE_SHA256, IMAGE_BRIDGE_SHA256, RASTER_BRIDGE_SHA256, OCR_BRIDGE_SHA256,
                    PREVIEW_BRIDGE_SHA256, PREVIOUS_BRIDGE_SHA256):
            previous = sha256(bytes.fromhex(pin + GUEST_SHA256)).hexdigest()
            old = profile_root / f"documents-{previous[:24]}"
            if old != current and old.exists():
                return installed_document_runner(old, office_fallback=legacy)
        return installed_document_runner(legacy)
    except OSError:
        return None
    # Never fall back to another reader when an installed slot is damaged.
    return installed_document_runner(current, office_fallback=legacy)


def install_document_package(source, destination):
    """Offline opt-in from a prepared package; publish only the verified snapshot."""
    try:
        destination.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("documents_already_installed")
    bridge = _verified_bridge(source)
    if bridge is None:
        raise ValueError("document_package_bridge_mismatch")
    data, files = bridge
    selected = _selected_preview_asset(source, files)
    if _sandbox_cli() is None and selected is None:
        raise ValueError("sandbox_unavailable")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not _plain(destination.parent, S_ISDIR):
        raise ValueError("unsafe_document_profile")
    with (TemporaryDirectory(prefix="Jarvis-DocumentInstall-", dir=destination.parent) as scratch,
          TemporaryDirectory(prefix="Jarvis-DocumentBridge-") as tools):
        staged = Path(scratch) / "documents"
        staged.mkdir()
        with _loaded_bridge(files, tools):
            # Use the exact same verifier as the first protected document read.
            import_module("sandbox_fixture_lifecycle")._stage_verified_package(
                source / "guest", staged / "guest", GUEST_SHA256)
            if "office_wasm_driver.cjs" in files:
                engine = source / "office-wasm"
                try:
                    engine.lstat()
                except FileNotFoundError:
                    pass
                else:
                    office = import_module("office_pdf_component")
                    with office.verified_wasm_office_assets(engine) as verified:
                        copytree(verified, staged / "office-wasm")
        if selected is not None:
            (staged / "preview-xlsx.wasm").write_bytes(selected)
        (staged / "bridge.zip").write_bytes(data)
        # On Windows rename does not replace an existing destination.
        staged.rename(destination)


def main():
    import argparse
    from .paths import development_profile

    parser = argparse.ArgumentParser(description="Hazır, çevrimdışı Jarvis belge paketini kur.")
    parser.add_argument("package", type=Path, help="bridge.zip ve guest klasörü bulunan hazır paket dizini")
    args = parser.parse_args()
    try:
        install_document_package(args.package.absolute(), document_package_slot(development_profile().root))
    except (OSError, RuntimeError, ValueError) as exc:
        messages = {
            "sandbox_unavailable": "Bu Windows'ta Jarvis'in gerektirdiği Windows Sandbox komutu yok. Temel Jarvis işlevleri değişmedi.",
            "documents_already_installed": "Belge bileşeni zaten var; mevcut kurulum değiştirilmedi.",
        }
        print(messages.get(str(exc), "Belge paketi doğrulanamadı veya kurulamadı; mevcut kurulum değiştirilmedi."),
              file=sys.stderr)
        return 1
    print("Belge bileşeni doğrulandı ve kuruldu. Jarvis yeniden açıldığında kullanılabilir.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
