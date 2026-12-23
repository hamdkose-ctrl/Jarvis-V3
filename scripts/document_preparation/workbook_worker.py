"""Read only Excel in the existing isolated document worker."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
# Isolated Python ignores PYTHONPATH. Use only the verified staged source.
sys.path.insert(0, str(HERE.parents[1] / "src"))

from jarvis.document_runtime.codec_protocol import ProbeProtocolError, digest, encode_response
from jarvis.document_runtime.probe_staging import read_staged_input
from jarvis.structured_documents import StructuredLimits, decode_structured


def child(root):
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    if request.get("operation") != "decode" or request.get("suffix") != ".xlsx":
        raise ProbeProtocolError("invalid_workbook_request")
    limits = StructuredLimits(**request["limits"])
    raw = read_staged_input(root, "input.bin", expected_bytes=request["input_bytes"])
    if len(raw) != request["input_bytes"] or digest(raw) != request["source_sha256"]:
        raise ProbeProtocolError("staged_source_changed")
    bundled_site = HERE.parents[1] / "src" / "jarvis" / "document_runtime" / "docling_site"
    if bundled_site.is_dir():
        os.environ["OPENBLAS_NUM_THREADS"] = "1"
        sys.path.insert(0, str(bundled_site))
    values, limitations = decode_structured(raw, ".xlsx", limits)
    response = encode_response(request["source_sha256"], [asdict(v) for v in values],
                               list(limitations), output_budget=request["output_budget"])
    with (root / "result.json").open("xb") as stream:
        stream.write(response)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--child":
        raise SystemExit(2)
    child(Path(sys.argv[2]))
