"""Measure the offline OCR candidate with generated Turkish, English and bilingual fixtures."""
import argparse
import json
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader


HERE = Path(__file__).resolve().parent
REFERENCE = "Türkçe ölçüm: Çağrı, ışık, öğün ve şüphe. Fatura 2026: 42 TL."


TURKISH_LINES = REFERENCE.replace(". Fatura", ".\nFatura")
ENGLISH_LINES = "Annual expense report.\nInvoice number 314, total 85 dollars."
MIXED_LINES = "Delivery note / Teslim fişi\nAmount: 125 dollars. Ölçüm: 35 litre."


def fixture(width, height, font, shade, *, angle=0, text=TURKISH_LINES):
    surface = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(surface)
    draw.multiline_text((36, 35), text, font=font, fill=(shade,) * 3, spacing=14)
    if angle:
        angled = surface.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor="white")
        surface.close()
        return angled
    return surface


def measure(executable, language, fonts, *, profile=None, approved_root=None):
    if not all(p.is_absolute() for p in (executable, language, fonts)):
        raise ValueError("explicit absolute fixture dependencies required")
    with TemporaryDirectory(prefix="jarvis-ocr-fixtures-") as temp:
        root = Path(temp).resolve()
        results = {}
        command = [sys.executable, "-I", str(HERE / "probe_ocr.py"), "--engine", str(executable),
                   "--tessdata", str(language),
                   "--bytes", "2000000", "--output-bytes", "80000", "--words", "100",
                   "--timeout", "12", "--memory-bytes", str(512 * 1024 * 1024)]
        if profile is not None:
            if approved_root is None:
                raise ValueError("profile requires a provisioned staging root")
            command += ["--appcontainer-profile", profile, "--approved-root", str(approved_root)]

        def run(name, args, *, expected=REFERENCE):
            completed = subprocess.run(command + ["--expected", expected] + args, cwd=HERE.parents[1], stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=28, check=False)
            fields = dict(line.split("=", 1) for line in completed.stdout.splitlines() if "=" in line)
            if fields.get("exact_text_match") not in ("True","False"):
                raise RuntimeError(f"OCR fixture did not yield evidence: {name}; exit {completed.returncode}")
            passed = fields["exact_text_match"] == "True"
            if completed.returncode != (0 if passed else 1):
                raise RuntimeError(f"OCR fixture exit mismatched evidence: {name}")
            results[name] = dict(exact_match=passed, words=int(fields["words"]),
                                 elapsed_seconds=float(fields["elapsed_s"]))
            if "page" in fields:
                results[name]["page"] = int(fields["page"])
            return fields["engine_sha256"], fields["tur_sha256"], fields["eng_sha256"]

        cases = (("sans_clean", "arial.ttf", 35, 0, 0),
                 ("bold", "arialbd.ttf", 34, 0, 0),
                 ("serif", "times.ttf", 35, 0, 0),
                 ("low_contrast", "arial.ttf", 32, 168, 0),
                 ("small", "arial.ttf", 17, 0, 0),
                 ("slanted", "arial.ttf", 32, 0, 4))
        identity = None
        for name, style, size, shade, angle in cases:
            path = root / (name + ".png")
            with fixture(1000, 225, ImageFont.truetype(str(fonts / style), size), shade, angle=angle) as image:
                image.save(path)
            observed = run(name, ["--image", str(path), "--width", "1000", "--height", "225"])
            if identity is not None and identity != observed:
                raise RuntimeError("OCR package identity changed")
            identity = observed
        pdf = root / "image_only.pdf"
        pages = (("scan_pdf_second_page", TURKISH_LINES),
                 ("scan_pdf_english", ENGLISH_LINES),
                 ("scan_pdf_bilingual", MIXED_LINES))
        with ExitStack() as stack:
            first = stack.enter_context(Image.new("RGB", (1200, 300), "white"))
            font = ImageFont.truetype(str(fonts / "arial.ttf"), 39)
            rest = [stack.enter_context(fixture(1200, 300, font, 0, text=text)) for _, text in pages]
            first.save(pdf, save_all=True, append_images=rest, resolution=144)
        document = PdfReader(pdf)
        if len(document.pages) != len(pages) + 1 or any(page.extract_text().strip() for page in document.pages):
            raise RuntimeError("image-only PDF fixture expected")
        for page, (name, expected) in enumerate(pages, start=2):
            if run(name, ["--pdf", str(pdf), "--page", str(page), "--dpi", "144",
                          "--pixels", "2000000", "--png-bytes", "1000000"], expected=expected) != identity:
                raise RuntimeError("OCR package identity changed")
        return dict(engine_sha256=identity[0], tur_sha256=identity[1], eng_sha256=identity[2],
                    fixtures=results, exact=sum(value["exact_match"] for value in results.values()),
                    total=len(results), appcontainer_requested=profile is not None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("engine", "language", "fonts"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--appcontainer-profile")
    parser.add_argument("--approved-root", type=Path)
    args = parser.parse_args()
    if (args.appcontainer_profile is None) != (args.approved_root is None):
        parser.error("profile and approved root must be paired")
    result = measure(args.engine, args.language, args.fonts, profile=args.appcontainer_profile,
                     approved_root=args.approved_root)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
