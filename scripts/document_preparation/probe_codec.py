"""Developer-only structured parser probe using the existing Windows Job Object.

Only trusted synthetic fixtures. Optional explicit AppContainer profile uses
the same resource-limited process launch. Windows security acceptance remains
mandatory. No runtime dispatch.
"""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys

# Isolated Python (-I) ignores PYTHONPATH. Only the developer-controlled
# repository source and script directory are added, never the document path.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]
from codec_protocol import (digest, encode_response, decode_response,
                            decode_raster_response, ProbeProtocolError)
from windows_job_probe import run_job
from probe_staging import staging_directory, isolation_root, read_staged_input
from jarvis.file_documents import select_file, read_selected_bytes
from jarvis.document_conversion import EXPORT_MAX_BYTES, PDF_PNG_SOURCE_MAX_BYTES
from jarvis.structured_documents import StructuredLimits, decode_structured
from jarvis.pdf_raster import PageRaster, render_pdf_bytes

_SUFFIXES = (".pdf", ".docx", ".xlsx")


def child(root):
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    if request.get("operation") in ("pdf-docx", "pdf-table"):
        from pdf_editable_docx_codec import convert_pdf_editable_docx, convert_pdf_table_xlsx

        if request["suffix"] != ".pdf" or not 1 <= request["input_bytes"] <= PDF_PNG_SOURCE_MAX_BYTES:
            raise ProbeProtocolError("invalid_document_format")
        raw = read_staged_input(root, "input.bin", expected_bytes=request["input_bytes"])
        if digest(raw) != request["source_sha256"]:
            raise ProbeProtocolError("staged_source_changed")
        sys.path.insert(0, str(HERE / "docling_site"))
        table = request.get("table")
        if request["operation"] == "pdf-table":
            os.environ["OPENBLAS_NUM_THREADS"] = "1"
        payload = convert_pdf_table_xlsx(raw, *table) if request["operation"] == "pdf-table" else convert_pdf_editable_docx(raw)
        with (root / "result.bin").open("xb") as stream:
            stream.write(payload)
        return
    if request.get("operation") == "raster":
        if request["suffix"] != ".pdf":
            raise ProbeProtocolError("invalid_document_format")
        raw = read_staged_input(root, "input.pdf", expected_bytes=request["input_bytes"])
        source = digest(raw)
        if source != request["source_sha256"]:
            raise ProbeProtocolError("staged_source_changed")
        width, height, png = render_pdf_bytes(raw, page=request["page"], dpi=request["dpi"],
            pixel_budget=request["pixel_budget"], png_budget=request["png_budget"],
            fit_for_ocr=request["fit_for_ocr"])
        with (root / "result.png").open("xb") as stream:
            stream.write(png)
        with (root / "result.json").open("x", encoding="utf-8") as stream:
            json.dump({"schema": 1, "source_sha256": source, "page": request["page"],
                       "width": width, "height": height, "raster_sha256": digest(png)}, stream)
        return
    if request.get("operation") == "image-pdf":
        from jarvis.image_pdf import render_image_pdf

        raw = read_staged_input(root, "input.bin", expected_bytes=request["input_bytes"])
        identity = digest(raw)
        if identity != request["source_sha256"]:
            raise ProbeProtocolError("staged_source_changed")
        artifact = render_image_pdf(raw, suffix=request["suffix"])
        with (root / "result.pdf").open("xb") as stream:
            stream.write(artifact.pdf)
        with (root / "result.json").open("x", encoding="ascii") as stream:
            json.dump({"source_sha256": identity, "pdf_sha256": digest(artifact.pdf),
                       "width": artifact.width, "height": artifact.height}, stream)
        return
    if request.get("operation") != "decode":
        raise ProbeProtocolError("invalid_probe_operation")
    if request["suffix"] not in _SUFFIXES:
        raise ProbeProtocolError("invalid_document_format")
    limits = StructuredLimits(**request["limits"])
    raw = read_staged_input(root, "input.bin", expected_bytes=request["input_bytes"])
    if len(raw) != request["input_bytes"] or digest(raw) != request["source_sha256"]:
        raise ProbeProtocolError("staged_source_changed")
    bundled_site = HERE / "docling_site"
    if request["suffix"] == ".xlsx" and bundled_site.is_dir():
        # Only the explicitly staged, verified developer bundle supplies this.
        # The bundled numerical library may also be loaded indirectly by OpenPyXL.
        os.environ["OPENBLAS_NUM_THREADS"] = "1"
        sys.path.insert(0, str(bundled_site))
    values, limitations = decode_structured(raw, request["suffix"], limits)
    response = encode_response(request["source_sha256"], [asdict(v) for v in values],
                               list(limitations), output_budget=request["output_budget"])
    with (root / "result.json").open("xb") as stream:
        stream.write(response)


