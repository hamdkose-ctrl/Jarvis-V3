"""Explicit developer-only local Tesseract candidate experiment.

Usage: python scripts/document_preparation/probe_ocr.py --engine <absolute exe>
       --tessdata <absolute directory> --image <absolute PNG> --width N --height N
       --expected <known text> --bytes N --output-bytes N --words N --timeout N
For a selected PDF page, replace --image/--width/--height with
       --pdf <absolute PDF> --page N --dpi N --pixels N --png-bytes N.

Run only with a developer-provisioned, trusted engine and synthetic fixture.
No downloads, PATH executable search, model-selected commands or shell.
Windows experiment optionally uses an explicit AppContainer profile for the
OCR executable and PDF raster child. Both use the same launch boundary;
Windows isolation remains unaccepted until the real experiment passes.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import time

from jarvis.file_documents import read_selected_bytes, select_file
from jarvis.ocr_evidence import parse_tsv, image_document
from jarvis.pdf_raster import raster_pdf_page, bind_page_ocr
from probe_codec import probe_raster
from windows_job_probe import run_job
from probe_staging import staging_directory, isolation_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("engine", "tessdata"):
        parser.add_argument("--" + name, type=Path, required=True)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--image", type=Path)
    inputs.add_argument("--pdf", type=Path)
    for name in ("bytes", "output-bytes", "words", "timeout"):
        parser.add_argument("--" + name, type=int, required=True)
    for name in ("width", "height", "page", "dpi", "pixels", "png-bytes"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--memory-bytes", type=int)
    parser.add_argument("--appcontainer-profile")
    parser.add_argument("--approved-root", type=Path)
    parser.add_argument("--expected", required=True)
    args = parser.parse_args()
    try:
        isolation_root(args.appcontainer_profile, args.approved_root)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    path = args.image or args.pdf
    if not all(path.is_absolute() for path in (args.engine, args.tessdata, path)):
        parser.error("absolute paths required")
    if args.engine.name.casefold() not in ("tesseract.exe", "tesseract"):
        parser.error("explicit Tesseract executable required")
    if any(n <= 0 for n in (args.bytes, args.output_bytes, args.words, args.timeout)) or not args.expected.strip():
        parser.error("positive limits and known expected text required")
    if not args.engine.is_file() or not all((args.tessdata / (lang + ".traineddata")).is_file()
                                            for lang in ("tur", "eng")):
        parser.error("provision trusted engine and Turkish/English language data first")
    if sys.platform == "win32" and (args.memory_bytes is None or args.memory_bytes <= 0):
        parser.error("Windows OCR requires an explicit --memory-bytes budget")
    begin = time.monotonic()
    selected = select_file(path)
    raster = None
    if args.pdf:
        if (any(n is None or n <= 0 for n in (args.page, args.dpi, args.pixels, args.png_bytes))
                or args.width is not None or args.height is not None):
            parser.error("PDF requires page, dpi, pixels and png-bytes only")
        if sys.platform == "win32":
            raster = probe_raster(selected, page=args.page, dpi=args.dpi,
                input_budget=args.bytes, pixel_budget=args.pixels, png_budget=args.png_bytes,
                memory_bytes=args.memory_bytes, timeout_ms=args.timeout * 1000,
                appcontainer_profile=args.appcontainer_profile, approved_root=args.approved_root)
        else:
            raster = raster_pdf_page(selected, page=args.page, dpi=args.dpi,
                                     byte_budget=args.bytes, pixel_budget=args.pixels,
                                     png_budget=args.png_bytes)
        image, width, height = raster.png, raster.width, raster.height
    else:
        if (any(n is None or n <= 0 for n in (args.width, args.height))
                or any(n is not None for n in (args.page, args.dpi, args.pixels, args.png_bytes))):
            parser.error("PNG requires width and height only")
        image = read_selected_bytes(selected, byte_budget=args.bytes)
        width, height = args.width, args.height
    # Match actual PNG IHDR dimensions before invoking the native decoder.
    if (len(image) < 33 or image[:8] != b"\x89PNG\r\n\x1a\n"
            or image[8:16] != b"\x00\x00\x00\x0dIHDR"
            or int.from_bytes(image[16:20], "big") != width
            or int.from_bytes(image[20:24], "big") != height):
        parser.error("PNG dimensions do not match the fixture")
    with staging_directory(args.appcontainer_profile, args.approved_root) as root:
        source, output = root / "fixture.png", root / "output.tsv"
        source.write_bytes(image)
        if sys.platform == "win32":
            status = run_job(args.engine, (str(source), str(root / "output"),
                "--tessdata-dir", str(args.tessdata), "-l", "tur+eng", "--psm", "6", "tsv"),
                cwd=root, memory_bytes=args.memory_bytes, timeout_ms=args.timeout * 1000,
                appcontainer_profile=args.appcontainer_profile)
        else:
            with output.open("xb") as target:
                completed = subprocess.run(
                    [str(args.engine), str(source), "stdout", "--tessdata-dir",
                     str(args.tessdata), "-l", "tur+eng", "--psm", "6", "tsv"],
                    stdin=subprocess.DEVNULL, stdout=target, stderr=subprocess.DEVNULL,
                    cwd=root, shell=False, timeout=args.timeout, check=False)
            status = completed.returncode
        if status != 0:
            raise SystemExit("OCR candidate failed")
        # Post-process output limit, not a live disk or memory bound.
        if output.stat().st_size > args.output_bytes:
            raise SystemExit("OCR output exceeded budget")
        with output.open("rb") as stream:
            raw = stream.read(args.output_bytes + 1)
        if raster is None:
            words = parse_tsv(raw, page=1, image_width=width, image_height=height,
                              byte_budget=args.output_bytes, word_budget=args.words)
            observation = image_document(selected, image, words)
        else:
            observation = bind_page_ocr(raster, raw,
                observed_raster_digest=sha256(source.read_bytes()).hexdigest(),
                byte_budget=args.output_bytes, word_budget=args.words)
    expected = " ".join(args.expected.split())
    actual = " ".join(" ".join(value.text.split()) for value in observation.values)
    print("input_sha256=" + observation.digest)
    print("engine_sha256=" + sha256(args.engine.read_bytes()).hexdigest())
    print("words=" + str(len(observation.values)))
    if raster is not None:
        print("page=" + str(raster.page))
        print("raster_sha256=" + raster.digest)
    for lang in ("tur", "eng"):
        print(lang + "_sha256=" + sha256((args.tessdata / (lang + ".traineddata")).read_bytes()).hexdigest())
    print("elapsed_s=" + str(round(time.monotonic() - begin, 3)))
    print("exact_text_match=" + str(actual == expected))
    if actual != expected:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
