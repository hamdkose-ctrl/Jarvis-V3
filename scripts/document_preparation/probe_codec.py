"""Developer-only structured parser probe using the existing Windows Job Object.

Only trusted synthetic fixtures. Optional explicit AppContainer profile uses
the same resource-limited process launch. Windows security acceptance remains
mandatory. No runtime dispatch.
"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys

# Isolated Python (-I) ignores PYTHONPATH. Only the developer-controlled
# repository source and script directory are added, never the document path.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]
from codec_protocol import digest, encode_response, decode_response, ProbeProtocolError
from windows_job_probe import run_job
from probe_staging import staging_directory, isolation_root
from jarvis.file_documents import select_file, read_selected_bytes
from jarvis.structured_documents import StructuredLimits, decode_structured

_SUFFIXES = (".pdf", ".docx", ".xlsx")


def child(root):
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    if request["suffix"] not in _SUFFIXES:
        raise ProbeProtocolError("invalid_document_format")
    limits = StructuredLimits(**request["limits"])
    raw = read_selected_bytes(select_file(root / "input.bin"), byte_budget=request["input_bytes"])
    if len(raw) != request["input_bytes"] or digest(raw) != request["source_sha256"]:
        raise ProbeProtocolError("staged_source_changed")
    values, limitations = decode_structured(raw, request["suffix"], limits)
    response = encode_response(request["source_sha256"], [asdict(v) for v in values],
                               list(limitations), output_budget=request["output_budget"])
    with (root / "result.json").open("xb") as stream:
        stream.write(response)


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
        request = {"suffix": suffix, "limits": asdict(limits), "input_bytes": len(raw),
                   "source_sha256": identity, "output_budget": output_budget}
        with (root / "request.json").open("x", encoding="utf-8") as stream:
            json.dump(request, stream)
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
