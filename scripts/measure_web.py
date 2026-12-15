"""Opt-in real Chromium DOM experiment, isolated synthetic data only.

Requires an already installed Playwright and Chromium. No downloads, existing
profile, external site, YouTube service or user data. This measures the actual
production DOM expression, not Core/Worker, physical Windows or live research.
"""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
from time import perf_counter

from jarvis.web_research import _READ

HTML = """<!doctype html><meta charset="utf-8">
<base href="https://jarvis.invalid/"><title>Controlled</title>
<article hidden>Hidden decoy</article><main>
<p>Published 2026-12-14. Event 2026-12-10.</p>
<a href="/result">Sonuç</a>
<label>Şifre <input type="password" value="SYNTHETIC_SECRET"></label>
<a hidden href="/hidden">Hidden</a></main>"""


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


async def check(browser):
    started = perf_counter()
    context = await browser.new_context(service_workers="block", accept_downloads=False)
    try:
        page = await context.new_page()
        async def abort(route):
            await route.abort()
        await context.route("**/*", abort)
        await page.set_content(HTML)
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict), "missing DOM observation")
        require("Published" in observed["text"] and "Hidden decoy" not in observed["text"],
                "wrong main region")
        require(observed["links"] == [{"label": "Sonuç", "url": "https://jarvis.invalid/result"}],
                "wrong link inventory")
        require(observed["fields"][0]["kind"] == "password"
                and "SYNTHETIC_SECRET" not in str(observed), "form secret exposed")
        require(not observed["links_truncated"] and not observed["fields_truncated"],
                "unexpected incomplete inventory")
        await page.evaluate("""() => document.querySelector('main').insertAdjacentHTML(
            'beforeend', '<a href="https://user:secret@jarvis.invalid/">Bad</a>')""")
        observed = await page.evaluate(_READ)
        require(observed["links_truncated"] and len(observed["links"]) == 1,
                "invalid link not excluded")
        await page.evaluate("""() => document.body.insertAdjacentHTML(
            'beforeend', '<main>Other</main>')""")
        require(await page.evaluate(_READ) is None, "ambiguous region accepted")
        # D14-001/002/004/005: real DOM counterexamples, no external content.
        await page.set_content("""<main><p>Real report</p>
            <p style="opacity:0">INVISIBLE_EVIDENCE</p>
            <p aria-hidden="true">ARIA_HIDDEN</p><p inert>INERT_TEXT</p>
            <div style="content-visibility:hidden">HIDDEN_CONTENT</div>
            <label>Message<textarea>DEFAULT_DRAFT_SECRET</textarea></label>
            <label>Option<select><option>PRIVATE_OPTION</option></select></label>
            <div contenteditable="true">EDITABLE_SECRET</div>
            <svg width="100" height="50">
              <a href="https://jarvis.invalid/svg"><text x="5" y="20">SVG</text></a>
            </svg>
            <a href="https://jarvis.invalid/result">Result</a>
            <input type="search"></main>""")
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict), "SVG broke observation")
        require("Real report" in observed["text"], "visible report absent")
        for secret in ("INVISIBLE_EVIDENCE", "ARIA_HIDDEN", "INERT_TEXT",
                       "HIDDEN_CONTENT", "DEFAULT_DRAFT_SECRET", "PRIVATE_OPTION",
                       "EDITABLE_SECRET"):
            require(secret not in str(observed), "excluded content leaked")
        require({"label": "SVG", "url": "https://jarvis.invalid/svg"} in observed["links"],
                "SVG link absent")
        require({"label": "Result", "url": "https://jarvis.invalid/result"} in observed["links"],
                "valid link absent")
        require(not observed["links_truncated"] and observed["fields_truncated"],
                "unrelated form field invalidated link inventory")
        # D14-007–010: editable descendants, token boundaries and collapsed/clipped content.
        await page.set_content("""<main><p>Count: <span>1</span><span style="margin-left:20px">3</span></p>
            <p><span>2026-</span><span style="margin-left:20px">12-15</span></p>
            <div contenteditable="true"><span contenteditable="false">
              <a href="https://jarvis.invalid/EDIT_SECRET">EDIT_LABEL</a>
              <input aria-label="FIELD_SECRET"></span></div>
            <details><summary>Closed summary</summary><p>CLOSED_SECRET</p>
              <a href="https://jarvis.invalid/CLOSED_LINK">Closed link</a></details>
            <details open><summary>Open summary</summary><p>Open report</p></details>
            <p style="color:transparent">TRANSPARENT_SECRET</p>
            <p style="clip-path:inset(100%)">CLIPPED_SECRET</p>
            <div style="width:0;height:0;overflow:hidden"><p>OVERFLOW_SECRET</p></div>
            <button><span>Submit</span></button>
            <a href="https://jarvis.invalid/public">Public</a></main>""")
        observed = await page.evaluate(_READ)
        require("1 3" in observed["text"] and "2026- 12-15" in observed["text"],
                "separate tokens joined")
        require("Closed summary" in observed["text"] and "Open report" in observed["text"],
                "visible details lost")
        for secret in ("EDIT_SECRET", "EDIT_LABEL", "FIELD_SECRET", "CLOSED_SECRET",
                       "CLOSED_LINK", "TRANSPARENT_SECRET", "CLIPPED_SECRET", "OVERFLOW_SECRET"):
            require(secret not in str(observed), "excluded descendant leaked")
        require(observed["links"] == [{"label": "Public", "url": "https://jarvis.invalid/public"}],
                "wrong public link inventory")
        require(observed["fields"] == [{"label": "Submit", "kind": "button",
                                       "disabled": False, "read_only": False}],
                "visible button lost or private field returned")
        # D14-012–017: exercise the actual DOM collector, not a mocked response.
        await page.set_content("""<body><p>Public article</p>
            <div style="width:20px;overflow:hidden;white-space:nowrap">
              <span>PARTIALLY_CLIPPED_SECRET</span></div>
            <p style="background:white;color:white">SAME_COLOR_SECRET</p>
            <svg width="200" height="60">
              <text x="5" y="20" fill="transparent">SVG_SECRET</text>
              <text x="5" y="45" fill="black">Public SVG</text>
            </svg>
            <a href="https://jarvis.invalid/conflict" aria-label="Other">Visible</a>
            <a href="https://jarvis.invalid/good" aria-label="Good">Good</a>
            </body>""")
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict) and "Public article" in observed["text"],
                "body fallback failed")
        for secret in ("PARTIALLY_CLIPPED_SECRET", "SAME_COLOR_SECRET", "SVG_SECRET"):
            require(secret not in str(observed), "unpainted text leaked")
        require("Public SVG" in observed["text"], "visible SVG lost")
        require(observed["links"] == [{"label": "Good", "url": "https://jarvis.invalid/good"}]
                and observed["links_truncated"], "conflicting accessible label accepted")
        await page.set_content('<main><input type="search" aria-label="Search"></main>')
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict) and not observed["text"].strip()
                and observed["fields"] == [{"label": "Search", "kind": "search",
                                            "disabled": False, "read_only": False}],
                "form-only page lost")
        # D14-018–021: meaningful inline continuity and consistent labels/landmarks.
        await page.set_content("""<main><p>2026-<b>12</b>-15</p>
            <a href="https://jarvis.invalid/news">Haber<b>ler</b></a>
            <p><span>1</span><span style="margin-left:20px">3</span></p>
            <p><span>7</span><span hidden>0</span><span>8</span></p></main>""")
        observed = await page.evaluate(_READ)
        require("2026-12-15" in observed["text"] and observed["links"][0]["label"] == "Haberler",
                "continuous formatted text split")
        require("1 3" in observed["text"] and "7 8" in observed["text"],
                "separated or excluded text joined")
        await page.set_content('<main><div role="main"><p>Nested</p></div></main>')
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict) and "Nested" in observed["text"], "nested main rejected")
        await page.set_content('<article>First</article><article>Second</article>')
        observed = await page.evaluate(_READ)
        require(isinstance(observed, dict) and "First" in observed["text"]
                and "Second" in observed["text"], "article index rejected")
        await page.set_content("""<main><label>Search<input aria-label="Delete"></label>
            <label>Match<input aria-label="Match"></label><button aria-label="Wrong">Right</button>
            <span id="label">Good</span><input aria-labelledby="label"></main>""")
        observed = await page.evaluate(_READ)
        require(observed["fields_truncated"] and
                [field["label"] for field in observed["fields"]] == ["Match", "Good"],
                "conflicting form labels accepted or valid label lost")
        return round((perf_counter() - started) * 1000, 2)
    finally:
        await context.close()


