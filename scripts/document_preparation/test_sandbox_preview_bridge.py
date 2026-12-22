"""Opt-in Windows desktop acceptance for the network-off fixture bridge."""
from importlib.util import find_spec
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from codec_protocol import ProbeProtocolError, digest, encode_response
from jarvis.__main__ import main
from jarvis.desktop_session import DesktopSession
from jarvis.file_documents import FileObservationError
from jarvis.paths import ProfilePaths
from sandbox_fixture_lifecycle import _listing, lazy_sandbox_fixture_preview
from sandbox_preview_bridge import PROOF, parse_receipt, parse_search_receipt, sandbox_fixture_preview, tk_fixture_target


class SandboxTargetTests(unittest.TestCase):
    def test_requested_pdf_page_and_excel_cell_are_exact(self):
        from sandbox_preview_bridge import request_target

        self.assertEqual(request_target(".pdf", 7)[1], "page:7")
        self.assertEqual(request_target(".xlsx", "Sales 2!AB9")[1], "Sales 2!AB9")
        self.assertEqual(request_target(".docx", None)[0], {})

    def test_missing_and_out_of_bounds_targets_do_not_fall_back(self):
        from sandbox_preview_bridge import request_target

        for suffix, target in ((".pdf", None), (".pdf", True), (".pdf", 101),
                               (".xlsx", None), (".xlsx", "Energy!XFE1"),
                               (".xlsx", "Energy!D0"), (".xlsx", "Energy!D7:E8")):
            with self.subTest(suffix=suffix, target=target):
                with self.assertRaises(FileObservationError):
                    request_target(suffix, target)

    def test_bound_search_preview_reuses_one_page_transport_without_picker(self):
        from unittest.mock import Mock
        from jarvis.file_documents import SourceValue
        from sandbox_preview_bridge import INPUT_LIMIT, fixture_preview

        pick = Mock(side_effect=AssertionError("search result already selected the page"))
        decode = Mock(return_value=(SourceValue("page:17", "Original paragraph."),))
        reader = fixture_preview(pick, decode)
        self.assertEqual(reader.pdf_page_read(b"fixture", 17), "Original paragraph.")
        decode.assert_called_once_with(".pdf", b"fixture", {"page": 17}, "page:17")
        self.assertIsNone(reader.pdf_page_read(b"fixture", 101))
        self.assertIsNone(reader.pdf_page_read(b"x" * (INPUT_LIMIT + 1), 17))
        self.assertEqual(decode.call_count, 1)
        pick.assert_not_called()
        decode.return_value = (SourceValue("page:16", "Not the selected page."),)
        with self.assertRaisesRegex(FileObservationError, "sandbox_result_wrong_location"):
            reader.pdf_page_read(b"fixture", 17)

    def test_guest_reads_exact_pdf_page_with_the_pinned_offline_reader(self):
        from json import dumps
        from sandbox_preview_bridge import guest, parse_receipt
        from jarvis.file_documents import SourceValue

        nonce, source, node = "a" * 32, b"synthetic PDF fixture", b"test Node identity"
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent)
            inbox, outbox, lab = (root / x for x in ("in", "out", "lab"))
            for path in (inbox, outbox, lab / "bin", lab / "scripts/document_preparation/docling_site"):
                path.mkdir(parents=True)
            (inbox / (nonce + ".json")).write_text(
                dumps({"suffix": ".pdf", "page": 2, "sha256": digest(source)}), encoding="utf-8")
            (inbox / (nonce + ".bin")).write_bytes(source)
            (lab / "bin/node.exe").write_bytes(node)
            open_file = Path.open
            def readonly(path, mode="r", *args, **kwargs):
                if path.parent == inbox and mode == "xb":
                    raise PermissionError
                return open_file(path, mode, *args, **kwargs)
            value = SourceValue("page:2", "Only the requested page", "text")
            with (patch.object(Path, "open", readonly), patch("sandbox_preview_bridge.INPUT", str(inbox)),
                  patch("sandbox_preview_bridge.RECEIPT", str(outbox)),
                  patch("sandbox_preview_bridge.LAB", str(lab)),
                  patch("sandbox_preview_bridge.NODE_SHA", digest(node)),
                  patch("docling_word_fixture.read_pdf_page", side_effect=AssertionError("native reader used")),
                  patch("wasm_preview_session.synthetic_preview") as reader):
                reader.return_value.decode.return_value = (value,)
                guest(nonce)
            self.assertEqual(reader.call_args.kwargs["pdf_page"], 2)
            self.assertEqual(reader.call_args.kwargs["appcontainer_profile"], "Jarvis.Readers.Fixture")
            reader.return_value.decode.assert_called_once_with(".pdf", source)
            raw = (outbox / (nonce + ".json")).read_bytes()
            self.assertEqual(parse_receipt(raw, source, nonce, location="page:2"), (value,))


