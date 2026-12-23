"""Opt-in verified document assets; the application owns the runtime code."""
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from stat import S_ISDIR, S_ISREG
import sys
from tempfile import TemporaryDirectory

from jarvis.document_runtime.package_verification import GUEST_SHA256

SELECTED_XLSX_SHA256 = "e0ba69748ce97ff694ef6053ecdc26b8e9bae20a944176a15526dc6f5c3558dc"

def _plain(path, predicate):
    info = path.lstat()
    return predicate(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _asset_layout(slot):
    try:
        if not (_plain(slot, S_ISDIR) and _plain(slot / "guest", S_ISDIR)):
            return False
    except OSError:
        return False
    try:
        (slot / "bridge.zip").lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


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
    """Use only the application-owned runtime and prepared asset layout."""
    if not _asset_layout(slot):
        return None
    try:
        if _selected_preview_asset(slot) is None:
            return None
    except (OSError, ValueError):
        return None
    wasm = slot / "office-wasm"
    use_wasm = wasm.is_dir()

    def run(root, session):
        from jarvis.document_runtime.run_document_desktop import document_desktop

        runner = document_desktop(
            slot / "guest", expected_digest=GUEST_SHA256, editable_pdf=True,
            selected_xlsx=slot / "preview-xlsx.wasm", office_wasm_assets=wasm if use_wasm else None,
        )
        return runner(root, session)

    return run


def document_package_slot(profile_root):
    # The application, not profile state, selects the exact compatible slot.
    version = sha256(bytes.fromhex(GUEST_SHA256 + SELECTED_XLSX_SHA256)).hexdigest()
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
    if not _asset_layout(source):
        raise ValueError("document_package_layout_mismatch")
    from jarvis.document_runtime.package_verification import _stage_verified_package

    selected = _selected_preview_asset(source)
    if selected is None:
        raise ValueError("document_preview_asset_missing")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not _plain(destination.parent, S_ISDIR):
        raise ValueError("unsafe_document_profile")
    with TemporaryDirectory(prefix="Jarvis-DocumentInstall-", dir=destination.parent) as scratch:
        staged = Path(scratch) / "documents"
        staged.mkdir()
        _stage_verified_package(source / "guest", staged / "guest", GUEST_SHA256)
        engine = source / "office-wasm"
        try:
            engine.lstat()
        except FileNotFoundError:
            pass
        else:
            from jarvis.document_runtime.office_pdf_component import verified_wasm_office_assets

            with verified_wasm_office_assets(engine) as verified:
                copytree(verified, staged / "office-wasm")
        (staged / "preview-xlsx.wasm").write_bytes(selected)
        # On Windows rename does not replace an existing destination.
        staged.rename(destination)


def main():
    import argparse
    from jarvis.paths import development_profile

    parser = argparse.ArgumentParser(description="Hazır, çevrimdışı Jarvis belge paketini kur.")
    parser.add_argument("package", type=Path, help="guest klasörü ve doğrulanmış belge bileşenleri bulunan paket dizini")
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
