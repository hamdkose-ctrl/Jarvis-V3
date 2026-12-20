"""Opt-in Windows desktop acceptance for the network-off fixture bridge."""
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch

from codec_protocol import ProbeProtocolError, digest, encode_response
from jarvis.__main__ import main
from jarvis.desktop_session import DesktopSession
from jarvis.file_documents import FileObservationError
from jarvis.paths import ProfilePaths
from sandbox_fixture_lifecycle import _listing, owned_sandbox_fixture_preview
from sandbox_preview_bridge import PROOF, parse_receipt, sandbox_fixture_preview


class SandboxReceiptTests(unittest.TestCase):
    def test_source_and_random_request_are_required(self):
        values = [{"location": "page:2", "text": "15 cm", "kind": "text"}]
        raw = encode_response(digest(b"source"), values, [PROOF, "one"], output_budget=1024)
        self.assertEqual(parse_receipt(raw, b"source", "one")[0].text, "15 cm")
        with self.assertRaises(ProbeProtocolError):
            parse_receipt(raw, b"changed", "one")
        with self.assertRaises(FileObservationError):
            parse_receipt(raw, b"source", "other")


_KEYS = ("BRIDGE_WSB", "BRIDGE_ID", "BRIDGE_IN", "BRIDGE_OUT", "BRIDGE_FIXTURES")


class SandboxDesktopScenario:
    def exercise_jarvis_screen(self, reader, fixture_dir):
        import tkinter as tk
        from tkinter import filedialog

        sources = [fixture_dir / ("test." + ext) for ext in ("pdf", "docx", "xlsx")]
        expectations = ("page:2:", "body:block:1:paragraph:", "Energy!D7: 137")
        originals = [digest(path.read_bytes()) for path in sources]
        with tempfile.TemporaryDirectory(prefix="Jarvis15-SandboxUI-") as tmp:
            parent = Path(tmp).resolve()
            output = parent / "local-output.txt"
            profile = ProfilePaths(parent / "profile")
            root = tk.Tk()
            root.withdraw()
            session = None
            state, errors = 0, []
            deadline = perf_counter() + 50

            def poll():
                nonlocal state
                try:
                    self.assertLess(perf_counter(), deadline, f"UI stalled at {state}")
                    view = session.view
                    if view is not None:
                        body = view.history.get("1.0", "end")
                        if state < 3 and not view.selected_file.instate(["disabled"]) and (
                                state == 0 or expectations[state - 1] in body):
                            state += 1
                            view.selected_file.invoke()
                        elif state == 3 and expectations[2] in body and not view.document_export.instate(["disabled"]):
                            state = 4
                            view.document_export.invoke()
                        elif state == 4 and output.is_file() and not view.last_output.instate(["disabled"]):
                            state = 5
                            self.assertIn("15 cm", output.read_text(encoding="utf-8"))
                            view.last_output.invoke()
                        elif state == 5 and "Metin dosyas\u0131 yeniden okunarak do\u011fruland\u0131." in body:
                            state = 6
                            session._detach()
                            return
                    root.after(25, poll)
                except Exception as exc:
                    errors.append(exc)
                    session._detach()

            def desktop_for_test(window):
                nonlocal session
                self.assertIs(window, root)
                session = DesktopSession(window, structured_preview=reader, experimental_exports=True)
                root.after(25, poll)
                return session

            with (patch.object(tk, "Tk", return_value=root),
                  patch.object(sys, "argv", ["jarvis", "--desktop"]),
                  patch("jarvis.__main__.development_profile", return_value=profile),
                  patch("jarvis.desktop_session.DesktopSession", side_effect=desktop_for_test) as desktop,
                  patch.object(filedialog, "askopenfilename", side_effect=[*map(str, sources), str(sources[0])]),
                  patch.object(filedialog, "asksaveasfilename", return_value=str(output)),
                  patch("jarvis.__main__.brain_decide") as brain):
                code = main()
            desktop.assert_called_once_with(root)
            if errors:
                raise errors[0]
            self.assertEqual((code, state), (0, 6))
            brain.assert_not_called()
            self.assertEqual([digest(path.read_bytes()) for path in sources], originals)


@unittest.skipUnless(os.name == "nt" and all(os.environ.get(k) for k in _KEYS),
                     "explicit offline fixture sandbox required")
class SandboxDesktopTests(SandboxDesktopScenario, unittest.TestCase):
    def test_jarvis_reads_three_formats_and_reopens_verified_pdf_export(self):
        reader = sandbox_fixture_preview(*(os.environ[k] for k in _KEYS[:4]),
                                         pdf_page=2, xlsx_sheet="Energy", xlsx_range=(7, 4, 7, 4))
        self.exercise_jarvis_screen(reader, Path(os.environ["BRIDGE_FIXTURES"]))
        self.assertFalse(tuple(Path(os.environ["BRIDGE_IN"]).glob("*.bin")))

    def test_unowned_session_is_refused_without_fallback_or_input_copy(self):
        reader = sandbox_fixture_preview(os.environ["BRIDGE_WSB"], "00000000-0000-0000-0000-000000000000",
                                         os.environ["BRIDGE_IN"], os.environ["BRIDGE_OUT"], pdf_page=2,
                                         xlsx_sheet="Energy", xlsx_range=(7,4,7,4))
        with self.assertRaises(FileObservationError):
            reader.decode(".pdf", b"fixture bytes must not reach another session")
        self.assertFalse(tuple(Path(os.environ["BRIDGE_IN"]).glob("*.bin")))


_MANAGED_KEYS = ("BRIDGE_WSB", "BRIDGE_FIXTURES", "OWNED_PACKAGE")


@unittest.skipUnless(os.name == "nt" and all(os.environ.get(k) for k in _MANAGED_KEYS),
                     "explicit fixtures and offline Sandbox package required")
class OwnedSandboxDesktopTests(SandboxDesktopScenario, unittest.TestCase):
    def test_one_automatically_opened_guest_serves_desktop_then_closes(self):
        cli = Path(os.environ["BRIDGE_WSB"])
        started = perf_counter()
        with owned_sandbox_fixture_preview(cli, os.environ["OWNED_PACKAGE"], pdf_page=2,
                                           xlsx_sheet="Energy", xlsx_range=(7, 4, 7, 4)) as (owned, reader):
            ready = perf_counter()
            formats = []

            def decode(extension, data):
                self.assertEqual(_listing(cli), {owned})
                result = reader.decode(extension, data)
                formats.append(extension)
                return result

            self.exercise_jarvis_screen(replace(reader, decode=decode), Path(os.environ["BRIDGE_FIXTURES"]))
            self.assertEqual(formats, [".pdf", ".docx", ".xlsx", ".pdf"])
            self.assertEqual(_listing(cli), {owned})
        self.assertNotIn(owned, _listing(cli))
        print(f"Owned Sandbox: ready {ready-started:.2f}s, closed {perf_counter()-started:.2f}s", flush=True)
