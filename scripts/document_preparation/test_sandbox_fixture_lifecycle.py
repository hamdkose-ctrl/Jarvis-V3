"""Fail-closed policies for the developer Sandbox lifetime."""
from base64 import b64encode
from contextlib import contextmanager
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from jarvis.file_documents import FileObservationError
from sandbox_fixture_lifecycle import _owned_sandbox_transport, configuration, lazy_sandbox_fixture_preview
from sandbox_preview_bridge import NETWORK_OFF_GUARD


def _expected_package(*files):
    from hashlib import sha256
    import json
    rows = sorted((name, len(data), sha256(data).hexdigest()) for name, data in files)
    return sha256(json.dumps(rows, separators=(",", ":")).encode("ascii")).hexdigest()


class SandboxLifetimeTests(TestCase):
    def test_only_scratch_output_is_writable_and_all_redirects_are_off(self):
        root=fromstring(configuration(Path(r"C:\Fixture&Package"), Path(r"C:\FixtureInput"),
                                      Path(r"C:\FixtureOutput")))
        for name in ("Networking", "vGPU", "AudioInput", "VideoInput", "PrinterRedirection",
                     "ClipboardRedirection"):
            self.assertEqual(root.findtext(name), "Disable")
        self.assertEqual([(m.findtext("HostFolder"),m.findtext("SandboxFolder"),m.findtext("ReadOnly"))
                          for m in root.findall("MappedFolders/MappedFolder")],
                         [(str(Path(r"C:\Fixture&Package")),r"C:\JarvisPackage","true"),
                          (str(Path(r"C:\FixtureInput")),r"C:\JarvisBridgeIn","true"),
                          (str(Path(r"C:\FixtureOutput")),r"C:\JarvisReceipt","false")])
        self.assertIsNone(root.find("LogonCommand"))

    def test_existing_session_is_neither_adopted_nor_stopped(self):
        with TemporaryDirectory() as root:
            package=Path(root).resolve()
            (package/"source.zip").touch()
            cli=package/"wsb.exe"
            with (patch("sandbox_fixture_lifecycle._listing", return_value={"other"}),
                  patch("sandbox_fixture_lifecycle._invoke") as command,
                  patch("sandbox_fixture_lifecycle._launch_config") as launch):
                with self.assertRaisesRegex(FileObservationError, "foreign_sandbox_running"):
                    with _owned_sandbox_transport(cli, package, expected_digest=_expected_package(("source.zip", b""))):
                        self.fail("foreign Sandbox was reused")
            launch.assert_not_called()
            command.assert_not_called()

    def test_failure_stops_only_the_owned_id(self):
        owned="12345678-1234-4321-8899-0123456789ab"
        with TemporaryDirectory() as root:
            package=Path(root).resolve()
            (package/"source.zip").touch()
            cli=package/"wsb.exe"
            with (patch("sandbox_fixture_lifecycle.uuid4",return_value=owned),
                  patch("sandbox_fixture_lifecycle._listing",side_effect=[set(),set(),{owned,"other"},{"other"}]),
                  patch("sandbox_fixture_lifecycle._wait_for_own_guest",return_value=owned),
                  patch("sandbox_fixture_lifecycle._provision",side_effect=FileObservationError("boot_rejected")),
                  patch("sandbox_fixture_lifecycle.sleep"),
                  patch("sandbox_fixture_lifecycle._stop_owned") as command,
                  patch("sandbox_fixture_lifecycle._launch_config")):
                with self.assertRaisesRegex(FileObservationError,"boot_rejected"):
                    with _owned_sandbox_transport(cli, package, expected_digest=_expected_package(("source.zip", b""))):
                        self.fail("bootstrap failure was ignored")
            command.assert_called_once_with(cli,owned)
    def test_unapproved_package_never_launches(self):
        for change in ("wrong_digest", "changed", "missing", "extra"):
            with self.subTest(change=change), TemporaryDirectory() as root:
                package = Path(root).resolve()
                (package / "source.zip").write_bytes(b"good")
                digest = _expected_package(("source.zip", b"good"))
                if change == "wrong_digest":
                    digest = "0" * 64
                elif change == "changed":
                    (package / "source.zip").write_bytes(b"bad!")
                elif change == "missing":
                    (package / "source.zip").unlink()
                else:
                    (package / "extra.exe").touch()
                with (patch("sandbox_fixture_lifecycle._listing", return_value=set()),
                      patch("sandbox_fixture_lifecycle._launch_config") as launch):
                    with self.assertRaisesRegex(FileObservationError, "sandbox_fixture_package"):
                        with _owned_sandbox_transport(package / "wsb.exe", package,
                                                           expected_digest=digest):
                            self.fail("unapproved package reached the guest")
                    launch.assert_not_called()

    def test_sandbox_maps_verified_copy_not_original_package(self):
        with TemporaryDirectory() as root:
            package = Path(root).resolve()
            (package / "source.zip").write_bytes(b"good")
            digest = _expected_package(("source.zip", b"good"))
            def examine_config(config):
                mapped = Path(fromstring(config.read_text(encoding="utf-8")).findtext(
                    "MappedFolders/MappedFolder/HostFolder"))
                self.assertNotEqual(mapped, package)
                (package / "source.zip").write_bytes(b"bad!")
                self.assertEqual((mapped / "source.zip").read_bytes(), b"good")
                raise FileObservationError("checked_config")
            with (patch("sandbox_fixture_lifecycle._listing", return_value=set()),
                  patch("sandbox_fixture_lifecycle._launch_config", side_effect=examine_config)):
                with self.assertRaisesRegex(FileObservationError, "checked_config"):
                    with _owned_sandbox_transport(package / "wsb.exe", package,
                                                       expected_digest=digest):
                        self.fail("test never launches a guest")


