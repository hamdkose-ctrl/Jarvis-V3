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

    def test_word_export_uses_the_same_offline_reader_only_when_enabled(self):
        from sandbox_preview_bridge import fixture_preview

        seen = []
        request = b"%PDF-1.4"
        artifact = object()

        def transport(suffix, data, coordinates, location):
            seen.append((suffix, data, coordinates, location))
            return artifact

        reader = fixture_preview(lambda _: None, transport)

        @contextmanager
        def lazy(*_, **__):
            yield reader

        with (patch("run_document_desktop.lazy_sandbox_fixture_preview", side_effect=lazy),
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            document_desktop("C:/wsb.exe", "C:/package", expected_digest="a" * 64,
                             editable_pdf=True)(Mock(), Mock())
            convert = desktop.call_args.kwargs["pdf_docx_converter"]
            self.assertEqual(seen, [])
            self.assertIs(convert(request), artifact)
            self.assertEqual(seen, [(".pdf", request, {"pdf_docx": True}, None)])
            table = desktop.call_args.kwargs["pdf_table_converter"]
            self.assertIs(table(request, 1, 2), artifact)
            self.assertEqual(seen[-1], (".pdf", request, {"pdf_table": [1, 2]}, None))

    def test_office_pdf_is_explicit_and_routes_both_formats(self):
        from sandbox_preview_bridge import fixture_preview
        from xml.etree.ElementTree import fromstring
        from sandbox_fixture_lifecycle import configuration

        def decode(suffix, data, selector, location):
            return suffix, data, selector, location

        reader = fixture_preview(lambda _: None, decode)
        archive = Path("C:/tested/writer-engine.zip")

        @contextmanager
        def lazy(*_, **options):
            self.assertEqual(options["office_archive"], archive)
            yield reader

        with (patch("run_document_desktop.lazy_sandbox_fixture_preview", side_effect=lazy),
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            document_desktop("C:/wsb.exe", "C:/package", expected_digest="a" * 64,
                             office_archive=archive)(Mock(), Mock())
            converters = desktop.call_args.kwargs["office_pdf_converters"]
            self.assertEqual(set(converters), {".docx", ".xlsx"})
            for suffix, convert in converters.items():
                self.assertEqual(convert(b"source"), (suffix, b"source", {"office_pdf": True}, None))
        root = fromstring(configuration("C:/base", "C:/input", "C:/output", office="C:/staged"))
        [mapping] = [m for m in root.findall("MappedFolders/MappedFolder") if "JarvisOffice" in m.findtext("SandboxFolder")]
        self.assertEqual((mapping.findtext("HostFolder"), mapping.findtext("ReadOnly")), ("C:/staged", "true"))

    def test_office_rejects_external_relationships_before_render(self):
        from io import BytesIO
        from zipfile import ZipFile
        from jarvis.file_documents import FileObservationError
        from office_pdf_component import _preflight

        data = BytesIO()
        with ZipFile(data, "w") as package:
            package.writestr("word/document.xml", "<document/>")
            package.writestr("word/_rels/document.xml.rels",
                             '<Relationships><Relationship TargetMode="External"/></Relationships>')
        with self.assertRaisesRegex(FileObservationError, "office_pdf_external_relationship"):
            _preflight(data.getvalue(), ".docx")

    def test_office_with_wrong_archive_never_launches_the_guest(self):
        from tempfile import TemporaryDirectory
        from jarvis.file_documents import FileObservationError
        from sandbox_fixture_lifecycle import _owned_sandbox_transport

        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            archive = home / "wrong.zip"
            archive.write_bytes(b"not the pinned Office component")
            with (patch("sandbox_fixture_lifecycle._listing", return_value=set()),
                  patch("sandbox_fixture_lifecycle._stage_verified_package"),
                  patch("sandbox_fixture_lifecycle._launch_config") as launch):
                with self.assertRaisesRegex(FileObservationError, "office_component_invalid"):
                    with _owned_sandbox_transport(home / "wsb.exe", home,
                                                  expected_digest="a" * 64, office_archive=archive):
                        self.fail("unverified Office component reached the guest")
            launch.assert_not_called()

    def test_unpinned_request_is_rejected_before_desktop(self):
        with self.assertRaises(ValueError):
            document_desktop(Path("C:/wsb.exe"), Path("C:/package"), expected_digest="")
