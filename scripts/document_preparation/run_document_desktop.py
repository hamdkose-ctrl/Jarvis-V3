"""Bind a verified document package to the existing desktop session."""
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from pathlib import Path
import re

from office_pdf_component import FILTERS, render_wasm_office
from sandbox_fixture_lifecycle import lazy_sandbox_fixture_preview
from sandbox_preview_bridge import (fixture_preview, isolated_pdf_table, isolated_selected_reader, isolated_workbook_cells,
                                    selected_image_pdf,
                                    selected_pdf_raster, tk_fixture_target)


def document_desktop(cli, package, *, expected_digest, editable_pdf=False, office_archive=None,
                     selected_xlsx=None, office_wasm_assets=None):
    cli = Path(cli) if cli is not None else None
    package = Path(package)
    if ((cli is not None and (not cli.is_absolute() or cli.name.casefold() != "wsb.exe"))
            or (cli is None and selected_xlsx is None) or not package.is_absolute()
            or not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest)):
        raise ValueError("explicit_verified_document_package_required")
    if office_archive is not None:
        office_archive = Path(office_archive)
        if not office_archive.is_absolute():
            raise ValueError("explicit_office_archive_required")
    if selected_xlsx is not None and not Path(selected_xlsx).is_absolute():
        raise ValueError("explicit_xlsx_preview_asset_required")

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

            if cli is None:
                from pdf_fixture_search_ocr import lightweight_pdf_search

                def fast(selection, query):
                    return lightweight_pdf_search(package, selected_xlsx, selection, query)

                def full(selection, query, cancelled, progress, **options):
                    return lightweight_pdf_search(package, selected_xlsx, selection, query,
                                                  full=True, cancelled=cancelled, progress=progress, **options)

                reader = replace(fixture_preview(choose, None, selected_decode=select_decode),
                                 pdf_search=fast, pdf_full_search=full, ocr_index_available=False,
                                 pdf_range_read=lambda data, first, last: select_decode(
                                     ".pdf", data, {"text_range": (first, last)}, None),
                                 pdf_raster=partial(selected_pdf_raster, select_decode),
                                 image_pdf=partial(selected_image_pdf, select_decode))

                def folder_search(data, query):
                    return select_decode(".pdf", data, {"query": query, "native_only": True}, None)

                def folder_lines(data):
                    return select_decode(".pdf", data, {"pdf_index": True}, None)

                def word(data):
                    return select_decode(".pdf", data, {"pdf_docx": True}, None)

                office = ({suffix: partial(render_wasm_office, package, selected_xlsx,
                                            office_wasm_assets, suffix) for suffix in FILTERS}
                          if office_wasm_assets is not None else None)
                return DesktopSession(root, structured_preview=reader, experimental_exports=True,
                                      folder_pdf_search=folder_search, folder_pdf_lines=folder_lines,
                                      **({"office_pdf_converters": office} if office is not None else {}),
                                      experimental_pdf_png=True, experimental_image_pdf=True,
                                      workbook_report_decoder=partial(isolated_workbook_cells, package, expected_digest),
                                      **({"pdf_docx_converter": word,
                                          "pdf_table_converter": partial(isolated_pdf_table, package, expected_digest,
                                                                         selected_xlsx)}
                                         if editable_pdf is True else {})).run(session)
            reader = stack.enter_context(lazy_sandbox_fixture_preview(
                cli, package, expected_digest=expected_digest, choose_target=choose,
                selected_decode=select_decode if selected_xlsx is not None else None,
                **({"office_archive": office_archive} if office_archive is not None else {}),
            ))
            return DesktopSession(
                root, structured_preview=reader, experimental_exports=True,
                workbook_report_decoder=reader.workbook_cells,
                experimental_pdf_png=True, experimental_image_pdf=True,
                **({"pdf_docx_converter": reader.pdf_docx, "pdf_table_converter": reader.pdf_table}
                   if editable_pdf is True else {}),
                **({"office_pdf_converters": reader.office_pdf} if office_archive is not None else {}),
            ).run(session)

    return run
