# 15 — isolated document candidate acceptance

This is not the product dependency lock. No package is installed automatically.
The nine wheel versions and hashes in requirements-win314.txt are taken from
the corresponding versioned PyPI release file pages (2026-12-15). Native wheels
target standard Windows CPython 3.14 x64; do not use free-threaded or ARM builds.
Hash matching is integrity checking, not proof of security. Review distribution
licenses, notices, native DLLs, and advisories before promoting to the real lock.

## Explicit developer test (Windows)

From the repo root, in PowerShell, with approved CPython 3.14 already installed:
```powershell
$root = Join-Path ([System.IO.Path]::GetTempPath()) ("jarvis-doc-probe-" + [guid]::NewGuid())
py -3.14 -m venv $root
if ($LASTEXITCODE -ne 0) { throw "venv failed" }
$python = Join-Path $root "Scripts\python.exe"
& $python -m pip install --require-hashes --only-binary=:all: -r scripts/document_preparation/requirements-win314.txt
if ($LASTEXITCODE -ne 0) { throw "candidate dependency resolution failed" }
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw "candidate dependency check failed" }
$oldPythonPath = $env:PYTHONPATH
try {
  $env:PYTHONPATH = (Resolve-Path src).Path
  & $python -m unittest discover -s scripts/document_preparation -p "test_*.py" -v
  if ($LASTEXITCODE -ne 0) { throw "candidate tests failed" }
} finally {
  $env:PYTHONPATH = $oldPythonPath
}
```
Keep the environment path for debugging or remove it yourself after review.
No global Python or repo lock is modified. Missing wheels, mismatches, missing
dependencies and failures are hard failures, not accepted skips.
The fixture suite includes the sparse/duplicate worksheet coordinate guard and exercises actual PDF/DOCX/XLSX reading, DOCX run style and
package retention, CSV-to-XLSX text conversion and PDF rasterization.
Capture exact HEAD, interpreter version, wheel list, complete test counts and
exit status. Tesseract engine and language data are separate native candidates;
record their hashes, license notices and real Turkish OCR measurements.
A passing fixture suite is not Windows user acceptance or parser confinement.

## Mandatory integration boundaries

- No runtime registry or second task engine in this draft.
- Only Core may authorize an observed selection and publish a result.
- Existing Scheduler reserves physical file/folder resources and retains lease
  until the actual worker exits. Unknown native effect stays uncertain; no retry.
- Native parser/renderer/OCR worker needs OS process isolation, time/memory/output
  budgets, restricted file access and no network; a child timeout alone does
  not establish these guarantees.
- Exact-head Windows acceptance plus actual user PC evidence remain required.

For a synthetic PDF scan, the existing OCR probe also accepts `--pdf <absolute path> --page 1 --dpi 144 --pixels 2000000 --png-bytes 2000000` instead of the image/width/height arguments. It reports the source and raster SHA-256, OCR engine and language data SHA-256, word count and normalized exact text match. The direct child timeout is not process-tree containment; only developer-created fixtures may be used before the production isolation boundary is accepted.

Windows OCR probe additionally requires an explicit `--memory-bytes` resource budget; it creates the native OCR process suspended and assigns it to a one-process Job Object before resume. The separate `test_windows_job_probe.py` exercises actual exit, timeout and child launch denial on Windows. This is resource containment only; no network denial, restricted token or filesystem confinement. Do not use on untrusted real documents. The earlier in-parent PDF rendering limitation is superseded by the separate Windows raster child described below.

The developer-only `probe_codec.py` invokes the existing structured codec in a separate process with explicit input/output/expanded/value/character/page/time/memory budgets. On Windows it uses the same one-process Job Object as the OCR probe. Only synthetic fixtures are supported until the OS network and filesystem access boundary is validated. Child output is checked for source digest, duplicate keys/coordinates, types and budgets; no extracted content is printed. The Linux branch is not resource containment.

### AppContainer negative-control experiment (explicit Windows setup)

The optional AppContainer branch of the existing Job Object probe accepts a developer-provisioned profile name. It requests zero capabilities and verifies the actual suspended token's AppContainer flag, SID and capability count before resuming; it uses a minimal environment and no inherited handles. Launch failure is not downgraded. Do not create or grant permissions to user directories from this script.

Run `probe_appcontainer.py` with `--profile <dedicated profile>`, `--python <approved absolute python.exe>`, `--approved-root <synthetic fixture root with inherited AppContainer access>`, `--private-root <disjoint synthetic fixture root without AppContainer access>`, `--memory-bytes <measured budget>`, and `--timeout-ms <budget>`. The approved Python runtime must be readable/executable by the profile. The script creates only temporary synthetic fixtures and a local listening socket; all five output booleans must be true, including explicit access-denied rather than a timeout. No profile/ACL/firewall changes are performed. No loopback exemptions. This is not an Internet/network-wide test or arbitrary document security proof. Actual Windows execution, package-specific rights and codec/renderer/OCR integration are still required.

The structured codec and synthetic PNG OCR probes now accept `--appcontainer-profile <profile>` together with `--approved-root <provisioned root>`. Both options are required together and Windows-only; there is no fallback when an explicit isolation request fails. The shared staging helper checks all path components and creates a new inherited-permission child directory, never granting new rights. The approved runtime, scripts, dependencies and OCR language files require explicit read/execute permissions. Windows PDF OCR uses the same explicitly configured child launch for the renderer and then for Tesseract; failure is not downgraded. Portable staging tests are not Windows security acceptance.

The raster child returns a PNG and bounded metadata for the selected source SHA-256, page, dimensions and raster SHA-256. Parent checks those identities, byte and pixel limits and PNG header without loading a native image decoder. Full PNG verification remains inside the raster child. Timeout and memory budget apply per sequential child, not to the combined probe. Real Windows codec/raster/OCR and AppContainer acceptance is still mandatory; Linux path is synthetic-only.
