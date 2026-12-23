"""Shared raster evidence and OCR binding for the isolated reader."""
from dataclasses import dataclass
from hashlib import sha256

from jarvis.file_documents import DocumentRead, SourceValue
from jarvis.file_identity import FileObservationError, SelectedFile
from jarvis.ocr_evidence import parse_tsv


@dataclass(frozen=True, slots=True)
class PageRaster:
    source: SelectedFile
    source_digest: str
    page: int
    width: int
    height: int
    png: bytes

    @property
    def digest(self):
        return sha256(self.png).hexdigest()


def bind_page_ocr(raster, tsv, *, observed_raster_digest, byte_budget, word_budget):
    """The trusted worker must report the input raster identity it actually used."""
    if not isinstance(raster, PageRaster) or raster.digest != observed_raster_digest:
        raise FileObservationError("ocr_raster_identity_mismatch")
    if (len(raster.png) < 33 or raster.png[:8] != b"\x89PNG\r\n\x1a\n"
            or raster.png[8:16] != b"\0\0\0\rIHDR"
            or int.from_bytes(raster.png[16:20], "big") != raster.width
            or int.from_bytes(raster.png[20:24], "big") != raster.height):
        raise FileObservationError("invalid_ocr_raster")
    words = parse_tsv(tsv, page=raster.page, image_width=raster.width, image_height=raster.height,
                      byte_budget=byte_budget, word_budget=word_budget)
    return DocumentRead(raster.source, raster.source_digest,
                        tuple(SourceValue(w.location, w.text, "ocr") for w in words),
                        ("ocr_estimate_not_verified_transcription", "ocr_boxes_are_raster_pixels",
                         f"ocr_only_page:{raster.page}", f"raster_sha256:{raster.digest}"))
