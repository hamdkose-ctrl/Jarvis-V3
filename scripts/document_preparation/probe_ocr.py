"""Explicit developer-only local Tesseract candidate experiment.

Usage: python scripts/document_preparation/probe_ocr.py --engine <absolute exe>
       --tessdata <absolute directory> --image <absolute PNG> --width N --height N
       --expected <known text> --bytes N --output-bytes N --words N --timeout N

Run only with a developer-provisioned, trusted engine and synthetic fixture.
No downloads, PATH executable search, model-selected commands or shell.
The direct child timeout is not a Windows Job Object or parser sandbox.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

from jarvis.file_documents import read_selected_bytes, select_file
from jarvis.ocr_evidence import parse_tsv, image_document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("engine", "tessdata", "image"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("width", "height", "bytes", "output-bytes", "words", "timeout"):
        parser.add_argument("--" + name, type=int, required=True)
    parser.add_argument("--expected", required=True)
    args = parser.parse_args()
    if not all(path.is_absolute() for path in (args.engine, args.tessdata, args.image)):
        parser.error("absolute paths required")
    if args.engine.name.casefold() not in ("tesseract.exe", "tesseract"):
        parser.error("explicit Tesseract executable required")
    if any(n <= 0 for n in (args.width, args.height, args.bytes, args.output_bytes,
                            args.words, args.timeout)) or not args.expected.strip():
        parser.error("positive limits and known expected text required")
    if not args.engine.is_file() or not all((args.tessdata / (lang + ".traineddata")).is_file()
                                            for lang in ("tur", "eng")):
        parser.error("provision trusted engine and Turkish/English language data first")
    selected = select_file(args.image)
    image = read_selected_bytes(selected, byte_budget=args.bytes)
    # This probe accepts PNG only. Match actual IHDR dimensions to caller
    # parameters before invoking the decoder; not full image validation.
    if (len(image) < 33 or image[:8] != b"\x89PNG\r\n\x1a\n"
            or image[8:16] != b"\x00\x00\x00\x0dIHDR"
            or int.from_bytes(image[16:20], "big") != args.width
            or int.from_bytes(image[20:24], "big") != args.height):
        parser.error("PNG dimensions do not match the fixture")
    begin = time.monotonic()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        source, output = root / "fixture.png", root / "output.tsv"
        source.write_bytes(image)
        with output.open("xb") as target:
            completed = subprocess.run(
                [str(args.engine), str(source), "stdout", "--tessdata-dir",
                 str(args.tessdata), "-l", "tur+eng", "--psm", "6", "tsv"],
                stdin=subprocess.DEVNULL, stdout=target, stderr=subprocess.DEVNULL,
                cwd=root, shell=False, timeout=args.timeout, check=False)
        if completed.returncode != 0:
            raise SystemExit("OCR candidate failed")
        # Post-process output limit, not a live disk or memory bound.
        if output.stat().st_size > args.output_bytes:
            raise SystemExit("OCR output exceeded budget")
        with output.open("rb") as stream:
            raw = stream.read(args.output_bytes + 1)
        words = parse_tsv(raw, page=1, image_width=args.width, image_height=args.height,
                          byte_budget=args.output_bytes, word_budget=args.words)
        observation = image_document(selected, image, words)
    expected = " ".join(args.expected.split())
    actual = " ".join(" ".join(word.text.split()) for word in words)
    print("input_sha256=" + observation.digest)
    print("engine_sha256=" + sha256(args.engine.read_bytes()).hexdigest())
    print("words=" + str(len(words)))
    print("elapsed_s=" + str(round(time.monotonic() - begin, 3)))
    print("exact_text_match=" + str(actual == expected))
    if actual != expected:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
