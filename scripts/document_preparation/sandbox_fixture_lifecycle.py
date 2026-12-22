"""Developer-only lifetime for one explicitly provisioned document Sandbox."""
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
from ntpath import isreserved
import os
from pathlib import Path
import shutil
from stat import S_ISDIR, S_ISREG
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep
from uuid import UUID, uuid4
from xml.etree.ElementTree import Element, SubElement, tostring

from jarvis.file_documents import FileObservationError
from probe_staging import approved_directory
from sandbox_preview_bridge import (FORMATS, NETWORK_OFF_GUARD, SandboxNetworkIsolationLost,
                                    _invoke, fixture_input_budget,
                                    fixture_preview, sandbox_fixture_transport)

HERE = Path(__file__).resolve().parent
PACKAGE = r"C:\JarvisPackage"


def configuration(package, inbox, outbox, boot_nonce=None, *, office=None):
    root = Element("Configuration")
    for name in ("Networking", "vGPU", "AudioInput", "VideoInput", "PrinterRedirection", "ClipboardRedirection"):
        SubElement(root, name).text = "Disable"
    maps = SubElement(root, "MappedFolders")
    folders = [(package, PACKAGE, True), (inbox, r"C:\JarvisBridgeIn", True), (outbox, r"C:\JarvisReceipt", False)]
    if office is not None:
        from office_pdf_component import MOUNT

        folders.append((office, MOUNT, True))
    for local, guest, readonly in folders:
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
{NETWORK_OFF_GUARD}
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
    if type(outcome.get("ExitCode")) is int and outcome["ExitCode"] == 82:
        raise SandboxNetworkIsolationLost("sandbox_network_not_isolated")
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


def _stage_verified_package(package, staged, expected_digest):
    """Copy only fixture bytes and map only the verified private snapshot."""
    if (type(expected_digest) is not str or len(expected_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_digest)):
        raise FileObservationError("invalid_sandbox_fixture_package_digest")
    directories = [package]
    rows, seen = [], set()
    remaining = 256 * 1024 * 1024
    try:
        while directories:
            for path in directories.pop().iterdir():
                rel = path.relative_to(package)
                label = rel.as_posix()
                key = label.casefold()
                info = path.lstat()
                if (len(seen) >= 2048 or len(rel.parts) > 24 or key in seen
                        or isreserved(path.name) or getattr(info, "st_file_attributes", 0) & 0x400):
                    raise FileObservationError("unsafe_sandbox_fixture_package_entry")
                seen.add(key)
                if S_ISDIR(info.st_mode):
                    directories.append(path)
                    continue
                if not S_ISREG(info.st_mode) or info.st_size > remaining:
                    raise FileObservationError("unsafe_sandbox_fixture_package_entry")
                target = staged / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                digest, size = sha256(), 0
                with path.open("rb") as source, target.open("xb") as output:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if size > info.st_size:
                            raise FileObservationError("sandbox_fixture_package_changed")
                        digest.update(chunk)
                        output.write(chunk)
                if size != info.st_size:
                    raise FileObservationError("sandbox_fixture_package_changed")
                remaining -= size
                rows.append((label, size, digest.hexdigest()))
    except OSError as exc:
        raise FileObservationError("sandbox_fixture_package_unavailable") from exc
    snapshot = json.dumps(sorted(rows), separators=(",", ":")).encode("ascii")
    if (not any(name == "source.zip" for name, _, _ in rows)
            or sha256(snapshot).hexdigest() != expected_digest):
        raise FileObservationError("sandbox_fixture_package_mismatch")


@contextmanager
def _owned_sandbox_transport(cli, package, *, expected_digest, office_archive=None):
    """Use a fresh Windows guest, never adopt or terminate anybody else's."""
    cli = Path(cli)
    package = approved_directory(package)
    if not cli.is_absolute() or cli.name.casefold() != "wsb.exe":
        raise FileObservationError("invalid_sandbox_fixture_package")
    if _listing(cli):
        raise FileObservationError("foreign_sandbox_running")
    boot_nonce = str(uuid4())
    with TemporaryDirectory(prefix="Jarvis15-OwnedSandbox-") as name:
        scratch = Path(name).resolve()
        inbox, outbox = scratch / "in", scratch / "out"
        staged = scratch / "package"
        _stage_verified_package(package, staged, expected_digest)
        inbox.mkdir()
        outbox.mkdir()
        for filename in ("sandbox_preview_bridge.py", "sandbox_fixture_boot.ps1"):
            shutil.copyfile(HERE / filename, inbox / filename)
        config = scratch / "fixture.wsb"
        office = None
        if office_archive is not None:
            from office_pdf_component import stage_office

            office = scratch / "office-package"
            stage_office(office_archive, office)
        config.write_text(configuration(staged, inbox, outbox, boot_nonce, office=office), encoding="utf-8")
        if _listing(cli):
            raise FileObservationError("foreign_sandbox_running")
        sandbox_id = None
        try:
            _launch_config(config)
            sandbox_id = _wait_for_own_guest(cli, outbox, boot_nonce)
            _provision(cli, sandbox_id, outbox)
            yield sandbox_id, sandbox_fixture_transport(cli, sandbox_id, inbox, outbox)
        finally:
            if sandbox_id is not None and sandbox_id in _listing(cli):
                _stop_owned(cli, sandbox_id)
                deadline = monotonic() + 18
                while sandbox_id in _listing(cli):
                    if monotonic() >= deadline:
                        raise FileObservationError("sandbox_stop_unconfirmed")
                    sleep(0.4)


@contextmanager
def lazy_sandbox_fixture_preview(cli, package, *, expected_digest, choose_target, office_archive=None,
                                 selected_decode=None):
    """Keep one isolated test guest per document scope, not per selection."""
    lock = Lock()
    closed = attempted = network_refused = False
    transport = None
    stack = ExitStack()

    def decode(suffix, data, coordinates, location, **options):
        nonlocal attempted, network_refused, transport
        if ((suffix not in FORMATS and coordinates.get("image_pdf") is not True)
                or type(data) is not bytes or not 1 <= len(data) <= fixture_input_budget(suffix, coordinates)):
            raise FileObservationError("invalid_sandbox_fixture_input")
        with lock:
            if closed:
                raise FileObservationError("sandbox_preview_closed")
            if network_refused:
                raise SandboxNetworkIsolationLost("sandbox_network_not_isolated")
            if transport is None:
                if attempted:
                    raise FileObservationError("sandbox_startup_failed")
                attempted = True
                try:
                    _, transport = stack.enter_context(_owned_sandbox_transport(
                        cli, package, expected_digest=expected_digest,
                        **({"office_archive": office_archive} if office_archive is not None else {}),
                    ))
                except SandboxNetworkIsolationLost:
                    network_refused = True
                    raise
                except FileObservationError:
                    raise
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise FileObservationError("sandbox_startup_failed") from exc
            try:
                return transport(suffix, data, coordinates, location, **options)
            except SandboxNetworkIsolationLost:
                network_refused = True
                stack.close()
                raise

    try:
        yield fixture_preview(choose_target, decode, selected_decode=selected_decode)
    finally:
        with lock:
            closed = True
            stack.close()
