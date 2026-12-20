"""Fail-closed policies for the developer Sandbox lifetime."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from jarvis.file_documents import FileObservationError
from sandbox_fixture_lifecycle import configuration, owned_sandbox_fixture_preview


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
                    with owned_sandbox_fixture_preview(cli, package, expected_digest=_expected_package(("source.zip", b"")), choose_target=lambda _: 2):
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
                    with owned_sandbox_fixture_preview(cli, package, expected_digest=_expected_package(("source.zip", b"")), choose_target=lambda _: 2):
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
                        with owned_sandbox_fixture_preview(package / "wsb.exe", package,
                                                           expected_digest=digest, choose_target=lambda _: 2):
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
                    with owned_sandbox_fixture_preview(package / "wsb.exe", package,
                                                       expected_digest=digest, choose_target=lambda _: 2):
                        self.fail("test never launches a guest")
