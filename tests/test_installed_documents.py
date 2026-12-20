"""Normal desktop enables only the pinned, explicitly provisioned bridge."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from jarvis.installed_documents import installed_document_runner


class InstalledDocumentsTests(TestCase):
    def test_missing_or_tampered_bridge_does_not_select_an_installed_runner(self):
        with TemporaryDirectory() as scratch:
            host = Path(scratch).resolve() / "documents"
            host.mkdir()
            (host / "guest").mkdir()
            with patch("jarvis.installed_documents._sandbox_cli") as cli:
                self.assertIsNone(installed_document_runner(host))
                (host / "bridge.zip").write_bytes(b"not the approved bridge")
                self.assertIsNone(installed_document_runner(host))
            cli.assert_not_called()

    def test_verified_bridge_uses_fixed_guest_identity_and_does_not_run_until_called(self):
        from jarvis import installed_documents as runtime

        script = b"def document_desktop(cli, guest, *, expected_digest, editable_pdf=False):\n    return lambda root, session: (cli.name, guest.name, expected_digest, editable_pdf, session(root))\n"
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("run_document_desktop.py", script)
        with TemporaryDirectory() as scratch:
            host = Path(scratch).resolve() / "documents"
            host.mkdir()
            (host / "guest").mkdir()
            (host / "bridge.zip").write_bytes(stream.getvalue())
            with (patch.object(runtime, "BRIDGE_SHA256", sha256(stream.getvalue()).hexdigest()),
                  patch.object(runtime, "BRIDGE_FILES", ("run_document_desktop.py",)),
                  patch.object(runtime, "_sandbox_cli", return_value=host / "wsb.exe")):
                runner = installed_document_runner(host)
                session = Mock(return_value="ok")
                session.assert_not_called()
                self.assertEqual(runner("root", session), ("wsb.exe", "guest", runtime.GUEST_SHA256, True, "ok"))
                session.assert_called_once_with("root")
