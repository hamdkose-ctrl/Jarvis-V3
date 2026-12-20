"""Developer-only lifetime for one explicitly provisioned document Sandbox."""
from base64 import b64encode
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import UUID, uuid4
from xml.etree.ElementTree import Element, SubElement, tostring

from jarvis.file_documents import FileObservationError
from probe_staging import approved_directory
from sandbox_preview_bridge import _invoke
from sandbox_preview_bridge import sandbox_fixture_preview

HERE = Path(__file__).resolve().parent
PACKAGE = r"C:\JarvisPackage"


def configuration(package, inbox, outbox, boot_nonce=None):
    root = Element("Configuration")
    for name in ("Networking", "vGPU", "AudioInput", "VideoInput", "PrinterRedirection", "ClipboardRedirection"):
        SubElement(root, name).text = "Disable"
    maps = SubElement(root, "MappedFolders")
    for local, guest, readonly in ((package, PACKAGE, True), (inbox, r"C:\JarvisBridgeIn", True),
                                    (outbox, r"C:\JarvisReceipt", False)):
        mapping = SubElement(maps, "MappedFolder")
        for key, value in (("HostFolder", str(local)), ("SandboxFolder", guest),
                           ("ReadOnly", str(readonly).lower())):
            SubElement(mapping, key).text = value
    if boot_nonce is not None:
        if str(UUID(boot_nonce)) != boot_nonce:
            raise ValueError("invalid_sandbox_nonce")
        script = f"[IO.File]::WriteAllText('C:\\JarvisReceipt\\hello.txt','{boot_nonce}')"
        encoded = b64encode(script.encode("utf-16-le")).decode("ascii")
        SubElement(SubElement(root, "LogonCommand"), "Command").text = (
            f"powershell.exe -NoProfile -WindowStyle Hidden -EncodedCommand {encoded}")
    return tostring(root, encoding="unicode")


def _listing(cli):
    listed = _invoke(cli, ["list"]).get("WindowsSandboxEnvironments")
    if not isinstance(listed, list) or any(not isinstance(item, dict) or type(item.get("Id")) is not str
                                           for item in listed):
        raise FileObservationError("sandbox_listing_invalid")
    return {item["Id"].lower() for item in listed}


def _bootstrap_command(sandbox_id):
    script = f"""
$ErrorActionPreference='Stop'
[IO.File]::WriteAllText('C:\\JarvisReceipt\\boot-state.txt','entered_logon')
if (!(Test-Path -LiteralPath '{PACKAGE}\\source.zip')) {{ exit 75 }}
if (Test-Path -LiteralPath 'C:\\JarvisLab') {{ exit 76 }}
if (@(Get-NetAdapter | Where-Object {{$_.Status -eq 'Up'}}).Count -or
    @(Get-NetRoute | Where-Object {{$_.DestinationPrefix -in @('0.0.0.0/0','::/0')}}).Count -or
    @(Get-NetIPAddress | Where-Object {{$_.IPAddress -notin @('127.0.0.1','::1')}}).Count) {{ exit 82 }}
[IO.File]::WriteAllText('C:\\JarvisReceipt\\boot-state.txt','network_off')
& ([ScriptBlock]::Create([IO.File]::ReadAllText('C:\\JarvisBridgeIn\\sandbox_fixture_boot.ps1'))) -SessionId '{sandbox_id}'
exit $LASTEXITCODE
"""
    payload = b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {payload}"


def _launch_config(config):
    # Start via the registered .wsb launch path; CLI start alone advertised a
    # session here but never completed the guest logon.
    value = str(config).replace("'", "''")
    script = f"$ErrorActionPreference='Stop'; Start-Process -FilePath '{value}' -WindowStyle Hidden"
    encoded = b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise FileObservationError("sandbox_config_launch_failed")


