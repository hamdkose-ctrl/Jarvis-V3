"""Decode one image in the existing no-network guest's bounded Node child."""
import json

from jarvis.document_runtime.codec_protocol import digest
from jarvis.document_runtime.isolated_workspace import staging_directory
from jarvis.document_runtime.windows_job import run_job
from jarvis.file_documents import read_selected_bytes
from jarvis.file_identity import FileObservationError
from jarvis.documents.image_pdf import (IMAGE_INPUT_MAX_BYTES, IMAGE_PDF_MAX_PIXELS, IMAGE_SUFFIXES,
                              image_pdf_from_rgba)
from jarvis.windows_file_handles import observe_read_candidate
from jarvis.document_runtime.wasm_preview_session import verified_pdf_page_count

JIMP_SHA256 = "cb87454cffa89417a4720604e7b5c4406feff79d5910f2d02b9101bf5653061e"
JIMP_BYTES = 731728
PNG = b"\x89PNG\r\n\x1a\n"
DECODE = r"""
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import {SourceTextModule} from 'node:vm';
if (!process.permission || process.permission.has('net')) throw Error('isolation');
const [pin, bytes, maximum, inputMax] = process.argv.slice(1);
const lib = fs.readFileSync('jimp-browser.mjs');
if (lib.length !== Number(bytes) || createHash('sha256').update(lib).digest('hex') !== pin)
  throw Error('invalid image decoder');
const module = new SourceTextModule(lib.toString('utf8'));
await module.link(() => {throw Error('external imports not allowed');});
await module.evaluate();
const input = fs.readFileSync('input.bin');
if (!input.length || input.length > Number(inputMax)) throw Error('input budget');
const {bitmap: {width, height, data}} = await module.namespace.Jimp.fromBuffer(
  input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength),
  {'image/jpeg': {maxResolutionInMP: Number(maximum) / 1e6, maxMemoryUsageInMB: 64}});
if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1 ||
    width * height > Number(maximum) || data.length !== width * height * 4) throw Error('pixel budget');
fs.writeFileSync('pixels.bin', data, {flag: 'wx'});
fs.writeFileSync('shape.json', JSON.stringify({width, height}), {flag: 'wx'});
"""


def validate_image_input(data, suffix):
    if type(data) is not bytes or not 1 <= len(data) <= IMAGE_INPUT_MAX_BYTES or suffix not in IMAGE_SUFFIXES:
        raise FileObservationError("invalid_image_pdf_input")
    if suffix != ".png":
        if not data.startswith(b"\xff\xd8\xff"):
            raise FileObservationError("image_format_mismatch")
        return None
    if (len(data) < 45 or not data.startswith(PNG)
            or data[8:16] != b"\x00\x00\x00\x0dIHDR"):
        raise FileObservationError("image_format_mismatch")
    width, height = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    if min(width, height) < 1 or width * height > IMAGE_PDF_MAX_PIXELS:
        raise FileObservationError("image_pdf_pixel_budget_exceeded")
    offset = 8
    for _ in range(4096):
        if offset + 12 > len(data):
            break
        length = int.from_bytes(data[offset:offset + 4])
        kind = data[offset + 4:offset + 8]
        offset += length + 12
        if offset > len(data) or kind in (b"acTL", b"fcTL", b"fdAT", b"eXIf"):
            break
        if kind == b"IEND":
            if length == 0 and offset == len(data):
                return width, height
            break
    raise FileObservationError("unsupported_image_pdf_input")


def convert_image_pdf(lab, data, suffix):
    return convert_verified_image(
        lab / "bin/node.exe", lab / "assets", lab / "assets/jimp-browser.mjs", data, suffix,
        profile="Jarvis.Readers.Fixture", approved=lab / "approved",
    )


def convert_verified_image(node, assets, library_path, data, suffix, *, profile, approved):
    dimensions = validate_image_input(data, suffix)
    library = read_selected_bytes(observe_read_candidate(library_path),
                                  byte_budget=JIMP_BYTES)
    if len(library) != JIMP_BYTES or digest(library) != JIMP_SHA256:
        raise FileObservationError("unverified_image_decoder")
    with staging_directory(profile, approved) as root:
        source, bundle = root / "input.bin", root / "jimp-browser.mjs"
        pixels, shape = root / "pixels.bin", root / "shape.json"
        source.write_bytes(data)
        bundle.write_bytes(library)
        flags = ("--permission", "--experimental-vm-modules",
                 *(f"--allow-fs-read={p}" for p in (source, bundle)),
                 *(f"--allow-fs-write={p}" for p in (pixels, shape)),
                 "--input-type=module", "-e", DECODE, "--", JIMP_SHA256, str(JIMP_BYTES),
                 str(IMAGE_PDF_MAX_PIXELS), str(IMAGE_INPUT_MAX_BYTES))
        if run_job(node, flags, cwd=root, memory_bytes=192 * 1024 * 1024,
                   timeout_ms=7500, fresh_environment=True, appcontainer_profile=profile) != 0:
            raise FileObservationError("image_pdf_conversion_failed")
        info = json.loads(read_selected_bytes(observe_read_candidate(shape), byte_budget=128))
        if type(info) is not dict or set(info) != {"width", "height"}:
            raise FileObservationError("invalid_decoded_image")
        width, height = info["width"], info["height"]
        if (type(width) is not int or type(height) is not int or min(width, height) < 1
                or width * height > IMAGE_PDF_MAX_PIXELS or (dimensions and dimensions != (width, height))):
            raise FileObservationError("invalid_decoded_image")
        rgba = read_selected_bytes(observe_read_candidate(pixels), byte_budget=4 * width * height)
    result = image_pdf_from_rgba(data, width, height, rgba)
    if verified_pdf_page_count(node, assets, result.pdf, profile=profile, approved=approved) != 1:
        raise FileObservationError("image_pdf_reopen_mismatch")
    return result
