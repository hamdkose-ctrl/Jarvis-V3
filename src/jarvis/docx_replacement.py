"""15.2: constrained DOCX text replacement preserving package/style structure.

Only explicitly selected simple body text runs, in a newly created document.
Not a translation model, layout renderer, full-fidelity format converter,
or permission authority. Run the parser inside the future isolated worker.
"""
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from itertools import islice
from zipfile import ZipFile, BadZipFile

from .file_changes import prepare_create
from .file_documents import FileObservationError, SelectedFile, read_selected_bytes
from .structured_documents import StructuredLimits, _office_preflight

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_PART = "word/document.xml"


@dataclass(frozen=True, slots=True)
class RunReplacement:
    block: int  # same body:block coordinate as the reader (paragraph or table)
    run: int
    expected: str
    replacement: str


@dataclass(frozen=True, slots=True)
class PreservedDocument:
    data: bytes
    source_digest: str
    limitations: tuple[str, ...]


def _validate_edits(edits, limits):
    edits = tuple(islice(edits, limits.values + 1))
    if not edits or len(edits) > limits.values:
        raise FileObservationError("invalid_docx_edits")
    seen = set()
    total = 0
    for edit in edits:
        if (not isinstance(edit, RunReplacement)
                or type(edit.block) is not int or edit.block < 1
                or type(edit.run) is not int or edit.run < 1
                or not isinstance(edit.expected, str) or not isinstance(edit.replacement, str)
                or not edit.expected or not edit.replacement
                or edit.expected == edit.replacement
                or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF
                       or ord(c) in (0xFFFE, 0xFFFF) for c in edit.replacement)):
            raise FileObservationError("invalid_docx_edit")
        key = edit.block, edit.run
        if key in seen:
            raise FileObservationError("duplicate_docx_edit")
        seen.add(key)
        total += len(edit.expected) + len(edit.replacement)
        if total > limits.characters:
            raise FileObservationError("output_budget_exceeded")
    return edits


