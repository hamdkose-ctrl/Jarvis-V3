"""Opt-in installed document bridge. No discovery on PATH or automatic install."""
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from pathlib import Path
from shutil import copytree
from stat import S_ISDIR, S_ISREG
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

# The profile cannot substitute the pinned offline bridge or guest.
BRIDGE_SHA256 = "4a37a508cabfb72b31623e00815bdeea0a73918f5f2887ea898a820c6e890fc5"
GUEST_SHA256 = "65c2a05b66b44ae7bbceb762ae8834049ea6476417ba7dca350ebb681f542ea3"
SELECTED_XLSX_SHA256 = "e0ba69748ce97ff694ef6053ecdc26b8e9bae20a944176a15526dc6f5c3558dc"
BRIDGE_FILES = (
    "codec_protocol.py", "office_pdf_component.py", "prepare_wasm_readers.py",
    "probe_staging.py", "run_document_desktop.py",
    "sandbox_fixture_lifecycle.py", "sandbox_preview_bridge.py", "wasm_preview_session.py",
    "windows_job_probe.py", "wasm_preview_child.cjs", "probe_pdfium_wasm.cjs",
    "probe_docx_wasm.cjs", "probe_xlsx_wasm.cjs", "pdf_fixture_search_ocr.py",
    "sandbox_ocr_package.py", "image_pdf_component.py", "pdf_editable_docx_codec.py",
    "office_wasm_driver.cjs",
)


def _plain(path, predicate):
    info = path.lstat()
    return predicate(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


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
    if len(data) > 128 * 1024 or pin != BRIDGE_SHA256:
        return None
    expected = BRIDGE_FILES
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


def _selected_preview_asset(slot):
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


def installed_document_runner(slot):
    """Return the installed bridge only when its exact trusted archive is present."""
    bridge = _verified_bridge(slot)
    if bridge is None:
        return None
    _, files = bridge
    try:
        selected = _selected_preview_asset(slot)
    except (OSError, ValueError):
        return None
    if selected is None or any(Path(name).stem in sys.modules for name in files if name.endswith(".py")):
        return None

    wasm = slot / "office-wasm"
    use_wasm = wasm.is_dir()

    def run(root, session):
        with TemporaryDirectory(prefix="Jarvis-DocumentBridge-") as directory:
            with _loaded_bridge(files, directory):
                runner = import_module("run_document_desktop").document_desktop(
                    slot / "guest", expected_digest=GUEST_SHA256, editable_pdf=True,
                    selected_xlsx=slot / "preview-xlsx.wasm",
                    office_wasm_assets=wasm if use_wasm else None,
                )
                return runner(root, session)

    return run


def document_package_slot(profile_root):
    # The application, not profile state, selects the exact compatible slot.
    version = sha256(bytes.fromhex(BRIDGE_SHA256 + GUEST_SHA256)).hexdigest()
    return profile_root / f"documents-{version[:24]}"


def profile_document_runner(profile_root):
    return installed_document_runner(document_package_slot(profile_root))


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
    selected = _selected_preview_asset(source)
    if selected is None:
        raise ValueError("document_preview_asset_missing")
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
            "documents_already_installed": "Belge bileşeni zaten var; mevcut kurulum değiştirilmedi.",
        }
        print(messages.get(str(exc), "Belge paketi doğrulanamadı veya kurulamadı; mevcut kurulum değiştirilmedi."),
              file=sys.stderr)
        return 1
    print("Belge bileşeni doğrulandı ve kuruldu. Jarvis yeniden açıldığında kullanılabilir.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
