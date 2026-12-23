from contextlib import contextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from run_document_desktop import document_desktop


class DocumentDesktopEntryTests(TestCase):
    def test_no_sandbox_ranges_do_not_enable_whole_document_tools(self):
        source = b"PDF fixture"
        calls = []
        @contextmanager
        def reader(*_, **__):
            def decode(*args):
                calls.append(args)
                return ("Late page", None)
            yield decode
        desktop = Mock()
        with (patch("run_document_desktop.isolated_selected_reader", side_effect=reader),
              patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
              patch("jarvis.desktop_session.DesktopSession", return_value=desktop) as create):
            def run(_):
                preview = create.call_args.kwargs["structured_preview"]
                self.assertIsNone(preview.pdf_folder_index)
                self.assertIsNone(preview.pdf_folder_search)
                self.assertFalse(preview.ocr_index_available)
                self.assertEqual(create.call_args.kwargs["folder_pdf_search"](source, "late page"),
                                 ("Late page", None))
                self.assertEqual(create.call_args.kwargs["folder_pdf_lines"](source), ("Late page", None))
                return preview.pdf_range_read(source, 199, 200)
            desktop.run.side_effect = run
            result = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                      selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            sandbox.assert_not_called()
        self.assertEqual(result, ("Late page", None))
        self.assertEqual(calls, [
            (".pdf", source, {"query": "late page", "native_only": True}, None),
            (".pdf", source, {"pdf_index": True}, None),
            (".pdf", source, {"text_range": (199, 200)}, None),
        ])

    def test_explicit_runner_owns_the_reader_until_desktop_closes(self):
        events, root, reader = [], Mock(), Mock()
        cli = Path("C:/Windows/System32/wsb.exe")
        package = Path("C:/fixture/package")
        fingerprint = "a" * 64
        reader.workbook_cells = Mock()

        @contextmanager
        def lazy(actual_cli, actual_package, *, expected_digest, choose_target, selected_decode):
            self.assertEqual((actual_cli, actual_package, expected_digest), (cli, package, fingerprint))
            self.assertTrue(callable(choose_target))
            self.assertIsNone(selected_decode)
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

    def test_no_sandbox_can_export_a_selected_pdf_page_without_enabling_office_conversion(self):
        from tempfile import TemporaryDirectory
        from jarvis.windows_file_effects import observe_read_candidate

        source = b"%PDF-1.4"
        png = b"synthetic worker output"
        with TemporaryDirectory() as scratch:
            path = Path(scratch).resolve() / "selected.pdf"
            path.write_bytes(source)
            with (patch("wasm_preview_session._preview_rows", return_value=(2, 3, png)) as render,
                  patch("run_document_desktop.isolated_selected_reader") as context,
                  patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
                  patch("jarvis.desktop_session.DesktopSession") as desktop):
                from sandbox_preview_bridge import protected_selected_decode

                profile = "Jarvis.Test"
                context.return_value.__enter__.return_value = protected_selected_decode(
                    "node.exe", scratch, profile=profile, staging=scratch,
                )
                def run(_session):
                    options = desktop.call_args.kwargs
                    self.assertTrue(options.get("experimental_pdf_png"))
                    self.assertIsNone(options.get("office_pdf_converters"))
                    return options["structured_preview"].pdf_raster(observe_read_candidate(path), 2)

                desktop.return_value.run.side_effect = run
                raster = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                          selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
                self.assertEqual((raster.page, raster.width, raster.height, raster.png), (2, 2, 3, png))
                self.assertEqual(path.read_bytes(), source)
                render.assert_called_once_with("node.exe", scratch, "pdf", source, ("2", "page"),
                                               raster=True, appcontainer_profile=profile, approved_root=scratch)
                sandbox.assert_not_called()

    def test_no_sandbox_exports_only_selected_image_through_protected_decoder(self):
        from tempfile import TemporaryDirectory
        from jarvis.windows_file_effects import observe_read_candidate

        source = b"selected image"
        artifact = object()
        with TemporaryDirectory() as scratch:
            path = Path(scratch).resolve() / "selected.jpg"
            path.write_bytes(source)
            transport = Mock(return_value=artifact)
            with (patch("run_document_desktop.isolated_selected_reader") as reader,
                  patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
                  patch("jarvis.desktop_session.DesktopSession") as desktop):
                reader.return_value.__enter__.return_value = transport

                def run(_session):
                    options = desktop.call_args.kwargs
                    self.assertTrue(options.get("experimental_image_pdf"))
                    return options["structured_preview"].image_pdf(observe_read_candidate(path))

                desktop.return_value.run.side_effect = run
                result = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                          selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
                self.assertIs(result.artifact, artifact)
                self.assertEqual(path.read_bytes(), source)
                transport.assert_called_once_with(".jpg", source, {"image_pdf": True}, None)
                sandbox.assert_not_called()

    def test_no_sandbox_routes_pdf_word_to_the_protected_converter_when_enabled(self):
        source = b"%PDF-1.4"
        transport = Mock()
        with (patch("run_document_desktop.isolated_selected_reader") as reader,
              patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            reader.return_value.__enter__.return_value = transport

            def run(_session):
                return desktop.call_args.kwargs["pdf_docx_converter"](source)

            desktop.return_value.run.side_effect = run
            result = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                      editable_pdf=True, selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, transport.return_value)
            transport.assert_called_once_with(".pdf", source, {"pdf_docx": True}, None)
            sandbox.assert_not_called()

    def test_no_sandbox_routes_selected_pdf_table_to_the_protected_converter(self):
        source = b"%PDF-1.4"
        with (patch("run_document_desktop.isolated_pdf_table") as convert,
              patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            def run(_session):
                return desktop.call_args.kwargs["pdf_table_converter"](source, 7, 2)

            desktop.return_value.run.side_effect = run
            result = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                      editable_pdf=True, selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, convert.return_value)
            convert.assert_called_once_with(Path("C:/package"), "a" * 64, "C:/package/xlsx.wasm", source, 7, 2)
            sandbox.assert_not_called()

    def test_no_sandbox_routes_excel_sheet_csv_to_protected_workbook_decoder(self):
        source = b"synthetic workbook"
        with (patch("run_document_desktop.isolated_workbook_cells") as cells,
              patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            desktop.return_value.run.side_effect = lambda _: desktop.call_args.kwargs["workbook_report_decoder"](source)
            result = document_desktop(None, "C:/package", expected_digest="a" * 64,
                                      selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, cells.return_value)
            cells.assert_called_once_with(Path("C:/package"), "a" * 64, source)
            sandbox.assert_not_called()

    def test_verified_wasm_converter_uses_normal_office_menu_on_windows_10(self):
        sentinel = b"%PDF-1.7, checked"
        with (patch("run_document_desktop.render_wasm_office", create=True, return_value=sentinel) as render,
              patch("run_document_desktop.lazy_sandbox_fixture_preview") as sandbox,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            document_desktop(None, "C:/package", expected_digest="a" * 64,
                             selected_xlsx="C:/package/xlsx.wasm",
                             office_wasm_assets="C:/tested/office-wasm")(Mock(), Mock())
            converters = desktop.call_args.kwargs["office_pdf_converters"]
            self.assertEqual(set(converters), {".docx", ".xlsx"})
            for suffix, convert in converters.items():
                self.assertEqual(convert(b"source"), sentinel)
                self.assertEqual(render.call_args.args[-2:], (suffix, b"source"))
            sandbox.assert_not_called()