@unittest.skipUnless(find_spec("pypdfium2") and find_spec("pypdf"), "explicit PDF codecs required")
class ReadyPdfPageTests(unittest.TestCase):
    def test_exact_physical_page_and_missing_or_textless_page(self):
        from docling_word_fixture import _read_pdf_page
        from test_pdf_search import make_pdf

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "spec.pdf"
            make_pdf(path, ["Page one decoy", "7.3 Membrane 15 cm", None], padding=1)
            raw = path.read_bytes()
            self.assertEqual(_read_pdf_page(raw, 2), "7.3 Membrane 15 cm")
            for page in (3, 4, 0, True):
                with self.subTest(page=page), self.assertRaises(FileObservationError):
                    _read_pdf_page(raw, page)


class SandboxReceiptTests(unittest.TestCase):
    def test_source_and_random_request_are_required(self):
        values = [{"location": "page:2", "text": "15 cm", "kind": "text"}]
        raw = encode_response(digest(b"source"), values, [PROOF, "one"], output_budget=1024)
        self.assertEqual(parse_receipt(raw, b"source", "one")[0].text, "15 cm")
        with self.assertRaises(ProbeProtocolError):
            parse_receipt(raw, b"changed", "one")
        with self.assertRaises(FileObservationError):
            parse_receipt(raw, b"source", "other")
        with self.assertRaisesRegex(FileObservationError, "wrong_location"):
            parse_receipt(raw, b"source", "one", location="page:3")

    def test_search_receipt_binds_query_and_preserves_partial_empty_coverage(self):
        source, query = b"pdf", "15 cm"
        query_flag = f"query:{digest(query.encode())}"
        row = {"location":"page:2", "text":"7.3: 15 cm", "kind":"text"}
        flags = [PROOF, "one", query_flag, "pages:3", "unsearched:1"]
        correct = encode_response(digest(source), [row], flags, output_budget=1024)
        found = parse_search_receipt(correct, source, "one", query)
        self.assertEqual((found.matches[0].location, found.unsearched_pages), ("page:2", 1))
        empty = encode_response(digest(source), [], flags, output_budget=1024)
        self.assertEqual(parse_search_receipt(empty, source, "one", query).matches, ())
        with self.assertRaises(FileObservationError):
            parse_search_receipt(correct, source, "one", "5 cm")
        with self.assertRaises(FileObservationError):
            parse_search_receipt(correct, source, "stale", query)


class SandboxWorkbookCellsTests(unittest.TestCase):
    def test_only_explicit_workbook_reads_use_the_same_fixture_transport(self):
        from sandbox_preview_bridge import fixture_input_budget, fixture_preview
        calls = []
        def transport(*args):
            calls.append(args)
            return ("receipt",)
        reader = fixture_preview(lambda _: self.fail("unexpected coordinate chooser"), transport)
        self.assertEqual(reader.workbook_cells(b"test"), ("receipt",))
        self.assertEqual(calls, [(".xlsx", b"test", {"workbook_cells": True}, None)])
        for fmt, coordinates in ((".pdf", {"workbook_cells": True}),
                                 (".xlsx", {"workbook_cells": 1}),
                                 (".xlsx", {"workbook_cells": True, "query": "x"})):
            with self.subTest(coordinates=coordinates), self.assertRaises(FileObservationError):
                fixture_input_budget(fmt, coordinates)

    def test_ready_workbook_result_preserves_exact_sheet_cell_and_text(self):
        from sandbox_preview_bridge import _selected_workbook_cell

        selector = {"sheet": "Energy", "range": (7, 4, 7, 4)}
        rows = [
            {"location": "sheet:1:Archive:D7", "text": "99", "kind": "number"},
            {"location": "sheet:2:Energy:D6", "text": "decoy", "kind": "text"},
            {"location": "sheet:2:Energy:D7", "text": "0012", "kind": "text"},
        ]
        self.assertEqual(_selected_workbook_cell(rows, selector),
                         [{"location": "Energy!D7", "text": "0012", "kind": "text"}])
        with self.assertRaisesRegex(FileObservationError, "workbook_cell_unavailable"):
            _selected_workbook_cell(rows[:-1], selector)
        with self.assertRaisesRegex(FileObservationError, "workbook_cell_unavailable"):
            _selected_workbook_cell([*rows, rows[-1]], selector)

    def test_ready_workbook_result_does_not_present_a_formula_as_its_value(self):
        from sandbox_preview_bridge import _selected_workbook_cell

        rows = [{"location": "sheet:1:Energy:D7:formula", "text": "=1+2", "kind": "formula"}]
        cell, = _selected_workbook_cell(rows, {"sheet": "Energy", "range": [7, 4, 7, 4]})
        self.assertEqual(cell["location"], "Energy!D7")
        self.assertEqual(cell["kind"], "formula")
        self.assertIn("=1+2", cell["text"])

    def test_workbook_receipt_cannot_be_used_for_cell_preview(self):
        from sandbox_preview_bridge import parse_workbook_receipt
        src = b"source"
        values = [{"location": "sheet:1:Energy:A1", "text": "0012", "kind": "text"}]
        raw = encode_response(digest(src), values, [PROOF, "one", "workbook_cells"], output_budget=1024)
        self.assertEqual(parse_workbook_receipt(raw, src, "one")[0].text, "0012")
        with self.assertRaises(FileObservationError):
            parse_workbook_receipt(raw, src, "two")
        with self.assertRaises(FileObservationError):
            parse_receipt(raw, src, "one")


