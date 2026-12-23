from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jarvis.documents import installed_documents as product


class InstalledSelectedPreviewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        (self.source / "guest").mkdir(parents=True)
        self.enterContext(patch("jarvis.document_runtime.run_document_desktop.document_desktop",
                                side_effect=lambda guest, **options: lambda root, session: (guest, options)))
        self.enterContext(patch("jarvis.document_runtime.package_verification._stage_verified_package",
                                side_effect=lambda source, guest, expected: guest.mkdir()))
        self.enterContext(patch.object(product, "SELECTED_XLSX_SHA256", sha256(b"reader xlsx").hexdigest(), create=True))
        self.asset = self.source / "preview-xlsx.wasm"
        self.asset.write_bytes(b"reader xlsx")

    def test_installs_and_selects_verified_preview_without_windows_sandbox(self):
        installed = self.root / "installed"
        product.install_document_package(self.source, installed)
        guest, options = product.installed_document_runner(installed)(None, None)
        self.assertEqual(guest, installed / "guest")
        self.assertEqual(options["selected_xlsx"], installed / self.asset.name)

    def test_changed_optional_reader_never_installs_or_runs(self):
        installed = self.root / "installed"
        product.install_document_package(self.source, installed)
        (installed / self.asset.name).write_bytes(b"tampered")
        self.assertIsNone(product.installed_document_runner(installed))
        self.asset.write_bytes(b"tampered")
        rejected = self.root / "rejected"
        with self.assertRaisesRegex(ValueError, "document_preview_asset_mismatch"):
            product.install_document_package(self.source, rejected)
        self.assertFalse(rejected.exists())
