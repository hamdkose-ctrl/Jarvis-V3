# 15 — isolated document candidate acceptance

This is not the product dependency lock. No package is installed automatically.
The nine wheel versions and hashes in requirements-win314.txt are taken from
the corresponding versioned PyPI release file pages (2026-12-15). Native wheels
target standard Windows CPython 3.14 x64; do not use free-threaded or ARM builds.
Hash matching is integrity checking, not proof of security. Review distribution
licenses, notices, native DLLs, and advisories before promoting to the real lock.

## Explicit developer test (Windows)

From the repo root, in PowerShell, with approved CPython 3.14 x64 already installed:
```powershell
$python = (py -3.14 scripts/document_preparation/prepare_windows_codec.py | Select-Object -Last 1)
if ($LASTEXITCODE -ne 0 -or -not $python) { throw "candidate dependency setup failed" }
$oldPythonPath = $env:PYTHONPATH
try {
  $env:PYTHONPATH = (Resolve-Path src).Path
  & $python -m unittest discover -s scripts/document_preparation -p "test_*.py" -v
  if ($LASTEXITCODE -ne 0) { throw "candidate tests failed" }
} finally {
  $env:PYTHONPATH = $oldPythonPath
}
```
Use the private native executable returned by the setup script. Under the one-process
Windows Job Object, a standard virtual-environment launcher returned code 101;
the base interpreter succeeded with the same command and limits. The dedicated
runtime copies the native interpreter and standard library to a new temporary
directory, excludes existing site packages, and installs the nine locked wheels
there only. The Job Object is unchanged.

Keep the environment path for debugging or remove it yourself after review.
No global Python or repo lock is modified. Missing wheels, mismatches, missing
dependencies and failures are hard failures, not accepted skips.
The fixture suite includes the sparse/duplicate worksheet coordinate guard and exercises actual PDF/DOCX/XLSX reading, CSV-to-XLSX text conversion and PDF rasterization. Separate
process tests check PDF page/raster, DOCX block/table and XLSX sheet/cell/formula
in the real one-process Job Object, plus corrupt input and input budget refusal.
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

### Turkish OCR fixture benchmark (2026-12-18)

Run the developer benchmark with the private native Windows Python and explicit
paths to the trusted engine, model-only language directory and fixture fonts:

```powershell
& $python -I scripts/document_preparation/measure_ocr_fixtures.py --engine <tesseract.exe> --language <tessdata> --fonts <Windows Fonts>
```

