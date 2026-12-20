"""Opt-in installed document bridge. No discovery on PATH or automatic install."""
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from pathlib import Path
from stat import S_ISDIR, S_ISREG
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

# From the reviewed ab6a021 fixture; the profile cannot substitute either pin.
BRIDGE_SHA256 = "9ef337742146162163e0ed474a7cbdd2e6d6edf0b45bcaeb381cf0238fb89f8f"
GUEST_SHA256 = "23a6dce5eb5a1bf9f352270d72c8c0ecbae930dd01533a071a13a378db355ec5"
BRIDGE_FILES = (
    "codec_protocol.py", "office_pdf_component.py", "prepare_wasm_readers.py",
    "probe_staging.py", "run_document_desktop.py", "sandbox_fixture_boot.ps1",
    "sandbox_fixture_lifecycle.py", "sandbox_preview_bridge.py", "wasm_preview_session.py",
    "windows_job_probe.py",
)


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


def installed_document_runner(slot):
    """Return the installed bridge only when its exact trusted archive is present."""
    bridge, guest = slot / "bridge.zip", slot / "guest"
    try:
        if not (_plain(slot, S_ISDIR) and _plain(guest, S_ISDIR) and _plain(bridge, S_ISREG)):
            return None
        with bridge.open("rb") as stream:
            data = stream.read(128 * 1024 + 1)
    except OSError:
        return None
    if len(data) > 128 * 1024 or sha256(data).hexdigest() != BRIDGE_SHA256:
        return None
    cli = _sandbox_cli()
    if cli is None:
        return None
    with ZipFile(BytesIO(data)) as archive:
        members = archive.namelist()
        if len(members) != len(BRIDGE_FILES) or set(members) != set(BRIDGE_FILES):
            return None
        files = {name: archive.read(name) for name in BRIDGE_FILES}
    module_names = {Path(name).stem for name in files if name.endswith(".py")}
    if module_names.intersection(sys.modules):
        return None

    def run(root, session):
        with TemporaryDirectory(prefix="Jarvis-DocumentBridge-") as directory:
            stage = Path(directory)
            for name, payload in files.items():
                with (stage / name).open("xb") as stream:
                    stream.write(payload)
            sys.path.insert(0, directory)
            try:
                runner = import_module("run_document_desktop").document_desktop(
                    cli, guest, expected_digest=GUEST_SHA256, editable_pdf=True,
                )
                return runner(root, session)
            finally:
                sys.path.remove(directory)
                for name in module_names:
                    sys.modules.pop(name, None)

    return run
