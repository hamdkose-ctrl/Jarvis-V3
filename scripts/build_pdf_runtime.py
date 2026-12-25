"""Build the existing PDF host offline for a fresh Windows x64 Jarvis staging tree."""

from argparse import ArgumentParser
from contextlib import closing
from hashlib import sha256, sha512
from io import BytesIO
from json import dumps
import os
from pathlib import Path
from subprocess import CalledProcessError, run
from tarfile import open as open_tar
from tempfile import TemporaryDirectory
from zipfile import ZipFile


# EmbedPDF/PDFium 2.15.1 npm archive and Microsoft.Web.WebView2 1.0.3405.78 NuGet package.
PDFIUM = "a831f88049064904f488cfb4ec7a66dcbcafa01ecf1056d6dd0ca4ebe2cf90460b2587c76a09073353b36250ead840ce849460bb291393374c393dffc36ef1e5"
WEBVIEW2 = "2e2d520e5ebc91775ff93317df2471b718b3361ba8465850eb37003fc43e921d8a2de0e743c84f232825cef2b5626cbea600131091e4bb28d67a94fb22b9975f"
SDK_DLLS = ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")


def verified_archive(path, expected, name):
    with path.open("rb") as source:
        data = source.read(16 << 20)
        if source.read(1) or sha512(data).hexdigest() != expected:
            raise ValueError(f"{name} archive hash mismatch")
    return BytesIO(data)


def read_pdfium(data):
    assets = {}
    with open_tar(fileobj=data, mode="r:gz") as package:
        for member, output in (
            ("package/dist/index.browser.js", "index.browser.js"),
            ("package/dist/pdfium.wasm", "pdfium.wasm"),
            ("package/LICENSE", "EmbedPDF-LICENSE.txt"),
            ("package/LICENSE.pdfium", "PDFium-LICENSE.txt"),
        ):
            info = package.getmember(member)
            if not info.isfile():
                raise ValueError(f"not a regular archive member: {member}")
            with closing(package.extractfile(info)) as source:
                assets[output] = source.read()
    return assets


def read_webview(data):
    with ZipFile(data) as package:
        assets = {name: package.read(f"lib/net462/{name}") for name in SDK_DLLS}
        assets["WebView2Loader.dll"] = package.read("build/native/x64/WebView2Loader.dll")
        assets.update({f"WebView2-{name}": package.read(name) for name in ("LICENSE.txt", "NOTICE.txt")})
    return assets


def compile_host(app, bundle):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = app / "PdfWebViewHost.cs"
    bridge = app / "pdf_webview_bridge.js"
    worker = app / "pdf_webview_worker.mjs"
    executable = bundle / "PdfWebViewHost.exe"
    run([str(compiler), "/nologo", "/target:exe", "/platform:x64", "/optimize+",
         f"/out:{executable}", "/reference:System.Web.Extensions.dll",
         *(f"/reference:{bundle / name}" for name in SDK_DLLS),
         f"/resource:{bridge},jarvis.pdf.bridge", f"/resource:{worker},jarvis.pdf.worker",
         str(source)], check=True)
    return executable


def build(pdfium, webview, app):
    app = app.resolve(strict=True)
    target = app / "pdf-webview-runtime"
    if target.exists() or target.is_symlink():
        raise ValueError("runtime destination already exists; use a fresh staging tree")
    assets = read_pdfium(verified_archive(pdfium, PDFIUM, "PDFium"))
    assets.update(read_webview(verified_archive(webview, WEBVIEW2, "WebView2")))
    if os.name != "nt":
        raise ValueError("Windows x64 build host required")
    with TemporaryDirectory(prefix=".build-pdf-", dir=app) as work:
        bundle = Path(work) / target.name
        bundle.mkdir()
        for name, contents in assets.items():
            (bundle / name).write_bytes(contents)
        executable = compile_host(app, bundle)
        runtime = (*(name for name in assets if not name.endswith(".txt")), executable.name)
        hashes = {name: sha256((bundle / name).read_bytes()).hexdigest() for name in runtime}
        (bundle / "hashes.json").write_text(dumps(hashes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        bundle.rename(target)
    return target


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("pdfium", type=Path, help="local EmbedPDF 2.15.1 .tgz")
    parser.add_argument("webview", type=Path, help="local Microsoft WebView2 SDK 1.0.3405.78 .nupkg")
    parser.add_argument("app", type=Path, help="fresh staging tree's src/jarvis directory")
    args = parser.parse_args()
    try:
        print(build(args.pdfium, args.webview, args.app))
    except (OSError, ValueError, CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
