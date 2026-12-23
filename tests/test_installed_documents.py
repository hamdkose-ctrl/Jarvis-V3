"""Document assets never supply executable host code."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.documents import installed_documents as runtime


class InstalledDocumentsTests(TestCase):
    def test_old_bridge_is_rejected_without_loading_code(self):
        with TemporaryDirectory() as scratch:
            slot = Path(scratch).resolve()
            (slot / "guest").mkdir()
            (slot / "bridge.zip").write_bytes(b"not application code")
            with patch.object(runtime, "_selected_preview_asset", return_value=b"verified"):
                self.assertIsNone(runtime.installed_document_runner(slot))
                with self.assertRaisesRegex(ValueError, "document_package_layout_mismatch"):
                    runtime.install_document_package(slot, slot / "new")

    def test_uses_application_owned_runner_and_fixed_guest_identity(self):
        with TemporaryDirectory() as scratch:
            slot = Path(scratch).resolve()
            (slot / "guest").mkdir()
            with (patch.object(runtime, "_selected_preview_asset", return_value=b"verified"),
                  patch("jarvis.document_runtime.run_document_desktop.document_desktop") as desktop):
                runner = runtime.installed_document_runner(slot)
                desktop.assert_not_called()
                session = Mock()
                runner("root", session)
                desktop.assert_called_once_with(slot / "guest", expected_digest=runtime.GUEST_SHA256,
                    editable_pdf=True, selected_xlsx=slot / "preview-xlsx.wasm", office_wasm_assets=None)
                desktop.return_value.assert_called_once_with("root", session)

    def test_current_package_has_versioned_slot_without_renaming_legacy(self):
        from jarvis.documents import installed_documents as runtime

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

    def test_verify_copy_rejects_tampering_and_never_overwrites(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            source = root / "prepared"
            member = "source/src/jarvis/document_runtime/workbook_worker.py"
            payload = source / "guest" / member
            payload.parent.mkdir(parents=True)
            good = b"good"
            pin = sha256(json.dumps([(member, len(good), sha256(good).hexdigest())],
                                    separators=(",", ":")).encode("ascii")).hexdigest()
            payload.write_bytes(b"bad")
            destination = root / "profile" / "documents"
            with (patch.object(runtime, "GUEST_SHA256", pin),
                  patch.object(runtime, "_selected_preview_asset", return_value=None) as asset):
                with self.assertRaisesRegex(ValueError, "document_preview_asset_missing"):
                    runtime.install_document_package(source, destination)
                self.assertFalse(destination.parent.exists())
                asset.return_value = b"verified"
                with self.assertRaisesRegex(ValueError, "package_mismatch"):
                    runtime.install_document_package(source, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(tuple(destination.parent.iterdir()), ())
                payload.write_bytes(good)
                runtime.install_document_package(source, destination)
                self.assertFalse((destination / "bridge.zip").exists())
                self.assertEqual((destination / "guest" / member).read_bytes(), good)
                with self.assertRaisesRegex(ValueError, "already_installed"):
                    runtime.install_document_package(source, destination)
                self.assertEqual((destination / "guest" / member).read_bytes(), good)
