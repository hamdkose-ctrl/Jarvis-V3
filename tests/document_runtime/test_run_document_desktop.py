from contextlib import contextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.document_runtime.run_document_desktop import document_desktop


class DocumentDesktopEntryTests(TestCase):
    def test_protected_reader_owns_ranges_search_and_whole_pdf(self):
        source = b"PDF fixture"
        calls = []
        @contextmanager
        def reader(*_, **__):
            def decode(*args):
                calls.append(args)
                return ("Late page", None)
            yield decode
        desktop = Mock()
        with (patch("jarvis.document_runtime.run_document_desktop.isolated_selected_reader", side_effect=reader),
              patch("jarvis.desktop_session.DesktopSession", return_value=desktop) as create):
            def run(_):
                preview = create.call_args.kwargs["structured_preview"]
                self.assertEqual(create.call_args.kwargs["structured_preview"].pdf_folder_search(source, "late page"),
                                 ("Late page", None))
                self.assertEqual(create.call_args.kwargs["structured_preview"].pdf_folder_index(source), ("Late page", None))
                return preview.pdf_range_read(source, 199, 200)
            desktop.run.side_effect = run
            result = document_desktop("C:/package", expected_digest="a" * 64,
                                      selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
        self.assertEqual(result, ("Late page", None))
        self.assertEqual(calls, [
            (".pdf", source, {"query": "late page", "native_only": True}, None),
            (".pdf", source, {"pdf_index": True}, None),
            (".pdf", source, {"text_range": (199, 200)}, None),
        ])

    def test_office_rejects_external_relationships_before_render(self):
        from io import BytesIO
        from zipfile import ZipFile
        from jarvis.file_documents import FileObservationError
        from jarvis.document_runtime.office_pdf_component import _preflight

        data = BytesIO()
        with ZipFile(data, "w") as package:
            package.writestr("word/document.xml", "<document/>")
            package.writestr("word/_rels/document.xml.rels",
                             '<Relationships><Relationship TargetMode="External"/></Relationships>')
        with self.assertRaisesRegex(FileObservationError, "office_pdf_external_relationship"):
            _preflight(data.getvalue(), ".docx")

    def test_unpinned_request_is_rejected_before_desktop(self):
        with self.assertRaises(ValueError):
            document_desktop(Path("C:/package"), expected_digest="", selected_xlsx="C:/package/xlsx.wasm")

    def test_no_sandbox_can_export_a_selected_pdf_page_without_enabling_office_conversion(self):
        from tempfile import TemporaryDirectory
        from jarvis.windows_file_effects import observe_read_candidate

        source = b"%PDF-1.4"
        png = b"synthetic worker output"
        with TemporaryDirectory() as scratch:
            path = Path(scratch).resolve() / "selected.pdf"
            path.write_bytes(source)
            with (patch("jarvis.document_runtime.wasm_preview_session._preview_rows", return_value=(2, 3, png)) as render,
                  patch("jarvis.document_runtime.run_document_desktop.isolated_selected_reader") as context,
                  patch("jarvis.desktop_session.DesktopSession") as desktop):
                from jarvis.document_runtime.protected_document_reader import protected_selected_decode

                profile = "Jarvis.Test"
                context.return_value.__enter__.return_value = protected_selected_decode(
                    "node.exe", scratch, profile=profile, staging=scratch,
                )
                def run(_session):
                    options = desktop.call_args.kwargs
                    self.assertTrue(callable(options["structured_preview"].pdf_raster))
                    self.assertIsNone(options.get("office_pdf_converters"))
                    return options["structured_preview"].pdf_raster(observe_read_candidate(path), 2)

                desktop.return_value.run.side_effect = run
                raster = document_desktop("C:/package", expected_digest="a" * 64,
                                          selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
                self.assertEqual((raster.page, raster.width, raster.height, raster.png), (2, 2, 3, png))
                self.assertEqual(path.read_bytes(), source)
                render.assert_called_once_with("node.exe", scratch, "pdf", source, ("2", "page"),
                                               raster=True, appcontainer_profile=profile, approved_root=scratch)

    def test_no_sandbox_exports_only_selected_image_through_protected_decoder(self):
        from tempfile import TemporaryDirectory
        from jarvis.windows_file_effects import observe_read_candidate

        source = b"selected image"
        artifact = object()
        with TemporaryDirectory() as scratch:
            path = Path(scratch).resolve() / "selected.jpg"
            path.write_bytes(source)
            transport = Mock(return_value=artifact)
            with (patch("jarvis.document_runtime.run_document_desktop.isolated_selected_reader") as reader,
                  patch("jarvis.desktop_session.DesktopSession") as desktop):
                reader.return_value.__enter__.return_value = transport

                def run(_session):
                    options = desktop.call_args.kwargs
                    self.assertTrue(callable(options["structured_preview"].image_pdf))
                    return options["structured_preview"].image_pdf(observe_read_candidate(path))

                desktop.return_value.run.side_effect = run
                result = document_desktop("C:/package", expected_digest="a" * 64,
                                          selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
                self.assertIs(result.artifact, artifact)
                self.assertEqual(path.read_bytes(), source)
                transport.assert_called_once_with(".jpg", source, {"image_pdf": True}, None)

    def test_no_sandbox_routes_pdf_word_to_the_protected_converter_when_enabled(self):
        source = b"%PDF-1.4"
        transport = Mock()
        with (patch("jarvis.document_runtime.run_document_desktop.isolated_selected_reader") as reader,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            reader.return_value.__enter__.return_value = transport

            def run(_session):
                return desktop.call_args.kwargs["pdf_docx_converter"](source)

            desktop.return_value.run.side_effect = run
            result = document_desktop("C:/package", expected_digest="a" * 64,
                                      editable_pdf=True, selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, transport.return_value)
            transport.assert_called_once_with(".pdf", source, {"pdf_docx": True}, None)

    def test_no_sandbox_routes_selected_pdf_table_to_the_protected_converter(self):
        source = b"%PDF-1.4"
        with (patch("jarvis.document_runtime.run_document_desktop.isolated_pdf_table") as convert,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            def run(_session):
                return desktop.call_args.kwargs["pdf_table_converter"](source, 7, 2)

            desktop.return_value.run.side_effect = run
            result = document_desktop("C:/package", expected_digest="a" * 64,
                                      editable_pdf=True, selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, convert.return_value)
            convert.assert_called_once_with(Path("C:/package"), "a" * 64, Path("C:/package/xlsx.wasm"), source, 7, 2)

    def test_no_sandbox_routes_excel_sheet_csv_to_protected_workbook_decoder(self):
        source = b"synthetic workbook"
        with (patch("jarvis.document_runtime.run_document_desktop.isolated_workbook_cells") as cells,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            desktop.return_value.run.side_effect = lambda _: desktop.call_args.kwargs["workbook_report_decoder"](source)
            result = document_desktop("C:/package", expected_digest="a" * 64,
                                      selected_xlsx="C:/package/xlsx.wasm")(Mock(), Mock())
            self.assertIs(result, cells.return_value)
            cells.assert_called_once_with(Path("C:/package"), "a" * 64, source)

    def test_verified_wasm_converter_uses_normal_office_menu_on_windows_10(self):
        sentinel = b"%PDF-1.7, checked"
        with (patch("jarvis.document_runtime.run_document_desktop.render_wasm_office", create=True, return_value=sentinel) as render,
              patch("jarvis.desktop_session.DesktopSession") as desktop):
            document_desktop("C:/package", expected_digest="a" * 64,
                             selected_xlsx="C:/package/xlsx.wasm",
                             office_wasm_assets="C:/tested/office-wasm")(Mock(), Mock())
            converters = desktop.call_args.kwargs["office_pdf_converters"]
            self.assertEqual(set(converters), {".docx", ".xlsx"})
            for suffix, convert in converters.items():
                self.assertEqual(convert(b"source"), sentinel)
                self.assertEqual(render.call_args.args[-2:], (suffix, b"source"))
