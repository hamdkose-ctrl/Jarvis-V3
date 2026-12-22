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


    def test_optional_office_failure_leaves_reviewed_readers_available(self):
        from jarvis import installed_documents as runtime

        script = b"def document_desktop(cli, guest, **options):\n    return lambda root, session: options\n"
        office = b"""ARCHIVE = 'writer-engine.zip'
ARCHIVE_PIN = '5cc3f82838ba7260203e4590ce03d00e1663d41f6a5167144f5c95d6be2166a0'
ARCHIVE_SIZE = 6
RUNTIME = {}
"""
        stream = BytesIO()
        with ZipFile(stream, "w") as bridge:
            bridge.writestr("run_document_desktop.py", script)
            bridge.writestr("office_pdf_component.py", office)
        with TemporaryDirectory() as scratch:
            host = Path(scratch).resolve() / "documents"
            host.mkdir()
            (host / "guest").mkdir()
            (host / "bridge.zip").write_bytes(stream.getvalue())
            with (patch.object(runtime, "BRIDGE_SHA256", sha256(stream.getvalue()).hexdigest()),
                  patch.object(runtime, "BRIDGE_FILES", ("run_document_desktop.py", "office_pdf_component.py")),
                  patch.object(runtime, "_sandbox_cli", return_value=host / "wsb.exe")):
                ordinary = installed_document_runner(host)(None, None)
                self.assertEqual(ordinary, {"expected_digest": runtime.GUEST_SHA256, "editable_pdf": True})
                legacy = host.parent / "legacy"
                legacy.mkdir()
                legacy_archive = legacy / "writer-engine.zip"
                legacy_archive.write_bytes(b"office")
                self.assertEqual(installed_document_runner(host, office_fallback=legacy)(None, None),
                                 dict(ordinary, office_archive=legacy_archive))
                archive = host / "writer-engine.zip"
                archive.write_bytes(b"unsafe")
                self.assertEqual(installed_document_runner(host)(None, None), ordinary)
                self.assertEqual(installed_document_runner(host, office_fallback=legacy)(None, None), ordinary)
                archive.write_bytes(b"office")
                self.assertEqual(installed_document_runner(host)(None, None),
                                 dict(ordinary, office_archive=archive))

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
                runner.assert_called_once_with(legacy)
                runner.reset_mock()
                current.mkdir()
                self.assertIsNone(runtime.profile_document_runner(root))
                runner.assert_called_once_with(current, office_fallback=legacy)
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
                  patch.object(runtime, "_sandbox_cli", return_value=None) as cli):
                with self.assertRaisesRegex(ValueError, "sandbox_unavailable"):
                    runtime.install_document_package(source, destination)
                self.assertFalse(destination.parent.exists())
                cli.return_value = root / "wsb.exe"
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
