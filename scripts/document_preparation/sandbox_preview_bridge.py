"""Opt-in document fixture transport for a pre-provisioned, network-off WSB.

Only generated fixtures may use this lab adapter. No normal Jarvis startup
integration, session provisioning, or unprotected fallback lives here.
"""
from base64 import b64encode
from dataclasses import asdict
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
from uuid import UUID, uuid4

from codec_protocol import decode_response, digest, encode_response
from probe_staging import approved_directory
from jarvis.file_documents import FileObservationError, LocalStructuredPreview, SourceValue, read_selected_bytes
from jarvis.windows_file_effects import observe_read_candidate

INPUT = r"C:\JarvisBridgeIn"
RECEIPT = r"C:\JarvisReceipt"
LAB = r"C:\JarvisLab"
INPUT_LIMIT = 64 * 1024
OUTPUT_LIMIT = 16 * 1024
FORMATS = (".pdf", ".docx", ".xlsx")
PROOF = "network_off_readonly_input"
NODE_SHA = "f5109dc868ec38703ad8f305e0aceece717cb60d4889873f434017af4e96cccb"


class SandboxFixturePreview(LocalStructuredPreview):
    def supports(self, path):
        return Path(path).suffix.casefold() in FORMATS


def parse_receipt(raw, data, nonce):
    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=OUTPUT_LIMIT,
                                  value_budget=32, character_budget=8192)
    if flags != [PROOF, nonce]:
        raise FileObservationError("sandbox_receipt_unbound")
    return tuple(SourceValue(**row) for row in rows)


def _guarded_guest_command(nonce):
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("invalid_sandbox_nonce")
    # Only the random request ID enters this fixed command; no document data,
    # name, format or selector is interpolated as executable text.
    script = f"""
$ErrorActionPreference='Stop'
$m=[IO.File]::ReadAllText('{RECEIPT}\\guest.json')|ConvertFrom-Json
if($m.guestBooted -ne $true -or $m.admin -ne $true){{exit 81}}
if(@(Get-NetAdapter | Where-Object {{$_.Status -eq 'Up'}}).Count -or
   @(Get-NetRoute | Where-Object {{$_.DestinationPrefix -in @('0.0.0.0/0','::/0')}}).Count -or
   @(Get-NetIPAddress | Where-Object {{$_.IPAddress -notin @('127.0.0.1','::1')}}).Count){{exit 82}}
$env:PYTHONPATH='{LAB}\\src;{LAB}\\scripts\\document_preparation'
& '{LAB}\\py\\python.exe' -B '{INPUT}\\sandbox_preview_bridge.py' --guest '{nonce}'
exit $LASTEXITCODE
"""
    token = b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {token}"


def _invoke(cli, args, *, timeout=15):
    result = subprocess.run([str(cli), *args, "--raw"], capture_output=True, timeout=timeout,
                            creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    if result.returncode != 0 or not 1 <= len(result.stdout) <= 65536:
        raise FileObservationError("sandbox_cli_failed")
    envelope = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(envelope, dict):
        raise FileObservationError("sandbox_cli_failed")
    return envelope


def sandbox_fixture_preview(cli, sandbox_id, inbox, outbox, *, pdf_page, xlsx_sheet, xlsx_range):
    """Bind the existing read path to only the explicitly provisioned lab VM."""
    if sys.platform != "win32":
        raise FileObservationError("sandbox_windows_required")
    cli, inbox, outbox = map(Path, (cli, inbox, outbox))
    if (not all(p.is_absolute() for p in (cli, inbox, outbox))
            or cli.name.casefold() != "wsb.exe" or inbox == outbox
            or inbox.is_relative_to(outbox) or outbox.is_relative_to(inbox)):
        raise FileObservationError("invalid_sandbox_fixture_paths")
    inbox, outbox = map(approved_directory, (inbox, outbox))
    sandbox_id = str(UUID(sandbox_id))
    lock = Lock()

    def decode(suffix, data):
        if suffix not in FORMATS or type(data) is not bytes or not 1 <= len(data) <= INPUT_LIMIT:
            raise FileObservationError("invalid_sandbox_fixture_input")
        nonce = uuid4().hex
        request = inbox / (nonce + ".json")
        source = inbox / (nonce + ".bin")
        receipt = outbox / (nonce + ".json")
        with lock:
            owned = []
            try:
                listed = _invoke(cli, ["list"]).get("WindowsSandboxEnvironments")
                if listed != [{"Id": sandbox_id}]:
                    raise FileObservationError("sandbox_fixture_not_current")
                if receipt.exists():
                    raise FileObservationError("sandbox_receipt_already_exists")
                with source.open("xb") as f:
                    owned.append(source)
                    f.write(data)
                with request.open("x", encoding="utf-8") as f:
                    owned.append(request)
                    json.dump({"suffix": suffix, "sha256": digest(data), "page": pdf_page,
                               "sheet": xlsx_sheet, "range": xlsx_range}, f, ensure_ascii=True)
                owned.append(receipt)
                outcome = _invoke(cli, ["exec", "--id", sandbox_id, "--run-as", "ExistingLogin",
                                        "--command", _guarded_guest_command(nonce)])
                if type(outcome.get("ExitCode")) is not int or outcome["ExitCode"] != 0:
                    raise FileObservationError("sandbox_fixture_failed")
                raw = read_selected_bytes(observe_read_candidate(receipt), byte_budget=OUTPUT_LIMIT)
                return parse_receipt(raw, data, nonce)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise FileObservationError("sandbox_fixture_failed") from exc
            finally:
                for leaf in reversed(owned):
                    leaf.unlink(missing_ok=True)

    return SandboxFixturePreview(decode)


def guest(nonce):
    from wasm_preview_session import synthetic_preview

    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("invalid_sandbox_nonce")
    inbox, outbox, lab = map(Path, (INPUT, RECEIPT, LAB))
    # A writable input mapping would violate the lab contract even though
    # only a synthetic scratch folder is ever mapped.
    sentinel = inbox / (nonce + ".readonly-test")
    try:
        with sentinel.open("xb"):
            pass
    except PermissionError:
        pass
    else:
        sentinel.unlink()
        raise ValueError("sandbox_input_not_readonly")
    with (inbox / (nonce + ".json")).open("rb") as f:
        meta = json.loads(f.read(4097))
    with (inbox / (nonce + ".bin")).open("rb") as f:
        data = f.read(INPUT_LIMIT + 1)
    if not 1 <= len(data) <= INPUT_LIMIT or digest(data) != meta["sha256"]:
        raise ValueError("sandbox_source_mismatch")
    node = lab / "bin" / "node.exe"
    if digest(node.read_bytes()) != NODE_SHA:
        raise ValueError("sandbox_node_changed")
    reader = synthetic_preview(node, lab / "assets", pdf_page=meta["page"],
                               xlsx_sheet=meta["sheet"], xlsx_range=tuple(meta["range"]),
                               include_docx=True, appcontainer_profile="Jarvis.Readers.Fixture",
                               approved_root=lab / "approved")
    values = reader.decode(meta["suffix"], data)
    payload = encode_response(digest(data), [asdict(v) for v in values], [PROOF, nonce],
                              output_budget=OUTPUT_LIMIT)
    with (outbox / (nonce + ".json")).open("xb") as f:
        f.write(payload)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--guest":
        raise SystemExit(2)
    guest(sys.argv[2])
