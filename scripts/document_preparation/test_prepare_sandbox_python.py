"""Developer fixture Python preparation only; never launches a guest."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import prepare_sandbox_python as prep


def fixture(root, extra=None):
    archive = root / "python.zip"
    files = dict.fromkeys(prep.REQUIRED_FILES, b"original")
    if extra:
        files.update(extra)
    with ZipFile(archive, "w") as out:
        for name, data in files.items():
            out.writestr(name, data)
    return archive, files


class PortablePythonPreparationTests(TestCase):
    def test_keeps_upstream_bytes_except_for_fixed_import_paths(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            archive, files = fixture(root)
            original = archive.read_bytes()
            target = root / "py"
            with patch.object(prep, "ARCHIVE_SHA256", sha256(original).hexdigest()):
                prep.prepare_python(archive, target)
            self.assertEqual(archive.read_bytes(), original)
            expected = dict(files, **{"python314._pth":
                b"python314.zip\n.\nC:\\JarvisLab\\src\nC:\\JarvisLab\\scripts\\document_preparation\n"})
            self.assertEqual({p.name:p.read_bytes() for p in target.iterdir()}, expected)

    def test_unpinned_bytes_leave_no_output(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            archive, _ = fixture(root)
            with self.assertRaisesRegex(ValueError, "archive_digest"):
                prep.prepare_python(archive, root / "py")
            self.assertFalse((root / "py").exists())

    def test_unsafe_archive_entries_leave_no_output_even_if_digest_matches(self):
        for entry in ("../escape.dll", "VCRUNTIME140.DLL", "NUL.dll"):
            with self.subTest(entry=entry), TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                archive, _ = fixture(root, {entry: b"unexpected"})
                with patch.object(prep, "ARCHIVE_SHA256", sha256(archive.read_bytes()).hexdigest()):
                    with self.assertRaisesRegex(ValueError, "archive_entry"):
                        prep.prepare_python(archive, root / "py")
                self.assertFalse((root / "py").exists())
                self.assertFalse((root / "escape.dll").exists())

    def test_refuses_to_replace_an_existing_directory(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            archive, _ = fixture(root)
            target = root / "py"
            target.mkdir()
            marker = target / "keep.txt"
            marker.write_bytes(b"keep")
            with patch.object(prep, "ARCHIVE_SHA256", sha256(archive.read_bytes()).hexdigest()):
                with self.assertRaises(FileExistsError):
                    prep.prepare_python(archive, target)
            self.assertEqual(list(target.iterdir()), [marker])
            self.assertEqual(marker.read_bytes(), b"keep")
