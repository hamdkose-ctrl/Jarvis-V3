"""Tests for offline developer document package assembly."""
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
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