class LazySandboxPreviewTests(TestCase):
    def test_nothing_starts_until_decode_and_then_same_guest_is_reused(self):
        events = []

        @contextmanager
        def transport(*args, **kwargs):
            events.append("open")
            try:
                def decode(suffix, data, coordinates, location):
                    events.append((suffix, coordinates, location))
                    return data
                yield "guest", decode
            finally:
                events.append("close")

        with patch("sandbox_fixture_lifecycle._owned_sandbox_transport", side_effect=transport) as start:
            with lazy_sandbox_fixture_preview("wsb.exe", "package", expected_digest="pin",
                                              choose_target=lambda _: 2) as reader:
                self.assertTrue(reader.supports(Path("doc.pdf")))
                self.assertFalse(reader.supports(Path("plain.txt")))
                decode = reader.bind_target(Path("doc.pdf"))
                start.assert_not_called()
                with self.assertRaisesRegex(FileObservationError, "format_changed"):
                    decode(".docx", b"x")
                start.assert_not_called()
                self.assertEqual(decode(".pdf", b"x"), b"x")
                self.assertEqual(reader.bind_target(Path("doc.docx"))(".docx", b"y"), b"y")
                start.assert_called_once()
            self.assertEqual(events, ["open", (".pdf", {"page": 2}, "page:2"),
                                      (".docx", {}, None), "close"])
            with self.assertRaisesRegex(FileObservationError, "preview_closed"):
                decode(".pdf", b"z")
            start.assert_called_once()

    def test_cancelled_target_and_unused_scope_never_launch(self):
        with patch("sandbox_fixture_lifecycle._owned_sandbox_transport") as start:
            with lazy_sandbox_fixture_preview("wsb.exe", "package", expected_digest="pin",
                                              choose_target=lambda _: None) as reader:
                with self.assertRaises(FileObservationError):
                    reader.bind_target(Path("cancelled.pdf"))
                start.assert_not_called()
            start.assert_not_called()

    def test_failed_boot_never_retries_or_decodes_unsafely(self):
        @contextmanager
        def unavailable(*args, **kwargs):
            raise FileObservationError("guest_failed")
            yield

        with patch("sandbox_fixture_lifecycle._owned_sandbox_transport", side_effect=unavailable) as start:
            with lazy_sandbox_fixture_preview("wsb.exe", "package", expected_digest="pin",
                                              choose_target=lambda _: 2) as reader:
                decode = reader.bind_target(Path("doc.pdf"))
                with self.assertRaisesRegex(FileObservationError, "guest_failed"):
                    decode(".pdf", b"x")
                with self.assertRaisesRegex(FileObservationError, "startup_failed"):
                    decode(".pdf", b"x")
                start.assert_called_once()


    def test_lost_isolation_closes_owned_guest_and_never_retries(self):
        from sandbox_preview_bridge import SandboxNetworkIsolationLost, sandbox_fixture_transport

        identifier = "12345678-1234-4321-8899-0123456789ab"
        events = []
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            inbox, output = root / "in", root / "out"
            inbox.mkdir()
            output.mkdir()
            exe = root / "wsb.exe"

            @contextmanager
            def owned(*args, **kwargs):
                try:
                    yield identifier, sandbox_fixture_transport(exe, identifier, inbox, output)
                finally:
                    self.assertEqual(list(inbox.iterdir()), [])
                    self.assertEqual(list(output.iterdir()), [])
                    events.append("stopped")

            def invoke(_cli, args, **options):
                if args == ["list"]:
                    return {"WindowsSandboxEnvironments": [{"Id": identifier}]}
                self.assertEqual(args[:3], ["exec", "--id", identifier])
                self.assertEqual(len(tuple(inbox.glob("*.bin"))), 1)
                events.append("network_guard_refused")
                return {"ExitCode": 82}

            with (patch("sandbox_preview_bridge.sys.platform", "win32"),
                  patch("sandbox_preview_bridge._invoke", side_effect=invoke) as command,
                  patch("sandbox_fixture_lifecycle._owned_sandbox_transport", side_effect=owned) as start,
                  lazy_sandbox_fixture_preview(exe, root, expected_digest="pin", choose_target=lambda _: 2) as reader):
                decode = reader.bind_target(Path("report.pdf"))
                with self.assertRaises(SandboxNetworkIsolationLost):
                    decode(".pdf", b"synthetic PDF")
                self.assertEqual(events, ["network_guard_refused", "stopped"])
                with self.assertRaises(SandboxNetworkIsolationLost):
                    decode(".pdf", b"new synthetic PDF")
                self.assertEqual(command.call_count, 2)
                start.assert_called_once()
            self.assertEqual(events, ["network_guard_refused", "stopped"])