def _wait_for_own_guest(cli, outbox, nonce):
    marker = outbox / "hello.txt"
    deadline = monotonic() + 45
    while monotonic() < deadline:
        sessions = _listing(cli)
        if len(sessions) > 1:
            raise FileObservationError("ambiguous_sandbox_ownership")
        if marker.is_file():
            with marker.open("rb") as f:
                actual = f.read(80)
            if actual != nonce.encode("ascii"):
                raise FileObservationError("sandbox_handshake_mismatch")
            if len(sessions) == 1:
                owned, = sessions
                if str(UUID(owned)) != owned:
                    raise FileObservationError("sandbox_listing_invalid")
                return owned
        sleep(0.4)
    raise FileObservationError("sandbox_ownership_receipt_missing")


def _provision(cli, sandbox_id, outbox):
    if _listing(cli) != {sandbox_id}:
        raise FileObservationError("sandbox_fixture_not_current")
    outcome = _invoke(cli, ["exec", "--id", sandbox_id, "--run-as", "ExistingLogin",
                            "--command", _bootstrap_command(sandbox_id)], timeout=55)
    marker = outbox / "guest.json"
    if outcome.get("ExitCode") != 0 or not marker.is_file():
        error = outbox / "boot-error.txt"
        if error.is_file():
            with error.open(encoding="utf-8") as f:
                raise FileObservationError("sandbox_boot_failed:" + f.read(250))
        raise FileObservationError("sandbox_boot_receipt_missing")
    with marker.open("rb") as f:
        ready = json.loads(f.read(1025))
    if ready != {"guestBooted": True, "admin": True, "session": sandbox_id}:
        raise FileObservationError("sandbox_boot_receipt_invalid")


def _stop_owned(cli, sandbox_id):
    # Some versions return no stdout even when stopping succeeds. Ownership
    # was checked by the caller; disappearance from the list is the receipt.
    subprocess.run([str(cli), "stop", "--id", sandbox_id, "--raw"], capture_output=True,
                   timeout=12, creationflags=subprocess.CREATE_NO_WINDOW, check=False)


@contextmanager
def owned_sandbox_fixture_preview(cli, package, *, pdf_page, xlsx_sheet, xlsx_range):
    """Use a fresh Windows guest, never adopt or terminate anybody else's."""
    cli = Path(cli)
    package = approved_directory(package)
    if not cli.is_absolute() or cli.name.casefold() != "wsb.exe" or not (package / "source.zip").is_file():
        raise FileObservationError("invalid_sandbox_fixture_package")
    if _listing(cli):
        raise FileObservationError("foreign_sandbox_running")
    boot_nonce = str(uuid4())
    with TemporaryDirectory(prefix="Jarvis15-OwnedSandbox-") as name:
        scratch = Path(name).resolve()
        inbox, outbox = scratch / "in", scratch / "out"
        inbox.mkdir()
        outbox.mkdir()
        for filename in ("sandbox_preview_bridge.py", "sandbox_fixture_boot.ps1"):
            shutil.copyfile(HERE / filename, inbox / filename)
        config = scratch / "fixture.wsb"
        config.write_text(configuration(package, inbox, outbox, boot_nonce), encoding="utf-8")
        if _listing(cli):
            raise FileObservationError("foreign_sandbox_running")
        sandbox_id = None
        try:
            _launch_config(config)
            sandbox_id = _wait_for_own_guest(cli, outbox, boot_nonce)
            _provision(cli, sandbox_id, outbox)
            yield sandbox_id, sandbox_fixture_preview(cli, sandbox_id, inbox, outbox,
                                                      pdf_page=pdf_page, xlsx_sheet=xlsx_sheet,
                                                      xlsx_range=xlsx_range)
        finally:
            if sandbox_id is not None and sandbox_id in _listing(cli):
                _stop_owned(cli, sandbox_id)
                deadline = monotonic() + 18
                while sandbox_id in _listing(cli):
                    if monotonic() >= deadline:
                        raise FileObservationError("sandbox_stop_unconfirmed")
                    sleep(0.4)
