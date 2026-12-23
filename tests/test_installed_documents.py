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
            self.assertIsNone(installed_document_runner(host))
            (host / "bridge.zip").write_bytes(b"not the approved bridge")
            self.assertIsNone(installed_document_runner(host))

    def test_verified_bridge_uses_fixed_guest_identity_and_does_not_run_until_called(self):
        from jarvis import installed_documents as runtime

        script = b"def document_desktop(guest, *, expected_digest, editable_pdf, selected_xlsx, office_wasm_assets):\n    return lambda root, session: (guest.name, expected_digest, editable_pdf, session(root))\n"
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
                  patch.object(runtime, "_selected_preview_asset", return_value=b"verified")):
                runner = installed_document_runner(host)
                session = Mock(return_value="ok")
                session.assert_not_called()
                self.assertEqual(runner("root", session), ("guest", runtime.GUEST_SHA256, True, "ok"))
                session.assert_called_once_with("root")


    def test_current_package_has_versioned_slot_without_renaming_legacy(self):
        from jarvis import installed_documents as runtime

        with TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            legacy = root / "documents"
            legacy.mkdir()
            (legacy / "keep").write_bytes(b"old pilot")
            current = runtime.document_package_slot(root)
            self.assertNotEqual(current, legacy)
            self.assertEqual(current.parent, root)
            with patch.object(runtime, "GUEST_SHA256", "f" * 64):
                self.assertNotEqual(runtime.document_package_slot(root), current)
            with patch.object(runtime, "installed_document_runner", return_value=None) as runner:
                self.assertIsNone(runtime.profile_document_runner(root))
                runner.assert_called_once_with(current)
                runner.reset_mock()
                current.mkdir()
                self.assertIsNone(runtime.profile_document_runner(root))
                runner.assert_called_once_with(current)
            self.assertEqual((legacy / "keep").read_bytes(), b"old pilot")

    def test_explicit_package_install_is_atomic_and_never_overwrites(self):
        from jarvis import installed_documents as runtime

        with TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            source = root / "prepared"
            source.mkdir()
            guest = source / "guest"
            guest.mkdir()
            payload = guest / "source.zip"
            payload.write_bytes(b"bad")
            bridge = source / "bridge.zip"
            with ZipFile(bridge, "w") as archive:
                archive.writestr("sandbox_fixture_lifecycle.py", """def _stage_verified_package(source, target, expected):
    data = (source / 'source.zip').read_bytes()
    if data != b'good':
        raise ValueError('fixture mismatch')
    target.mkdir()
    (target / 'source.zip').write_bytes(data)
""")
            destination = root / "profile" / "documents"
            with (patch.object(runtime, "BRIDGE_SHA256", sha256(bridge.read_bytes()).hexdigest()),
                  patch.object(runtime, "BRIDGE_FILES", ("sandbox_fixture_lifecycle.py",)),
                  patch.object(runtime, "_selected_preview_asset", return_value=None) as asset):
                with self.assertRaisesRegex(ValueError, "document_preview_asset_missing"):
                    runtime.install_document_package(source, destination)
                self.assertFalse(destination.parent.exists())
                asset.return_value = b"verified"
                with self.assertRaisesRegex(ValueError, "fixture mismatch"):
                    runtime.install_document_package(source, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(tuple(destination.parent.iterdir()), ())
                payload.write_bytes(b"good")
                runtime.install_document_package(source, destination)
                self.assertEqual((destination / "guest" / "source.zip").read_bytes(), b"good")
                self.assertEqual((destination / "bridge.zip").read_bytes(), bridge.read_bytes())
                with self.assertRaisesRegex(ValueError, "already_installed"):
                    runtime.install_document_package(source, destination)
                self.assertEqual((destination / "guest" / "source.zip").read_bytes(), b"good")