def _launch_child(root, *, memory_bytes, timeout_ms, appcontainer_profile):
    exe = Path(sys.executable).absolute()
    args = ("-I", str(Path(__file__).resolve()), "--child", str(root))
    if sys.platform == "win32":
        status = run_job(exe, args, cwd=root, memory_bytes=memory_bytes, timeout_ms=timeout_ms,
                         appcontainer_profile=appcontainer_profile)
    else:
        # Explicit non-Windows synthetic experiment, not resource containment.
        status = subprocess.run([str(exe), *args], cwd=root, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=timeout_ms / 1000, check=False).returncode
    if status != 0:
        raise ProbeProtocolError("codec_child_failed")


def probe_raster(selection, *, page, dpi, input_budget, pixel_budget, png_budget,
                 memory_bytes, timeout_ms, appcontainer_profile=None, approved_root=None, fit_for_ocr=False):
    if (selection.path.suffix.casefold() != ".pdf"
            or any(type(n) is not int or n <= 0 for n in
                   (page, dpi, input_budget, pixel_budget, png_budget, memory_bytes, timeout_ms))
            or not 72 <= dpi <= 600 or timeout_ms >= 0xffffffff
            or type(fit_for_ocr) is not bool or (fit_for_ocr and not 96 <= dpi <= 144)):
        raise ProbeProtocolError("invalid_raster_budget")
    isolation_root(appcontainer_profile, approved_root)
    raw = read_selected_bytes(selection, byte_budget=input_budget)
    identity = digest(raw)
    with staging_directory(appcontainer_profile, approved_root) as root:
        with (root / "input.pdf").open("xb") as stream:
            stream.write(raw)
        request = {"operation": "raster", "suffix": ".pdf", "input_bytes": len(raw),
                   "source_sha256": identity, "page": page, "dpi": dpi,
                   "pixel_budget": pixel_budget, "png_budget": png_budget, "fit_for_ocr": fit_for_ocr}
        with (root / "request.json").open("x", encoding="utf-8") as stream:
            json.dump(request, stream)
        _launch_child(root, memory_bytes=memory_bytes, timeout_ms=timeout_ms,
                      appcontainer_profile=appcontainer_profile)
        meta = read_selected_bytes(select_file(root / "result.json"), byte_budget=4096)
        png = read_selected_bytes(select_file(root / "result.png"), byte_budget=png_budget)
        width, height = decode_raster_response(meta, png, source_digest=identity, page=page,
                                              pixel_budget=pixel_budget, png_budget=png_budget)
        if read_selected_bytes(selection, byte_budget=input_budget) != raw:
            raise ProbeProtocolError("original_source_changed")
        return PageRaster(selection, identity, page, width, height, png)


def probe_image_pdf(selection, *, appcontainer_profile, approved_root):
    from jarvis.image_pdf import (IMAGE_INPUT_MAX_BYTES, IMAGE_PDF_MAX_BYTES, IMAGE_PDF_MAX_PIXELS,
                                  IMAGE_SUFFIXES, ImagePdf, ObservedImagePdf)

    if not appcontainer_profile or approved_root is None:
        raise ProbeProtocolError("image_pdf_isolation_required")
    isolation_root(appcontainer_profile, approved_root)
    suffix = selection.path.suffix.casefold()
    if suffix not in IMAGE_SUFFIXES:
        raise ProbeProtocolError("invalid_image_pdf_input")
    raw = read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES)
    identity = digest(raw)
    with staging_directory(appcontainer_profile, approved_root) as root:
        (root / "input.bin").write_bytes(raw)
        request = {"operation":"image-pdf", "suffix":suffix, "input_bytes":len(raw), "source_sha256":identity}
        (root / "request.json").write_text(json.dumps(request), encoding="ascii")
        _launch_child(root, memory_bytes=512 * 1024 * 1024, timeout_ms=5000,
                      appcontainer_profile=appcontainer_profile)
        meta = json.loads(read_selected_bytes(select_file(root / "result.json"), byte_budget=1024))
        pdf = read_selected_bytes(select_file(root / "result.pdf"), byte_budget=IMAGE_PDF_MAX_BYTES)
        if (type(meta) is not dict or set(meta) != {"source_sha256", "pdf_sha256", "width", "height"}
                or meta["source_sha256"] != identity or meta["pdf_sha256"] != digest(pdf)
                or not pdf.startswith(b"%PDF-1.4") or not pdf.endswith(b"%%EOF\n")
                or any(type(meta[k]) is not int or meta[k] <= 0 for k in ("width", "height"))
                or meta["width"] * meta["height"] > IMAGE_PDF_MAX_PIXELS):
            raise ProbeProtocolError("image_pdf_receipt_mismatch")
    if read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES) != raw:
        raise ProbeProtocolError("original_source_changed")
    return ObservedImagePdf(selection, ImagePdf(identity, meta["width"], meta["height"], pdf))


