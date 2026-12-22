from io import BytesIO
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from jarvis import installed_documents as product


class InstalledSelectedPreviewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        (self.source / "guest").mkdir(parents=True)
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("run_document_desktop.py", """
def document_desktop(cli, guest, **options):
    return lambda root, session: (cli, guest, options)
""")
            archive.writestr("wasm_preview_child.cjs", "verified reader")
            archive.writestr("sandbox_fixture_lifecycle.py", """
def _stage_verified_package(source, guest, expected):
    guest.mkdir()
""")
        (self.source / "bridge.zip").write_bytes(stream.getvalue())
        self.enterContext(patch.object(product, "BRIDGE_SHA256", sha256(stream.getvalue()).hexdigest()))
        self.enterContext(patch.object(product, "BRIDGE_FILES", ("run_document_desktop.py", "wasm_preview_child.cjs",
                                                                "sandbox_fixture_lifecycle.py")))
        self.enterContext(patch.object(product, "SELECTED_XLSX_SHA256", sha256(b"reader xlsx").hexdigest(), create=True))
        self.enterContext(patch.object(product, "_sandbox_cli", return_value=None))
        self.asset = self.source / "preview-xlsx.wasm"
        self.asset.write_bytes(b"reader xlsx")

    def test_installs_and_selects_verified_preview_without_windows_sandbox(self):
        installed = self.root / "installed"
        product.install_document_package(self.source, installed)
        cli, guest, options = product.installed_document_runner(installed)(None, None)
        self.assertIsNone(cli)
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
