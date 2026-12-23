"""Bind a verified document package to the existing desktop session."""
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from pathlib import Path
import re

from jarvis.document_runtime.office_pdf_component import FILTERS, render_wasm_office
from jarvis.document_runtime.sandbox_preview_bridge import (fixture_preview, isolated_pdf_table, isolated_selected_reader, isolated_workbook_cells,
                                    selected_image_pdf,
                                    selected_pdf_raster, tk_fixture_target)


def document_desktop(package, *, expected_digest, selected_xlsx, editable_pdf=False, office_wasm_assets=None):
    package, selected_xlsx = Path(package), Path(selected_xlsx)
    if (not package.is_absolute() or not selected_xlsx.is_absolute()
            or not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest)):
        raise ValueError("explicit_verified_document_package_required")

    if office_wasm_assets is not None:
        office_wasm_assets = Path(office_wasm_assets)
        if not office_wasm_assets.is_absolute():
            raise ValueError("explicit_office_wasm_assets_required")

    def run(root, session):
        from jarvis.desktop_session import DesktopSession

        def choose(path):
            return tk_fixture_target(root, path)

        with ExitStack() as stack:
            decoder = None

            def select_decode(*args):
                nonlocal decoder
                if decoder is None:
                    decoder = stack.enter_context(isolated_selected_reader(package, xlsx_module=selected_xlsx))
                return decoder(*args)

            from jarvis.document_runtime.pdf_fixture_search_ocr import lightweight_pdf_search

            def fast(selection, query):
                return lightweight_pdf_search(package, selected_xlsx, selection, query)

            def full(selection, query, cancelled, progress):
                return lightweight_pdf_search(package, selected_xlsx, selection, query,
                                              full=True, cancelled=cancelled, progress=progress)

            def folder_search(data, query):
                return select_decode(".pdf", data, {"query": query, "native_only": True}, None)

            def folder_lines(data):
                return select_decode(".pdf", data, {"pdf_index": True}, None)

            def page_range(data, first, last):
                return select_decode(".pdf", data, {"text_range": (first, last)}, None)

            def page_read(data, page):
                return page_range(data, page, page)[0]

            reader = replace(fixture_preview(choose, select_decode),
                             pdf_search=fast, pdf_full_search=full,
                             pdf_folder_search=folder_search, pdf_folder_index=folder_lines,
                             pdf_range_read=page_range, pdf_page_read=page_read,
                             pdf_raster=partial(selected_pdf_raster, select_decode),
                             image_pdf=partial(selected_image_pdf, select_decode))

            def word(data):
                return select_decode(".pdf", data, {"pdf_docx": True}, None)

            office = ({suffix: partial(render_wasm_office, package, selected_xlsx,
                                        office_wasm_assets, suffix) for suffix in FILTERS}
                      if office_wasm_assets is not None else None)
            return DesktopSession(root, structured_preview=reader, experimental_exports=True,
                                  **({"office_pdf_converters": office} if office is not None else {}),
                                  experimental_pdf_png=True, experimental_image_pdf=True,
                                  workbook_report_decoder=partial(isolated_workbook_cells, package, expected_digest),
                                  **({"pdf_docx_converter": word,
                                      "pdf_table_converter": partial(isolated_pdf_table, package, expected_digest,
                                                                     selected_xlsx)}
                                     if editable_pdf is True else {})).run(session)

    return run