_KEYS = ("BRIDGE_WSB", "BRIDGE_ID", "BRIDGE_IN", "BRIDGE_OUT", "BRIDGE_FIXTURES")


class SandboxDesktopScenario:
    def exercise_jarvis_screen(self, fixture_dir, *, search_first=False, ready_tools=False, desktop_runner=None):
        import tkinter as tk
        from tkinter import filedialog, messagebox, simpledialog

        sources = [fixture_dir / ("test." + ext) for ext in ("pdf", "docx", "xlsx")]
        word_label = "body:block:1:text:" if ready_tools else "body:block:1:paragraph:"
        expectations = ("page:1:", "page:2:", word_label, "Energy!D7: 137", "Energy!D8: 246")
        reads = len(expectations)
        originals = [digest(path.read_bytes()) for path in sources]
        with tempfile.TemporaryDirectory(prefix="Jarvis15-SandboxUI-") as tmp:
            parent = Path(tmp).resolve()
            output = parent / "local-output.txt"
            workbook = parent / "two-cells.xlsx"
            with ZipFile(sources[2]) as source, ZipFile(workbook, "x") as target:
                for name in source.namelist():
                    data = source.read(name)
                    if name == "xl/worksheets/sheet1.xml":
                        self.assertIn(b'<dimension ref="D7:D7"/>', data)
                        data = data.replace(b'<dimension ref="D7:D7"/>', b'<dimension ref="D7:D8"/>')
                        data = data.replace(b'</sheetData>', b'<row r="8"><c r="D8" t="n"><v>246</v></c></row></sheetData>')
                    target.writestr(name, data)
            initial_workbook = digest(workbook.read_bytes())
            paths = (sources[0], sources[0], sources[1], workbook, workbook, sources[0])
            if search_first:
                paths = (sources[0], *paths)
            search_started = search_finished = False
            profile = ProfilePaths(parent / "profile")
            root = tk.Tk()
            root.withdraw()
            session = None
            state, errors = 0, []
            reader = (self.preview_reader(lambda path: tk_fixture_target(root, path))
                      if desktop_runner is None else None)
            deadline = perf_counter() + (75 if ready_tools else 50)

            def poll():
                nonlocal state, search_started, search_finished
                try:
                    self.assertLess(perf_counter(), deadline, f"UI stalled at {state}")
                    view = session.view
                    if view is not None:
                        body = view.history.get("1.0", "end")
                        if search_first and not search_finished:
                            self.assertIsNotNone(view.pdf_search)
                            if not search_started and not view.pdf_search.instate(["disabled"]):
                                search_started = True
                                view.pdf_search.invoke()
                            elif search_started and any(line.startswith("page:2:") and "15 cm" in line
                                                        for line in body.splitlines()):
                                self.assertIn("test.pdf", body)
                                self.assertNotIn(str(sources[0].parent), body)
                                page.assert_not_called()
                                search_finished = True
                            root.after(25, poll)
                            return
                        if state < reads and not view.selected_file.instate(["disabled"]) and (
                                state == 0 or expectations[state - 1] in body):
                            state += 1
                            view.selected_file.invoke()
                        elif state == reads and expectations[-1] in body and not view.document_export.instate(["disabled"]):
                            state = reads + 1
                            view.document_export.invoke()
                        elif state == reads + 1 and output.is_file() and not view.last_output.instate(["disabled"]):
                            state = reads + 2
                            self.assertIn("15 cm", output.read_text(encoding="utf-8"))
                            view.last_output.invoke()
                        elif state == reads + 2 and "Metin dosyas\u0131 yeniden okunarak do\u011fruland\u0131." in body:
                            state = reads + 3
                            session._detach()
                            return
                    root.after(25, poll)
                except Exception as exc:
                    errors.append(exc)
                    session._detach()

            def desktop_for_test(window, **options):
                nonlocal session
                self.assertIs(window, root)
                if desktop_runner is not None:
                    self.assertEqual(_listing(Path(os.environ["BRIDGE_WSB"])), set())
                else:
                    options = {"structured_preview": reader, "experimental_exports": True}
                session = DesktopSession(window, **options)
                root.after(25, poll)
                return session

            with (patch.object(tk, "Tk", return_value=root),
                  patch.object(sys, "argv", ["jarvis", "--desktop"] if ready_tools
                               else ["jarvis", "--desktop", "--local-only"]),
                  patch("jarvis.__main__.development_profile", return_value=profile),
                  patch("jarvis.desktop_session.DesktopSession", side_effect=desktop_for_test) as desktop,
                  patch.object(filedialog, "askopenfilename", side_effect=list(map(str, paths))),
                  patch.object(simpledialog, "askinteger", side_effect=[1, 2, 2]) as page,
                  patch.object(simpledialog, "askstring", side_effect=(["15 cm"] if search_first else []) + ["Energy!D7", "Energy!D8"]) as cell,
                  patch.object(filedialog, "asksaveasfilename", return_value=str(output)),
                  patch.object(messagebox, "askyesnocancel", return_value=False),
                  patch("jarvis.__main__.brain_decide") as brain):
                code = main(desktop_runner=desktop_runner)
            desktop.assert_called_once()
            self.assertIs(desktop.call_args.args[0], root)
            if errors:
                raise errors[0]
            self.assertEqual((code, state), (0, reads + 3))
            self.assertEqual((page.call_count, cell.call_count), (3, 3 if search_first else 2))
            self.assertEqual(digest(workbook.read_bytes()), initial_workbook)
            brain.assert_not_called()
            self.assertEqual([digest(path.read_bytes()) for path in sources], originals)


