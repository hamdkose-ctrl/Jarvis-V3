"""Fail-closed policies for the developer Sandbox lifetime."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from jarvis.file_documents import FileObservationError
from sandbox_fixture_lifecycle import configuration, owned_sandbox_fixture_preview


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
                    with owned_sandbox_fixture_preview(cli, package, pdf_page=2,
                                                       xlsx_sheet="Energy", xlsx_range=(7,4,7,4)):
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
                    with owned_sandbox_fixture_preview(cli,package,pdf_page=2,
                                                       xlsx_sheet="Energy",xlsx_range=(7,4,7,4)):
                        self.fail("bootstrap failure was ignored")
            command.assert_called_once_with(cli,owned)
