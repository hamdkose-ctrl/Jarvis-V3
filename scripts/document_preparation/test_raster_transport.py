"""Portable source/dimension/digest checks for the raster child result."""
import json
import struct
import unittest

from codec_protocol import digest, decode_raster_response, ProbeProtocolError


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