@unittest.skipUnless(os.name == "nt" and all(os.environ.get(k) for k in _KEYS),
                     "explicit offline fixture sandbox required")
class SandboxDesktopTests(SandboxDesktopScenario, unittest.TestCase):
    def preview_reader(self, choose_target):
        return sandbox_fixture_preview(*(os.environ[k] for k in _KEYS[:4]), choose_target=choose_target)

    def test_jarvis_reads_three_formats_and_reopens_verified_pdf_export(self):
        self.exercise_jarvis_screen(Path(os.environ["BRIDGE_FIXTURES"]))
        self.assertFalse(tuple(Path(os.environ["BRIDGE_IN"]).glob("*.bin")))

    def test_unowned_session_is_refused_without_fallback_or_input_copy(self):
        reader = sandbox_fixture_preview(os.environ["BRIDGE_WSB"], "00000000-0000-0000-0000-000000000000",
                                         os.environ["BRIDGE_IN"], os.environ["BRIDGE_OUT"], choose_target=lambda _: 2)
        with self.assertRaisesRegex(FileObservationError, "not_current"):
            reader.select(Path(os.environ["BRIDGE_FIXTURES"]) / "test.pdf").observe()
        self.assertFalse(tuple(Path(os.environ["BRIDGE_IN"]).glob("*.bin")))


_MANAGED_KEYS = ("BRIDGE_WSB", "BRIDGE_FIXTURES", "OWNED_PACKAGE", "OWNED_PACKAGE_SHA256")


@unittest.skipUnless(os.name == "nt" and all(os.environ.get(k) for k in _MANAGED_KEYS),
                     "explicit fixtures and offline Sandbox package required")
class OwnedSandboxDesktopTests(SandboxDesktopScenario, unittest.TestCase):
    def test_one_automatically_opened_guest_serves_desktop_then_closes(self):
        cli = Path(os.environ["BRIDGE_WSB"])
        started = perf_counter()
        if os.environ.get("OWNED_READY_TOOLS") == "1":
            from run_document_desktop import document_desktop

            runner = document_desktop(cli, os.environ["OWNED_PACKAGE"],
                                      expected_digest=os.environ["OWNED_PACKAGE_SHA256"])
            self.exercise_jarvis_screen(Path(os.environ["BRIDGE_FIXTURES"]), search_first=True,
                                        ready_tools=True, desktop_runner=runner)
            self.assertEqual(_listing(cli), set())
            print(f"Explicit document desktop scenario: {perf_counter()-started:.2f}s through close", flush=True)
            return
        choose_target = None

        def relay(path):
            return choose_target(path)

        with lazy_sandbox_fixture_preview(
            cli, os.environ["OWNED_PACKAGE"], expected_digest=os.environ["OWNED_PACKAGE_SHA256"],
            choose_target=relay,
        ) as reader:
            def preview_reader(choose):
                nonlocal choose_target
                self.assertEqual(_listing(cli), set())
                choose_target = choose
                return reader

            self.preview_reader = preview_reader
            self.exercise_jarvis_screen(Path(os.environ["BRIDGE_FIXTURES"]), search_first=True)
            self.assertEqual(len(_listing(cli)), 1)
        self.assertEqual(_listing(cli), set())
        print(f"On-demand Sandbox desktop scenario: {perf_counter()-started:.2f}s through close", flush=True)