class SandboxNetworkGuardTests(TestCase):
    @skipUnless(sys.platform == "win32", "fixed Windows PowerShell network guard")
    def test_blocks_each_network_condition_and_query_failure(self):
        windows = Path(os.environ["SystemRoot"])
        shell = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
        fake = r"""
$case = '@CASE@'
function Get-CimInstance {
    param($Namespace, $ClassName, $Property, $ErrorAction)
    if ($Namespace -ne 'root/StandardCimv2' -or $ErrorAction -ne 'Stop') { throw 'invalid probe' }
    if ($case -eq 'query_error') { throw 'mock CIM failure' }
    switch ($ClassName) {
        'MSFT_NetAdapter' {
            if ($case -eq 'adapter') { [pscustomobject]@{InterfaceOperationalStatus=1} }
            else { [pscustomobject]@{InterfaceOperationalStatus=2} }
        }
        'MSFT_NetRoute' {
            if ($case -eq 'route4') { [pscustomobject]@{DestinationPrefix='0.0.0.0/0'} }
            elseif ($case -eq 'route6') { [pscustomobject]@{DestinationPrefix='::/0'} }
            else { [pscustomobject]@{DestinationPrefix='127.0.0.0/8'} }
        }
        'MSFT_NetIPAddress' {
            if ($case -eq 'address') { [pscustomobject]@{IPAddress='192.0.2.1'} }
            else {
                [pscustomobject]@{IPAddress='127.0.0.1'}
                [pscustomobject]@{IPAddress='::1'}
            }
        }
        default { throw 'unexpected class' }
    }
}
"""
        for case, code in (("offline", 0), ("adapter", 82), ("route4", 82), ("route6", 82),
                           ("address", 82), ("query_error", 82)):
            with self.subTest(case=case):
                script = fake.replace("@CASE@", case) + NETWORK_OFF_GUARD + "\nexit 0\n"
                encoded = b64encode(script.encode("utf-16-le")).decode("ascii")
                result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                        capture_output=True, timeout=8, check=False)
                self.assertEqual(result.returncode, code, result.stderr)
