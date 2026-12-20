from contextlib import contextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from run_document_desktop import document_desktop


class DocumentDesktopEntryTests(TestCase):
    def test_explicit_runner_owns_the_reader_until_desktop_closes(self):
        events, root, reader = [], Mock(), Mock()
        cli = Path("C:/Windows/System32/wsb.exe")
        package = Path("C:/fixture/package")
        fingerprint = "a" * 64
        reader.workbook_cells = Mock()

        @contextmanager
        def lazy(actual_cli, actual_package, *, expected_digest, choose_target):
            self.assertEqual((actual_cli, actual_package, expected_digest), (cli, package, fingerprint))
            self.assertTrue(callable(choose_target))
            events.append("reader")
            try:
                yield reader
            finally:
                events.append("closed")

        def run(_session):
            events.append("desktop")
            return 17

        desktop = Mock()
        desktop.run.side_effect = run
        with (patch("run_document_desktop.lazy_sandbox_fixture_preview", side_effect=lazy),
              patch("jarvis.desktop_session.DesktopSession", return_value=desktop) as factory):
            runner = document_desktop(cli, package, expected_digest=fingerprint)
            self.assertEqual(events, [])
            self.assertEqual(runner(root, Mock()), 17)
        factory.assert_called_once_with(
            root, structured_preview=reader, experimental_exports=True, workbook_report_decoder=reader.workbook_cells,
            experimental_pdf_png=True, experimental_image_pdf=True,
        )
        self.assertEqual(events, ["reader", "desktop", "closed"])

    def test_unpinned_request_is_rejected_before_desktop(self):
        with self.assertRaises(ValueError):
            document_desktop(Path("C:/wsb.exe"), Path("C:/package"), expected_digest="")
