"""Portable source/dimension/digest checks for the raster child result."""
import json
import struct
import unittest

from jarvis.document_runtime.codec_protocol import digest, decode_raster_response, ProbeProtocolError


class RasterTransportTests(unittest.TestCase):
    def setUp(self):
        # Header fixture only; complete PNG verification belongs to the child.
        self.png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", 20, 10) + b"\0" * 9
        self.meta = {"schema": 1, "source_sha256": digest(b"pdf"), "page": 2,
                     "width": 20, "height": 10, "raster_sha256": digest(self.png)}

    def check(self, *, png=None, meta=None, **kw):
        options = dict(source_digest=self.meta["source_sha256"], page=2,
                       pixel_budget=200, png_budget=100)
        options.update(kw)
        return decode_raster_response(json.dumps(self.meta if meta is None else meta).encode(),
                                      self.png if png is None else png, **options)

    def test_exact_source_page_and_raster(self):
        self.assertEqual(self.check(), (20, 10))

    def test_wrong_page_source_digest_and_dimensions(self):
        for field, value in (("page", 1), ("source_sha256", "wrong"),
                             ("raster_sha256", "wrong"), ("width", 21), ("height", True)):
            with self.subTest(field=field):
                with self.assertRaises(ProbeProtocolError):
                    self.check(meta={**self.meta, field: value})

    def test_reject_limits_and_tampered_header(self):
        for options in ({"pixel_budget": 199}, {"png_budget": 10}, {"png": b"bad"}):
            with self.subTest(options=options):
                with self.assertRaises(ProbeProtocolError):
                    self.check(**options)

    def test_wasm_raster_is_bound_to_the_selected_pdf_and_page(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from jarvis.file_documents import FileObservationError
        from jarvis.windows_file_effects import observe_read_candidate
        from jarvis.document_runtime.wasm_preview_session import render_pdf_fixture

        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "selected.pdf"
            path.write_bytes(b"synthetic PDF bytes")
            selected = observe_read_candidate(path)
            with (patch("jarvis.document_runtime.wasm_preview_session._fixture_runtime",
                        return_value=(root / "bin/node.exe", root / "assets")),
                  patch("jarvis.document_runtime.wasm_preview_session._preview_rows", return_value=(20, 10, self.png)) as call):
                result = render_pdf_fixture(root, selected, 2, for_ocr=True)
                self.assertEqual((result.page, result.width, result.height, result.png),
                                 (2, 20, 10, self.png))
                self.assertEqual(result.source_digest, digest(b"synthetic PDF bytes"))
                self.assertEqual(call.call_args.kwargs["appcontainer_profile"], "Jarvis.Readers.Fixture")
                self.assertEqual(call.call_args.args[4], ("2", "ocr"))
                with self.assertRaises(ProbeProtocolError):
                    render_pdf_fixture(root, selected, 201, for_ocr=True)
                def changed(*args, **kwargs):
                    path.write_bytes(b"changed")
                    return 20, 10, self.png
                call.side_effect = changed
                with self.assertRaisesRegex((FileObservationError, ProbeProtocolError), "selection_changed|original_source_changed"):
                    render_pdf_fixture(root, selected, 2, for_ocr=True)


    def test_full_ocr_reuses_verified_input_and_rejects_changes_before_return(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from jarvis.file_documents import FileObservationError
        from jarvis.document_runtime import wasm_preview_session as reader

        data = b"selected original PDF bytes"
        with TemporaryDirectory() as folder:
            root = Path(folder)
            def worker(node, args, *, cwd, **options):
                page = int(args[-2])
                self.assertEqual((cwd / "input.bin").read_bytes(), data)
                self.assertFalse((cwd / "preview.json").exists())
                self.assertFalse((cwd / "raster.png").exists())
                self.assertEqual(options["memory_bytes"], 192 * 1024**2)
                (cwd / "preview.json").write_text(json.dumps(
                    {**self.meta, "page": page, "source_sha256": digest(data)}))
                (cwd / "raster.png").write_bytes(self.png)
                return 0
            with (patch.object(reader, "staging_directory", lambda *_: nullcontext(root)),
                  patch.object(reader, "_fixture_runtime", return_value=(root / "node.exe", root)),
                  patch.object(reader, "_verified_module", return_value=b"module") as module,
                  patch.object(reader, "run_job", side_effect=worker) as job):
                with self.assertRaisesRegex((FileObservationError, ProbeProtocolError),
                                            "selection_changed|original_source_changed"):
                    with reader.pdf_ocr_rasters(root, data, full=True) as render:
                        first, second = render(2), render(200)
                        self.assertEqual((first.page, second.page), (2, 200))
                        self.assertEqual(first.source, second.source)
                        self.assertEqual(first.source_digest, digest(data))
                        self.assertEqual(second.png, self.png)
                        (root / "input.bin").write_bytes(b"changed")
                module.assert_called_once()
                self.assertEqual(job.call_count, 2)