The Windows candidate came from the
[UB Mannheim distribution](https://tesseract-ocr.github.io/tessdoc/Installation.html)
listed by WinGet as 5.4.0.20240606. The package SHA-256 was verified against
its manifest; binaries were extracted without running the installer.

- Distribution SHA-256: `c885fff6998e0608ba4bb8ab51436e1c6775c2bafc2559a19b423e18678b60c9`
- OCR executable SHA-256: `babb405f4366b480d02cd8ff2bac8d497170f6c1711ce6f3d5d8bf0fb7fa6ed9`
- [Pinned tessdata_fast revision](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd):
  Turkish SHA-256 `7393381111e1152420fc4092cb44eef4237580d21b92bf30d7d221aad192c6b7`,
  English SHA-256 `7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2`.

Both the Windows Job Object and the explicitly provisioned AppContainer
passed 7/7 synthetic exact-text cases: six PNG variants and page two of an
image-only two-page PDF. In this run, the AppContainer PNG cases took
0.187–0.478 seconds and the PDF page took 0.542 seconds including raster.
These are fixture measurements, not general Turkish OCR accuracy or benchmark
results for other machines. The temporary AppContainer profile was deleted.
The candidate is not the production dependency, and the network gate is
still unaccepted. No automatic language/engine download is added to Jarvis.

### AppContainer negative-control experiment (explicit Windows setup)


#### Stage 15.2 release-evidence handoff

Use a disposable Windows test host with **existing** diagnostic access. If
the scoped Security query is not available, stop before creating any profile
or running the network fixture. Do not enable audits, add exemptions, change
firewall policy, or use a user or employer PC as a substitute. Use generated
files and a disposable listener on loopback only.

1. Freeze the candidate commit and verify the existing signed executable and
   parser assets. Record the commit, Windows build and verifier versions.
2. The Python negative-control script below checks the mechanism only. For
   release evidence, run the **actual proposed reader executable and launch
   path**. Verify the suspended token's AppContainer SID and zero capabilities
   before resume. Keep the real reader's read/write/time limits in place.
3. Use the same executable and one synthetic listener for the OS-only
   contrast; an unrestricted control must connect before and after the
   contained attempt. Do not use a guest-language permission error to assert
   a Windows denial. Do not send any real documents or open a network service
   outside loopback.
4. Match the Windows denial to the probe PID, executable, TCP direction,
   destination and short time interval. Inspect
   [Filter Origin](https://learn.microsoft.com/en-us/windows/security/operating-system-security/network-security/windows-firewall/filter-origin-documentation#appcontainer-loopback)
   to distinguish the AppContainer loopback filter from an unrelated rule.
   The development probe's five booleans alone do **not** establish the
   filter origin or prove the released executable used the same protection.
   Keep only the redacted conclusion, relevant record ID and match outcome.
5. A timeout, unavailable log, unmatched filter origin or failed baseline
   keeps the release gate closed. Even after a confirmed block, complete
   the normal Jarvis document flow and separate CI acceptance before release.


Optional `--audit-security-log` is read-only. It tries to correlate an already
recorded [Windows Security event 5157](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-5157)
with the exact child PID, mapped native image path, outbound TCP loopback
endpoint, and short UTC run window. It prints only the result and matched
record IDs, not event bodies. Even a correlated event does not promote a
timeout to denial: the probe does not verify Filter Origin. A timeout, missing event, unreadable log, or
failed baseline does not establish denial. This option does not elevate or
enable auditing. On the test PC, the normal desktop session could not read
Security or enumerate WFP network events.

The 2026-12-18 temporary-profile probe reproduced launch error 203 without
explicit application-data variables. Pointing APPDATA and LOCALAPPDATA at
the same disposable staging directory enabled launch without inheriting the
parent environment. The approved read, denied private read/write, and
secret-environment controls passed. The loopback denial control did not
pass, so network confinement and production use remain unaccepted.
A reachable same-host control and active listener distinguish a timeout from
an explicit access denial. IPv4/IPv6 loopback and a local interface listener
all received the control packet outside AppContainer and none under
AppContainer; all three isolated attempts timed out. This does not prove
general or Internet-wide confinement, and the acceptance gate remains closed.

With the package explicitly readable in a disposable fixture, real PDF text
and raster, DOCX, and XLSX ran inside the zero-capability AppContainer and
one-process Job Object. The child opens only its named staging input relative
to a held working-directory handle; it does not need read access to ancestor
directories. The parent still verifies the original selection and source hash
and refuses malformed or oversized child results.

The developer preview uses one deterministic application bundle from the fixed four reader sources, for both ordinary and explicitly contained runs. The expected digest is pinned in the launcher; it is verified again in the child before the application code is loaded. The per-file read scope includes only the bundle, selected synthetic input, associated WASM module, and optional PDF query; the only permitted write is the bounded receipt. This avoids separate on-disk CommonJS resolution inside AppContainer without widening permissions. This developer path cannot enable normal Jarvis reading.

The synthetic Node preview and PDF search accept explicit `appcontainer_profile` and `approved_root` together. Both use the same existing executable, permission switches, staging rules and suspended-token Job Object launcher. An incomplete configuration or launch failure stops; it never retries without Windows isolation. Do not enable this in normal Jarvis or combine it with the separate OCR callback. This is the exact document path for a future pre-provisioned disposable host run, not a successful protected launch or proof of OS network denial.

The optional AppContainer branch of the existing Job Object probe accepts a developer-provisioned profile name. It requests zero capabilities and verifies the actual suspended token's AppContainer flag, SID and capability count before resuming; it uses a minimal environment and no inherited handles. Launch failure is not downgraded. Do not create or grant permissions to user directories from this script.

Run `probe_appcontainer.py` with `--profile <dedicated profile>`, `--python <approved absolute python.exe>`, `--approved-root <synthetic fixture root with inherited AppContainer access>`, `--private-root <disjoint synthetic fixture root without AppContainer access>`, `--memory-bytes <measured budget>`, and `--timeout-ms <budget>`. The approved Python runtime must be readable/executable by the profile. The script creates only temporary synthetic fixtures and a local listening socket; all five check booleans must be true, including explicit access-denied rather than a timeout. The nested loopback diagnostic reports the control connection and the observed error separately. No profile/ACL/firewall changes are performed. No loopback exemptions. This is not an Internet/network-wide test or arbitrary document security proof. Actual Windows execution, package-specific rights and codec/renderer/OCR integration are still required.

The structured codec and synthetic PNG OCR probes now accept `--appcontainer-profile <profile>` together with `--approved-root <provisioned root>`. Both options are required together and Windows-only; there is no fallback when an explicit isolation request fails. The shared staging helper checks all path components and creates a new inherited-permission child directory, never granting new rights. The approved runtime, scripts, dependencies and OCR language files require explicit read/execute permissions. Windows PDF OCR uses the same explicitly configured child launch for the renderer and then for Tesseract; failure is not downgraded. Portable staging tests are not Windows security acceptance.

The raster child returns a PNG and bounded metadata for the selected source SHA-256, page, dimensions and raster SHA-256. Parent checks those identities, byte and pixel limits and PNG header without loading a native image decoder. Full PNG verification remains inside the raster child. Timeout and memory budget apply per sequential child, not to the combined probe. Real Windows codec/raster/OCR and AppContainer acceptance is still mandatory; Linux path is synthetic-only.

## Offline PDF and XLSX reader staging (developer-only)

Obtain the exact release archives for `@hyzyla/pdfium@3.0.1` and `@coloop-ai/xlsx-wasm@0.2.0` separately. This step never contacts npm, installs a package, or executes package scripts:

```powershell
python scripts/document_preparation/prepare_wasm_readers.py --pdf-archive pdfium-3.0.1.tgz --xlsx-archive xlsx-wasm-0.2.0.tgz --output <new-directory>
```

The output must not exist. Use a private developer staging directory. The manifest appears last; discard an incomplete staging directory rather than using its contents. The script verifies the archive and binary digests and keeps each release's license and third-party notices. The manifest is not runtime trust or isolation evidence. This preparation does not enable Jarvis preview or install a system dependency.

The developer-only `wasm_preview_session.synthetic_preview` can provide the prepared
assets to an existing `DesktopSession` for **generated fixtures**. It takes the
approved local Node executable, prepared asset directory, and explicit page,
sheet, and range. It uses the same Windows Job Object, a fresh minimal environment,
and a source- and location-checked response. That does not establish network or OS
filesystem denial for the Node host. The default Jarvis launch does not use it.

The synthetic Node host requires Node 26.7+ and starts with the [Node permission
model](https://nodejs.org/api/permissions.html), exact file paths, and no network
grant. This is defense in depth for trusted host code, not an OS sandbox. To run
the loopback and out-of-scope file regression, provide the exact Windows
`node.exe` path in `JARVIS_FIXTURE_NODE` while running the developer tests.

### Word reader distribution gate (developer fixtures only)

The exact npm archive for docx-wasm 0.4.23-rc1 declares MIT, but the archive
contains no standalone license or third-party notice file. Do not add it to
the redistributable bundle on the strength of registry metadata alone.

The [npm version record](https://registry.npmjs.org/docx-wasm/0.4.23-rc1)
reports gitHead fe715cf47d3a3d224586990a0cbf209782ca0737. That
[public source revision](https://github.com/bokuweb/docx-rs/tree/fe715cf47d3a3d224586990a0cbf209782ca0737)
contains the [MIT license](https://github.com/bokuweb/docx-rs/blob/fe715cf47d3a3d224586990a0cbf209782ca0737/LICENSE)
and Cargo.lock. The lock pins git dependencies
[emf-core 0.0.10](https://github.com/mythrnr/emf-rs/blob/bacb9029f95cebe4fdf08050cf200b6842630b54/LICENSE)
and [wmf-core 0.0.25](https://github.com/mythrnr/wmf-rs/blob/e2c8cde9525d32a725e0ff937f73bdd581702cb2/LICENSE)
(tags, not Rust crate versions), both with MIT license files at those commits.

The source checkout still labels its npm package 0.4.23-rc0. npm gitHead
is a publisher metadata link, not verified build provenance. Cargo.lock
also contains test and platform-specific dependencies; it is not a list of
what the shipped WASM includes. Before distribution, prefer a pinned source
build with a WASM-target dependency ledger, corresponding license texts,
binary digest and repeatable Windows fixture results. No toolchain was
installed for this review. The current Word binary stays developer-only.

### Source-built Word candidate (19 December, developer-only)

The public source revision above built with Rust/Cargo 1.88.0 and wasm-bindgen
0.2.126. The exact Cargo.lock SHA-256 was
f9d55280135a0d35753a3d5fea7e4f22f84d6a5546f355242831be0cee1e5708.
From the pinned checkout, the developer steps were:

```sh
cargo build --locked --release -p docx-wasm --target wasm32-unknown-unknown
wasm-bindgen --target bundler --out-dir out target/wasm32-unknown-unknown/release/docx_wasm.wasm
cargo tree --locked --offline -p docx-wasm --target wasm32-unknown-unknown -e normal,no-proc-macro
```

A second clean target directory built with Cargo --offline. Both outputs
matched byte-for-byte, SHA-256
ba9ed4ac3fcb40c7d92d4226f3a3ca0f363c298b8da555c9f6d040f59321a169.
This is our own candidate, not a match claim for the npm artifact; wasm-opt was
not used. The runtime dependency graph had 61 entries. The candidate test
archive included 137 hashed notice files (including Rust standard library
notices). The ts-rs crate lacked a root license in its crate archive; its MIT
text was retrieved at the crate's recorded upstream revision. The inventory
is based on the resolved runtime graph, not a linked-symbol or legal audit.

The candidate retained the exact six host imports. The actual existing Windows
developer Word test passed 2/2 with a test-process-only digest substitution;
paragraph/cell locations and corrupt and replaced input rejection held. No
production pin, normal launcher, OS permission, or GitHub release was changed.
OS-level file/network confinement and ordinary Windows acceptance remain open.

### Selected PDF search (developer fixtures only)

Use the pinned local PDFium WASM assets and the same restricted Windows child.
The fixture search accepts one selected PDF up to 2 MiB and 64 pages. It searches
one literal phrase within searchable lines, shows up to 12 matching pages with
one original excerpt per page, and reports skipped pages and excess matches.
Textless or over-budget pages are not searched; no OCR, model call or folder
scan is performed. In an explicit synthetic-fixture desktop session the
existing selected-file Worker route also exposes a PDF text-search button.
The normal Jarvis launcher does not enable the reader or this button. Do not interpret a
partial no-match as absence. This is not production security or UI acceptance.

The Windows fixture test is test_pdf_search.py, run with the existing
JARVIS_FIXTURE_NODE and JARVIS_FIXTURE_ASSETS variables and test dependencies.

### Slim Sandbox package notice inventory (20 December, developer-only)

For the 615-file package accepted with the local integrity gate:

| Component | Exact binary evidence | Notice evidence |
| --- | --- | --- |
| PDFium WASM 3.0.1 | SHA-256 matches the prepared PDF manifest | The two files from the exact package, `pdf-LICENSE.txt` and `pdf-NOTICES.txt`, were copied byte-for-byte to private staging. |
| XLSX WASM 0.2.0 | SHA-256 matches the prepared XLSX manifest | The two files from the exact package, `xlsx-LICENSE.txt` and `xlsx-NOTICES.txt`, were copied byte-for-byte to private staging. |
| Node 26.13.1 x64 | The executable in the [official Windows archive](https://nodejs.org/dist/v26.13.1/node-v26.13.1-win-x64.zip) matches the fixture executable and [upstream checksums](https://nodejs.org/dist/v26.13.1/SHASUMS256.txt). | `LICENSE` extracted from that verified release archive, not from the development branch. |
| CPython 3.14.11 | `python.exe`, `python3.dll` and `python314.dll` match the local distribution used for staging. | Its installed `LICENSE.txt` copied as staged evidence; [upstream license](https://github.com/python/cpython/blob/v3.14.11/LICENSE). Not a complete audit of every bundled DLL. |
| DOCX WASM | Fixture SHA-256 starts `9eef2299`; the audited source-built binary starts `ba9ed4ac`. | The 137 candidate notices belong to the source-built binary, not the current fixture. Do not reuse them for the npm binary. |
| Microsoft runtime DLLs | `vcruntime140.dll` and `vcruntime140_1.dll` are present in the slim folder. | Distribution terms still need review for the chosen packaging method; see [Microsoft Visual C++ redistribution](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files/). |

The six matched files are staged alongside a SHA-256 inventory, not inside the
verified fixture. The running package, runtime pins, default launch, and Windows
settings are unchanged. This is not a complete release notice set. The source-built Word candidate passed the real offline Sandbox desktop test
from an isolated copy with only that binary and its package-local pin replaced.
All 137 candidate notices matched their manifest. The ordinary fixture pin is
unchanged. Reconcile the remaining bundled runtime notices before release.

### Installer-free official Python candidate (20 December)

The [official Python 3.14.11 x64 embeddable archive](https://www.python.org/downloads/release/python-31411/)
was verified against the published checksum. It contains the two required runtime
DLLs, the standard-library ZIP, and its own license. Preserve the upstream bytes
and license, with the sole configuration exception of adding these trusted guest
locations to `python314._pth` without enabling site initialization:

```text
python314.zip
.
C:\JarvisLab\src
C:\JarvisLab\scripts\document_preparation
```

Prepare on the host without executing anything from the archive:

```powershell
python scripts/document_preparation/prepare_sandbox_python.py --archive <official-zip> --output <fresh-package-py-directory>
```

The destination must not exist. An interrupted staging directory is not a finished package.

Use only a fresh developer package and pass the separately expected package
digest through the existing exact-file verification gate. The resulting package
passed the real network-off Sandbox user-interface fixture, with no standalone
VC++ installer or host install. This is not a redistribution approval and does
not enable the normal launcher.

### Separate installed-host bridge candidate

The Windows Sandbox session still starts only for the first supported document.
Assemble the host-side code separately from the guest reader bundle, from the
same reviewed full Git revision:

```powershell
py -3.14 scripts/document_preparation/prepare_document_bundle.py --host-bridge --repo . --revision <full-sha> --destination <new-zip>
```

The archive contains only the ten host bridge files needed by the installed
application, not tests, tools used to build the guest archive, or the guest
payload. A repeat build of the same revision produces the same ZIP bytes. The
command prints the ZIP fingerprint and does not install it or turn on the
normal document path. This is developer preparation, not release authorization.

For the guest archive, also give the builder `--word <source-built-word-candidate.zip>`
along with the pinned base, wheelhouse, and OCR inputs. The Word archive is
verified as a whole and includes the exact source-built reader and its notices.
The package does not use Docling or NumPy to read DOCX.


For the isolated image export, stage the verified Jimp 2.3.0 npm artifact's
`package/dist/browser/index.js` as `jimp-browser.mjs` and `package/LICENSE` as
`jimp-LICENSE.txt` alongside the verified wheelhouse files. The bundle builder
checks both digests against `ready_document_components.json`. Jarvis does not
download or install the library. The guest decodes bounded PNG/JPEG using the
fixed browser bundle, emits a single image-only PDF, and reopens it in the
existing isolated PDF reader. Animated PNG and PNG with EXIF are not accepted.


### Editable PDF exports

Stage docx.js 9.18.0's official npm `package/dist/index.umd.cjs` as
`docx-writer.umd.cjs` and its `package/LICENSE` as `docx-writer-LICENSE.txt`
alongside the verified wheelhouse files. The builder checks the pinned hashes.
The existing bounded PDFium WASM reader returns source-bound glyph and line
positions; OpenPyXL writes the explicitly requested ruled table and docx.js
reconstructs paragraphs and ruled tables in editable order. The guest checks
the generated document by reopening it. Encrypted PDFs, ambiguous or broken
grids, merged/multiline cells, unsupported geometry, rotation, unreadable text,
and text alongside a table are refused rather than estimated.

### Optional Office PDF conversion

For devices without Windows Sandbox, pass `--office-wasm <verified-engine-directory>`
alongside `--installed-bundle --guest <guest> --xlsx-release <release>` and the
existing repo, revision and destination arguments. The input is the local,
unaltered six-file engine listed in `office_pdf_component.WASM_OFFICE_ASSETS`,
with its original relative paths and Brotli encoded `soffice.data` and
`soffice.wasm` bytes. The builder places only those exact files under
`office-wasm/`; it does not download components or fetch updates at runtime.
The normal installer verifies them again. An invalid opt-in engine stops
assembly without publishing the output directory; omitting it preserves the
other document capabilities and leaves the browser Office-to-PDF options off.

The engine is ZetaOffice/LibreOffice WASM with ZetaJS, from the upstream
[ZetaJS project and source references](https://github.com/allotropia/zetajs).
Use only an approved engine snapshot that matches the project pins. This
developer assembly procedure does not grant rights to redistribute the engine;
include applicable source and notices before any public distribution. Machine-
installed Chrome was verified on the Windows 10 pilot; Edge is not part of the
device acceptance.

The remainder of this section describes the existing Windows Sandbox route.

The explicit installer stages the verified bridge and guest into
`documents-<package-id>` inside the selected Jarvis profile. The application
derives the slot ID from its fixed bridge and guest pins; the old `documents`
folder is left intact. A missing current slot may use the old reader only if
it matches the current pins; a damaged current slot does not trigger a
reader fallback.

The optional `writer-engine.zip` lives in the current slot. If absent there,
the previously staged `documents/writer-engine.zip` can still be used. In
either location the archive and local runtime files must match their pins.
A mismatched current archive does not trigger an Office fallback.
A missing or mismatched Office archive does not disable the other readers.
The developer runner can also take `office_archive=Path(...)` explicitly.

The separate verified LibreOffice fixture is not
included in the reader bundle. With no archive, Word/Excel PDF options stay
off. Nothing downloads or installs automatically. The runner verifies and
copies the pinned 26.8.3 archive and the expected local Microsoft runtime into
a private read-only mapping. The same network-disabled guest extracts it only
on its first Office conversion and reuses it until that guest closes.

The trial supports DOCX and XLSX only. Its Office preflight rejects external
relationships and active/embedded packages; unknown or mismatched components
are refused. No normal profile is provisioned automatically; this procedure
does not authorize redistributing the engine or runtime.
