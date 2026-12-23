import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


def fixture(name):
    payload = {f"package/{name}.wasm": b"\x00asm\x01\x00\x00\x00",
               "package/LICENSE": b"fixture license", "package/NOTICE": b"fixture notices",
               "package/unrelated.js": b"must not be copied"}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for filename, data in payload.items():
            info = tarfile.TarInfo(filename)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    contents = buf.getvalue()
    return contents, base64.b64encode(hashlib.sha512(contents).digest()).decode(), hashlib.sha256(
        payload[f"package/{name}.wasm"]).hexdigest()


class PrepareWasmReaderTests(unittest.TestCase):
    def test_prepares_only_pinned_assets_with_license_in_a_new_directory(self):
        from jarvis.document_runtime import prepare_wasm_readers as prep
        for mode in ("ready", "corrupt", "occupied"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                specs, inputs = {}, {}
                for kind in ("pdf", "xlsx"):
                    data, archive_hash, asset_hash = fixture(kind)
                    inputs[kind] = root / f"{kind}.tgz"
                    inputs[kind].write_bytes(data + (b"x" if mode == "corrupt" and kind == "xlsx" else b""))
                    specs[kind] = prep.Asset(kind, "1", len(data), archive_hash, asset_hash,
                                             f"package/{kind}.wasm", "package/LICENSE", "package/NOTICE")
                out = root / "readers"
                if mode == "occupied":
                    out.mkdir()
                    (out / "keep").write_bytes(b"do not overwrite")
                with patch.object(prep, "ASSETS", specs):
                    if mode == "corrupt":
                        with self.assertRaises(prep.AssetError):
                            prep.prepare(inputs, out)
                        self.assertFalse(out.exists())
                    elif mode == "occupied":
                        with self.assertRaises(FileExistsError):
                            prep.prepare(inputs, out)
                        self.assertEqual(list(out.iterdir()), [out / "keep"])
                        self.assertEqual((out / "keep").read_bytes(), b"do not overwrite")
                    else:
                        prep.prepare(inputs, out)
                        self.assertEqual({p.name for p in out.iterdir()}, {"pdf.wasm", "xlsx.wasm",
                            "pdf-LICENSE.txt", "pdf-NOTICES.txt", "xlsx-LICENSE.txt", "xlsx-NOTICES.txt",
                            "manifest.json"})
                        self.assertEqual((out / "pdf-LICENSE.txt").read_bytes(), b"fixture license")
                        self.assertEqual((out / "xlsx-NOTICES.txt").read_bytes(), b"fixture notices")
                        self.assertEqual(json.loads((out / "manifest.json").read_bytes())["pdf"]["sha256"],
                                         specs["pdf"].wasm_sha256)
