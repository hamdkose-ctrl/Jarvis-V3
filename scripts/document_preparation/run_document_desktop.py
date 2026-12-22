"""Explicit developer bridge; normal desktop startup never imports it."""
from pathlib import Path
import re

from sandbox_fixture_lifecycle import lazy_sandbox_fixture_preview
from sandbox_preview_bridge import tk_fixture_target


def document_desktop(cli, package, *, expected_digest, editable_pdf=False, office_archive=None,
                     selected_decode=None):
    cli, package = Path(cli), Path(package)
    if (not cli.is_absolute() or cli.name.casefold() != "wsb.exe" or not package.is_absolute()
            or not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest)):
        raise ValueError("explicit_verified_document_package_required")

    if office_archive is not None:
        office_archive = Path(office_archive)
        if not office_archive.is_absolute():
            raise ValueError("explicit_office_archive_required")

    def run(root, session):
        from jarvis.desktop_session import DesktopSession

        with lazy_sandbox_fixture_preview(
            cli, package, expected_digest=expected_digest,
            choose_target=lambda path: tk_fixture_target(root, path),
            selected_decode=selected_decode,
            **({"office_archive": office_archive} if office_archive is not None else {}),
        ) as reader:
            return DesktopSession(
                root, structured_preview=reader, experimental_exports=True,
                workbook_report_decoder=reader.workbook_cells,
                experimental_pdf_png=True, experimental_image_pdf=True,
                **({"pdf_docx_converter": reader.pdf_docx, "pdf_table_converter": reader.pdf_table}
                   if editable_pdf is True else {}),
                **({"office_pdf_converters": reader.office_pdf} if office_archive is not None else {}),
            ).run(session)

    return run