def probe_pdf_export(raw, *, appcontainer_profile, approved_root, table=None):
    if not appcontainer_profile or approved_root is None or sys.platform != "win32":
        raise ProbeProtocolError("pdf_docx_isolation_required")
    if type(raw) is not bytes or not 1 <= len(raw) <= PDF_PNG_SOURCE_MAX_BYTES:
        raise ProbeProtocolError("invalid_pdf_docx_input")
    isolation_root(appcontainer_profile, approved_root)
    with staging_directory(appcontainer_profile, approved_root) as root:
        (root / "input.bin").write_bytes(raw)
        request = {"operation": "pdf-docx", "suffix": ".pdf", "input_bytes": len(raw), "source_sha256": digest(raw)}
        if table is not None:
            request.update(operation="pdf-table", table=table)
        (root / "request.json").write_text(json.dumps(request), encoding="ascii")
        _launch_child(root, memory_bytes=512 * 1024 * 1024, timeout_ms=6000,
                      appcontainer_profile=appcontainer_profile)
        return read_selected_bytes(select_file(root / "result.bin"), byte_budget=EXPORT_MAX_BYTES)


def probe(path, *, limits, input_budget, output_budget, memory_bytes, timeout_ms,
          appcontainer_profile=None, approved_root=None):
    if (not isinstance(limits, StructuredLimits)
            or any(type(n) is not int or n <= 0 for n in
                   (input_budget, output_budget, memory_bytes, timeout_ms))
            or timeout_ms >= 0xffffffff):
        raise ProbeProtocolError("invalid_probe_budget")
    isolation_root(appcontainer_profile, approved_root)
    selection = select_file(path)
    suffix = selection.path.suffix.casefold()
    if suffix not in _SUFFIXES:
        raise ProbeProtocolError("invalid_document_format")
    raw = read_selected_bytes(selection, byte_budget=input_budget)
    identity = digest(raw)
    with staging_directory(appcontainer_profile, approved_root) as root:
        with (root / "input.bin").open("xb") as stream:
            stream.write(raw)
        request = {"operation": "decode", "suffix": suffix, "limits": asdict(limits), "input_bytes": len(raw),
                   "source_sha256": identity, "output_budget": output_budget}
        with (root / "request.json").open("x", encoding="utf-8") as stream:
            json.dump(request, stream)
        _launch_child(root, memory_bytes=memory_bytes, timeout_ms=timeout_ms,
                      appcontainer_profile=appcontainer_profile)
        result = root / "result.json"
        response = read_selected_bytes(select_file(result), byte_budget=output_budget)
        rows, limitations = decode_response(response, source_digest=identity,
            output_budget=output_budget, value_budget=limits.values,
            character_budget=limits.characters)
        if read_selected_bytes(selection, byte_budget=input_budget) != raw:
            raise ProbeProtocolError("original_source_changed")
        return {"source_sha256": identity, "values": rows, "limitations": limitations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--appcontainer-profile")
    parser.add_argument("--approved-root", type=Path)
    for key in ("input-bytes", "output-bytes", "memory-bytes", "timeout-ms",
                "expanded-bytes", "entries", "values", "characters", "pages"):
        parser.add_argument("--" + key, type=int)
    args = parser.parse_args()
    if args.child is not None:
        child(args.child)
        return
    if args.fixture is None or not args.fixture.is_absolute() or any(
            getattr(args, key) is None for key in ("input_bytes", "output_bytes", "memory_bytes",
                "timeout_ms", "expanded_bytes", "entries", "values", "characters", "pages")):
        parser.error("absolute fixture and all explicit budgets required")
    result = probe(args.fixture, limits=StructuredLimits(args.expanded_bytes, args.entries,
        args.values, args.characters, args.pages), input_budget=args.input_bytes,
        output_budget=args.output_bytes, memory_bytes=args.memory_bytes, timeout_ms=args.timeout_ms,
        appcontainer_profile=args.appcontainer_profile, approved_root=args.approved_root)
    # No extracted document text is logged.
    print(json.dumps({"source_sha256": result["source_sha256"],
                      "values": len(result["values"]), "limitations": len(result["limitations"])}))


if __name__ == "__main__":
    main()
