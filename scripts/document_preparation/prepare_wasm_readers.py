"""Developer-only offline staging. No runtime activation, network, or npm execution."""

import argparse
import base64
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import tarfile


class AssetError(ValueError):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    version: str
    archive_size: int
    archive_sha512: str
    wasm_sha256: str
    wasm_member: str
    license_member: str
    notices_member: str


ASSETS = {
    "pdf": Asset("@hyzyla/pdfium", "3.0.1", 5889161,
                 "/SyNGvZh/XVIKRrKtLpAzowo8nLKWXRz3bQ2yJxoHrYsvhkIuW1q2MlmvMqekMtfy7+eAHp5gOHlp2xwGj9niQ==",
                 "beeaf5bbff216d555fecec7cd486072838c4632a2272d31b52ef1fd05008fe7c",
                 "package/dist/pdfium.wasm", "package/LICENSE.md", "package/THIRD_PARTY_NOTICES.md"),
    "xlsx": Asset("@coloop-ai/xlsx-wasm", "0.2.0", 1240780,
                  "R/JaUpkOrdDyKl6BsPHRERvzQCbgHTpdGc67GQAnPNH9APJCUCxp1Nw3+zdISI9MQbitqnYp+Fo1i6Mt9C0BAQ==",
                  "e0ba69748ce97ff694ef6053ecdc26b8e9bae20a944176a15526dc6f5c3558dc",
                  "package/xlsx.wasm", "package/LICENSE", "package/THIRD-PARTY-NOTICES.md"),
}


def _verified_members(path, spec):
    with Path(path).open("rb") as source:
        raw = source.read(spec.archive_size + 1)
    if (len(raw) != spec.archive_size
            or base64.b64encode(hashlib.sha512(raw).digest()).decode() != spec.archive_sha512):
        raise AssetError("archive does not match the pinned release")
    limits = {spec.wasm_member: 8 * 1024 * 1024,
              spec.license_member: 256 * 1024, spec.notices_member: 256 * 1024}
    members = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r|gz") as archive:
        for member in archive:
            if member.name not in limits:
                continue
            if (member.name in members or not member.isfile()
                    or not 1 <= member.size <= limits[member.name]):
                raise AssetError("unexpected archive member")
            with archive.extractfile(member) as stream:
                data = stream.read(member.size)
            if len(data) != member.size:
                raise AssetError("incomplete archive member")
            members[member.name] = data
    if members.keys() != limits.keys():
        raise AssetError("incomplete pinned package")
    wasm = members[spec.wasm_member]
    if (not wasm.startswith(b"\x00asm\x01\x00\x00\x00")
            or hashlib.sha256(wasm).hexdigest() != spec.wasm_sha256):
        raise AssetError("module does not match the pinned binary")
    return wasm, members[spec.license_member], members[spec.notices_member]


def prepare(archives, destination):
    """Verify both archives before creating a new destination. Manifest is written last."""
    if archives.keys() != ASSETS.keys():
        raise AssetError("both pinned archives are required")
    root = Path(destination)
    modules = {kind: _verified_members(archives[kind], spec) for kind, spec in ASSETS.items()}
    root.mkdir(exist_ok=False)
    manifest = {}
    for kind, (wasm, license_text, notices) in modules.items():
        spec = ASSETS[kind]
        for name, data in ((f"{kind}.wasm", wasm), (f"{kind}-LICENSE.txt", license_text),
                           (f"{kind}-NOTICES.txt", notices)):
            with (root / name).open("xb") as output:
                output.write(data)
        manifest[kind] = {"package": spec.name, "version": spec.version, "sha256": spec.wasm_sha256}
    with (root / "manifest.json").open("x", encoding="utf-8", newline="\n") as output:
        json.dump(manifest, output, indent=2, sort_keys=True)
        output.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf-archive", required=True, type=Path)
    parser.add_argument("--xlsx-archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        prepare({"pdf": args.pdf_archive, "xlsx": args.xlsx_archive}, args.output)
    except (AssetError, OSError, tarfile.TarError) as error:
        parser.exit(1, f"Reader preparation failed: {error}\n")
