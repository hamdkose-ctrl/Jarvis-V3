from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jarvis.document_runtime import office_pdf_component as office
from jarvis.file_documents import FileObservationError


class OfficeWasmAssetsTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.source = Path(stack.enter_context(TemporaryDirectory())).absolute()
        self.assets = {"soffice.wasm": b"\x00asm-test", "soffice.data": b"verified data",
                       "assets/vendor/zetajs/zeta.js": b"trusted javascript"}
        self.pins = {name: (len(data), sha256(data).hexdigest())
                     for name, data in self.assets.items()}
        stack.enter_context(patch.object(office, "WASM_OFFICE_ASSETS", self.pins, create=True))
        for name, data in self.assets.items():
            leaf = self.source / name
            leaf.parent.mkdir(parents=True, exist_ok=True)
            leaf.write_bytes(data)

    def test_yields_only_complete_verified_snapshot_and_cleans_after_use(self):
        (self.source / "extra.js").write_bytes(b"must not be copied")
        with office.verified_wasm_office_assets(self.source) as staged:
            self.assertNotEqual(self.source, staged)
            self.assertEqual({leaf.relative_to(staged).as_posix(): leaf.read_bytes()
                              for leaf in staged.rglob("*") if leaf.is_file()}, self.assets)
            (self.source / "soffice.wasm").write_bytes(b"changed")
            self.assertEqual((staged / "soffice.wasm").read_bytes(), self.assets["soffice.wasm"])
        self.assertFalse(staged.exists())

    def test_missing_or_same_size_modified_asset_never_yields(self):
        asset = self.source / "soffice.wasm"
        for replacement in (b"x" * len(self.assets["soffice.wasm"]), None):
            with self.subTest(replacement=replacement):
                if replacement is None:
                    asset.unlink()
                else:
                    asset.write_bytes(replacement)
                with self.assertRaises(FileObservationError):
                    with office.verified_wasm_office_assets(self.source):
                        self.fail("unverified engine was exposed")

    def test_oversize_asset_never_yields(self):
        (self.source / "soffice.data").write_bytes(self.assets["soffice.data"] + b"!")
        with self.assertRaises(FileObservationError):
            with office.verified_wasm_office_assets(self.source):
                self.fail("oversize engine was exposed")