def _rewrite(raw, edits, limits, output_budget):
    _office_preflight(raw, limits)
    try:
        from lxml import etree
    except ImportError as exc:
        raise FileObservationError("candidate_engine_unavailable") from exc

    def parse(xml):
        parser = etree.XMLParser(resolve_entities=False, load_dtd=False,
                                 no_network=True, recover=False, huge_tree=False)
        root = etree.fromstring(xml, parser)
        if root.getroottree().docinfo.doctype:
            raise FileObservationError("unsafe_xml")
        return root

    def target(root, edit):
        if root.tag != _W + "document":
            raise FileObservationError("invalid_docx_document")
        body = root.find(_W + "body")
        blocks = [] if body is None else [child for child in body
                                           if child.tag in (_W + "p", _W + "tbl")]
        if edit.block > len(blocks) or blocks[edit.block - 1].tag != _W + "p":
            raise FileObservationError("docx_coordinate_missing")
        paragraph = blocks[edit.block - 1]
        runs = paragraph.findall(_W + "r")
        if edit.run > len(runs):
            raise FileObservationError("docx_coordinate_missing")
        run = runs[edit.run - 1]
        text = run.findall(_W + "t")
        if (len(text) != 1 or any(child.tag not in (_W + "rPr", _W + "t") for child in run)
                or len(text[0]) or any(child.tag not in (_W + "pPr", _W + "r")
                                       for child in paragraph)):
            raise FileObservationError("complex_docx_run_unsupported")
        # A cached field result can look like an ordinary text-only run.
        # Track complex field boundaries across paragraphs, not just this run.
        depth = 0
        for node in body.iter():
            if node is text[0]:
                if depth:
                    raise FileObservationError("complex_docx_run_unsupported")
                return node
            if node.tag == _W + "fldChar":
                kind = node.get(_W + "fldCharType")
                if kind == "begin":
                    depth += 1
                elif kind == "end" and depth:
                    depth -= 1
                elif kind != "separate" or not depth:
                    raise FileObservationError("complex_docx_run_unsupported")
        raise FileObservationError("docx_coordinate_missing")

    try:
        with ZipFile(BytesIO(raw)) as original:
            members = original.infolist()
            names = {member.filename.casefold() for member in members}
            if _PART not in names or "[content_types].xml" not in names:
                raise FileObservationError("invalid_docx_package")
            if any(name.startswith(("_xmlsignatures/", "word/activex/"))
                   or name.endswith("origin.sigs") for name in names):
                raise FileObservationError("signed_or_complex_docx_unsupported")
            xml = original.read(_PART)
            root = parse(xml)
            before = etree.tostring(root, method="c14n", with_comments=True)
            for edit in edits:
                node = target(root, edit)
                if node.text != edit.expected:
                    raise FileObservationError("docx_expected_text_mismatch")
                # Do not silently change the xml:space or run style contract.
                if (edit.replacement != edit.replacement.strip()
                        and node.get(_XML_SPACE) != "preserve"):
                    raise FileObservationError("docx_whitespace_style_mismatch")
                node.text = edit.replacement
            changed_xml = etree.tostring(root.getroottree(), encoding="UTF-8",
                                         xml_declaration=True)
            if sum(member.file_size for member in members) - len(xml) + len(changed_xml) > limits.expanded_bytes:
                raise FileObservationError("expanded_budget_exceeded")
            # Reparse serialized result, undo only the specified text changes
            # in memory and compare canonical XML with the original.
            verified = parse(changed_xml)
            for edit in edits:
                node = target(verified, edit)
                if node.text != edit.replacement:
                    raise FileObservationError("docx_reopen_mismatch")
                node.text = edit.expected
            if etree.tostring(verified, method="c14n", with_comments=True) != before:
                raise FileObservationError("docx_structure_changed")
            result = BytesIO()
            with ZipFile(result, "w") as output:
                output.comment = original.comment
                for member in members:
                    output.writestr(copy(member), changed_xml if member.filename == _PART
                                    else original.read(member))
            data = result.getvalue()
            if len(data) > output_budget:
                raise FileObservationError("budget_exceeded")
            _office_preflight(data, limits)
            with ZipFile(BytesIO(data)) as reopened:
                if reopened.namelist() != original.namelist():
                    raise FileObservationError("docx_package_changed")
                for member in members:
                    expected = changed_xml if member.filename == _PART else original.read(member)
                    if reopened.read(member.filename) != expected:
                        raise FileObservationError("docx_package_changed")
            return data
    except FileObservationError:
        raise
    except (BadZipFile, OSError, KeyError, ValueError, etree.LxmlError) as exc:
        raise FileObservationError("docx_edit_failed") from exc


def prepare_docx_replacement(selection, edits, folder, name, *, expected_digest,
                             byte_budget, output_budget, limits):
    if not isinstance(limits, StructuredLimits):
        raise FileObservationError("structured_limits_required")
    if (not isinstance(selection, SelectedFile) or selection.path.suffix.casefold() != ".docx"
            or not isinstance(name, str) or not name.casefold().endswith(".docx")):
        raise FileObservationError("docx_selection_and_destination_required")
    if type(output_budget) is not int or output_budget <= 0:
        raise FileObservationError("invalid_budget")
    edits = _validate_edits(edits, limits)
    raw = read_selected_bytes(selection, byte_budget=byte_budget)
    digest = sha256(raw).hexdigest()
    if digest != expected_digest:
        raise FileObservationError("docx_source_digest_changed")
    data = _rewrite(raw, edits, limits, output_budget)
    artifact = PreservedDocument(data, digest,
                                  ("only_selected_simple_body_runs_changed",
                                   "package_and_xml_structure_verified",
                                   "visual_layout_and_pagination_not_verified"))
    return prepare_create(folder, name, data, byte_budget=output_budget), artifact