async def measure(executable):
    from playwright.async_api import async_playwright
    async with async_playwright() as playwright:
        kwargs = {"headless": True}
        if executable:
            kwargs["executable_path"] = executable
        browser = await playwright.chromium.launch(**kwargs)
        try:
            elapsed = await check(browser)
            return {"browser_version": browser.version, "elapsed_ms": elapsed}
        finally:
            await browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--chromium", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=15).strip()
    sha = git("rev-parse", "HEAD")
    if git("status", "--porcelain"):
        print(json.dumps({"status": "UNMEASURED", "sha": sha, "reason": "dirty checkout"}))
        return 2
    try:
        if args.chromium and not args.chromium.is_file():
            raise FileNotFoundError("existing Chromium required")
        result = asyncio.run(asyncio.wait_for(
            measure(str(args.chromium.resolve()) if args.chromium else None), timeout=60))
        if git("rev-parse", "HEAD") != sha or git("status", "--porcelain"):
            raise RuntimeError("checkout changed")
    except Exception as exc:
        print(json.dumps({"status": "FAIL_OR_UNMEASURED", "sha": sha,
                          "reason": type(exc).__name__, "scope": "synthetic DOM only"}))
        return 1
    print(json.dumps({"status": "PASS", "sha": sha, "scope": "synthetic DOM only", **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
