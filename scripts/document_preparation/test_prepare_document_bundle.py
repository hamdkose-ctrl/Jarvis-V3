"""Tests for offline developer document package assembly."""
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from prepare_document_bundle import _wheel_files, _write_source


def archive(*members):
    out = BytesIO()
    with ZipFile(out, "w") as package:
        for name, data in members:
            package.writestr(name, data)
    return out.getvalue()


class ReadyBundleTests(TestCase):
    def test_wheel_must_match_the_fixed_pin(self):
        raw = archive(("reader/__init__.py", b"# reader"))
        self.assertEqual(dict(_wheel_files(raw, sha256(raw).hexdigest())), {"reader/__init__.py": b"# reader"})
        with self.assertRaisesRegex(ValueError, "component_digest_mismatch"):
            _wheel_files(raw, "0" * 64)

    def test_archive_member_cannot_escape_or_conflict_by_case(self):
        for names in (("../outside",), ("pkg/A", "pkg/a"), ("pkg/COM1.txt",), ("pkg/../x",)):
            with self.subTest(names=names):
                raw = archive(*[(name, b"x") for name in names])
                with self.assertRaisesRegex(ValueError, "unsafe_bundle_entry"):
                    _wheel_files(raw, sha256(raw).hexdigest())

    def test_source_archive_bytes_are_deterministic(self):
        first, second = BytesIO(), BytesIO()
        _write_source(first, {"b": b"2", "a": b"1"})
        _write_source(second, {"a": b"1", "b": b"2"})
        self.assertEqual(first.getvalue(), second.getvalue())

    def test_guest_source_excludes_labs_and_requires_declared_runtime_files(self):
        from prepare_document_bundle import GUEST_SOURCE_FILES, _guest_source_archive_entries

        entries = {name: name.encode("ascii") for name in GUEST_SOURCE_FILES}
        prefix = "scripts/document_preparation/"
        for leaf in ("probe_appcontainer.py", "probe_wfp_evidence.py", "measure_ocr_fixtures.py",
                     "probe_ocr.py", "docling_word_fixture.py", "legacy_document_codecs.py"):
            entries[prefix + leaf] = b"not distributed"
        entries["src/jarvis/brain.py"] = b"host only"
        selected = _guest_source_archive_entries(entries)
        self.assertEqual(set(selected), set(GUEST_SOURCE_FILES))
        self.assertIn(prefix + "probe_codec.py", selected)
        self.assertIn(prefix + "sandbox_ocr_package.py", selected)
        self.assertIn("src/jarvis/structured_documents.py", selected)
        del entries[prefix + "wasm_preview_child.cjs"]
        with self.assertRaisesRegex(ValueError, "guest_runtime_source_missing"):
            _guest_source_archive_entries(entries)

    def test_host_bridge_contains_only_exact_runtime_files(self):
        from prepare_document_bundle import HOST_BRIDGE_FILES, _host_bridge_archive
        prefix = "scripts/document_preparation/"
        files = {prefix + leaf: leaf.encode("ascii") for leaf in HOST_BRIDGE_FILES}
        files[prefix + "test_sandbox_preview_bridge.py"] = b"not installed"
        files["src/jarvis/example.py"] = b"not in the document bridge"
        raw = _host_bridge_archive(files)
        self.assertEqual(raw, _host_bridge_archive(dict(reversed(list(files.items())))))
        with ZipFile(BytesIO(raw)) as saved:
            self.assertEqual(saved.namelist(), sorted(HOST_BRIDGE_FILES))
            for leaf in saved.namelist():
                self.assertEqual(saved.read(leaf), files[prefix + leaf])
        del files[prefix + "sandbox_fixture_boot.ps1"]
        with self.assertRaisesRegex(ValueError, "host_bridge_source_missing"):
            _host_bridge_archive(files)


    def test_installed_bundle_includes_only_the_explicit_verified_office_engine(self):
        from prepare_document_bundle import prepare_installed_bundle
        from office_pdf_component import FileObservationError

        raw = b"verified host bridge"
        payload = b"small deterministic engine fixture"
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            guest, engine = root / "guest", root / "office"
            guest.mkdir()
            engine.mkdir()
            (engine / "soffice.wasm").write_bytes(payload)
            (engine / "unlisted.js").write_bytes(b"not distributed")
            xlsx = root / "xlsx.zip"
            xlsx.write_bytes(b"fixture")

            def stage_guest(_source, target, _digest):
                target.mkdir(parents=True)

            build = partial(prepare_installed_bundle, guest, xlsx, root, "a" * 40)
            with (patch("jarvis.installed_documents.BRIDGE_SHA256", sha256(raw).hexdigest()),
                  patch("prepare_document_bundle._source_files"),
                  patch("prepare_document_bundle._host_bridge_archive", return_value=raw),
                  patch("prepare_document_bundle._stage_verified_package", side_effect=stage_guest),
                  patch("prepare_wasm_readers._verified_members", return_value=(b"xlsx", b"license", b"notice")),
                  patch("office_pdf_component.WASM_OFFICE_ASSETS",
                        {"soffice.wasm": (len(payload), sha256(payload).hexdigest())})):
                build(root / "without-office")
                self.assertFalse((root / "without-office" / "office-wasm").exists())
                build(root / "with-office", office_wasm=engine)
                staged = root / "with-office" / "office-wasm"
                self.assertEqual({f.name for f in staged.iterdir()}, {"soffice.wasm"})
                self.assertEqual((staged / "soffice.wasm").read_bytes(), payload)
                (engine / "soffice.wasm").write_bytes(b"?" * len(payload))
                rejected = root / "must-not-exist"
                with self.assertRaises(FileObservationError):
                    build(rejected, office_wasm=engine)
                self.assertFalse(rejected.exists())


    def test_source_archive_is_byte_identical_with_windows_autocrlf_enabled(self):
        from subprocess import check_output, run
        from prepare_document_bundle import _source_files

        with TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            run(["git", "init", "-q"], cwd=repo, check=True)
            run(["git", "config", "core.autocrlf", "true"], cwd=repo, check=True)
            name = "scripts/document_preparation/engine.py"
            (repo / name).parent.mkdir(parents=True)
            (repo / "src").mkdir()
            (repo / "src/placeholder.py").write_bytes(b"x = 1\n")
            (repo / name).write_bytes(b"line = 1\n")
            run(["git", "add", "--", "src", "scripts"], cwd=repo, check=True, capture_output=True)
            run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgSign=false", "commit", "-qm", "Test source"],
                cwd=repo, check=True, capture_output=True)
            rev = check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            blob = check_output(["git", "show", rev + ":" + name], cwd=repo)
            self.assertEqual(_source_files(repo, rev)[name], blob)
