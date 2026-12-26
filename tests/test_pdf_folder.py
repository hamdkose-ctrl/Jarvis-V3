from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from jarvis.pdf_folder import search_pdf_folder
from jarvis.pdf_input import PdfInput
from jarvis.pdf_protocol import PdfCommand, PdfText
from jarvis.pdf_runtime import PdfBudget


class PdfFolderTests(unittest.TestCase):
    def test_only_selected_folder_and_explicit_incomplete_results(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "A.pdf").touch()
            (folder / "B.PDF").touch()
            (folder / "C.pdf").touch()
            (folder / "other.txt").touch()
            nested = folder / "nested.pdf"
            nested.mkdir()
            (nested / "hidden.pdf").touch()
            stop = Event()
            seen = []

            def read(bundle, path, command, *, expected, expected_identity, budget, stop, deadline):
                self.assertEqual(Path(path).parent, folder)
                self.assertIsNone(expected)
                self.assertTrue(expected_identity)
                seen.append(Path(path).name)
                if Path(path).name == "B.PDF":
                    raise ValueError("unsupported")
                source = PdfInput(Path(path), expected_identity, "digest")
                if Path(path).name == "C.pdf":
                    return source, PdfText(2, 1, no_text=(1,))
                return source, PdfText(3, 3, matches=((2, "test"),))

            with patch("jarvis.pdf_folder.WindowsDevice._pinned_folder", return_value=nullcontext(folder)), \
                 patch("jarvis.pdf_folder.run_pdf", side_effect=read):
                result = search_pdf_folder(None, str(folder), PdfCommand("find", phrase="test"),
                                           budget=PdfBudget(4096, 4096, 100, 20, 8192), stop=stop)
            self.assertEqual(set(seen), {"A.pdf", "B.PDF", "C.pdf"})
            self.assertEqual([(r.path.name, p) for r, p in result.matches], [("A.pdf", 2)])
            self.assertEqual(set(result.issues), {("B.PDF", "unread"), ("C.pdf", "partial")})
            self.assertEqual(result.scanned, 3)
            self.assertFalse(result.limited)

    def test_cancelled_scan_does_not_open_another_file_or_return_results(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "A.pdf").touch()
            (folder / "B.pdf").touch()
            stop = Event()

            def read(*args, **kwargs):
                stop.set()
                return None, PdfText(1, 1)

            with patch("jarvis.pdf_folder.WindowsDevice._pinned_folder", return_value=nullcontext(folder)), \
                 patch("jarvis.pdf_folder.run_pdf", side_effect=read) as run:
                with self.assertRaisesRegex(OSError, "cancelled"):
                    search_pdf_folder(None, str(folder), PdfCommand("find", phrase="test"),
                                      budget=PdfBudget(4096, 4096, 100, 20, 8192), stop=stop)
            self.assertEqual(run.call_count, 1)

    def test_timeout_keeps_verified_pages_but_isolation_failure_still_fails_closed(self):
        from jarvis.pdf_runtime import PdfRuntimeUnavailable
        from jarvis.pdf_sandbox import PdfJobTimeout

        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "A.pdf").touch()
            (folder / "B.pdf").touch()
            command = PdfCommand("find", phrase="test")
            budget = PdfBudget(4096, 4096, 100, 20, 8192)
            found = PdfText(2, 2, matches=((2, "test"),))
            with patch("jarvis.pdf_folder.WindowsDevice._pinned_folder", return_value=nullcontext(folder)):
                for failure in (PdfJobTimeout("time"), PdfRuntimeUnavailable("isolation")):
                    calls = []
                    def read(bundle, path, *_args, **_kwargs):
                        calls.append(Path(path))
                        if len(calls) > 1:
                            raise failure
                        return PdfInput(Path(path), "identity", "digest"), found
                    with patch("jarvis.pdf_folder.run_pdf", side_effect=read):
                        if isinstance(failure, PdfRuntimeUnavailable):
                            with self.assertRaises(PdfRuntimeUnavailable):
                                search_pdf_folder(None, str(folder), command, budget=budget, stop=Event())
                        else:
                            result = search_pdf_folder(None, str(folder), command, budget=budget, stop=Event())
                            self.assertTrue(result.limited)
                            self.assertEqual(result.scanned, 1)
                            self.assertEqual([(source.path, page) for source, page in result.matches], [(calls[0], 2)])
                            self.assertEqual(result.issues, ((calls[1].name, "partial"),))
