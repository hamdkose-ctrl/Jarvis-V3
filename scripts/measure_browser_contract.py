"""Opt-in browser primitive probe; synthetic data, no runtime integration.

Requires an existing Playwright installation and Chromium executable.
Never use a personal browser profile or real form values with this probe.
"""
import argparse
import asyncio
import json
from pathlib import Path


HTML = '''<!doctype html><html lang="tr"><main><h1>Rapor</h1>
<p>Yayın: 2026-<b>12</b>-15</p><a href="/article">Haber<b>ler</b></a>
<a href="/other" aria-label="Sil">Oku</a>
<div hidden>HIDDEN_FIXTURE</div><div aria-hidden="true">ARIA_FIXTURE</div>
<div style="opacity:0">OPACITY_FIXTURE</div>
<label>Arama<input type="text" value="PRIVATE_FIXTURE"></label>
<label>Şifre<input type="password" value="PASSWORD_FIXTURE"></label>
<details><summary>Başlık</summary>CLOSED_FIXTURE</details>
</main></html>'''


async def probe(executable):
    from playwright.async_api import async_playwright, Error

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=str(executable), headless=True)
        try:
            context = await browser.new_context(
                service_workers="block", accept_downloads=False)
            try:
                async def abort(route):
                    await route.abort()

                await context.route("**/*", abort)
                page = await context.new_page()
                await page.set_content(HTML)
                main = page.locator("main")
                snapshot = await main.aria_snapshot()
                text = await main.inner_text()
                result = {
                    "browser": browser.version,
                    "formatted_date_in_inner_text": "2026-12-15" in text,
                    "formatted_link_native_role": await page.get_by_role(
                        "link", name="Haberler", exact=True).count(),
                    "conflicting_visible_text": await page.get_by_text(
                        "Oku", exact=True).count(),
                    "conflicting_accessible_name": await page.get_by_role(
                        "link", name="Sil", exact=True).count(),
                    "hidden_in_inner_text": "HIDDEN_FIXTURE" in text,
                    "aria_hidden_in_inner_text": "ARIA_FIXTURE" in text,
                    "opacity_zero_in_inner_text": "OPACITY_FIXTURE" in text,
                    "closed_details_in_inner_text": "CLOSED_FIXTURE" in text,
                    "aria_snapshot_contains_input_value": "PRIVATE_FIXTURE" in snapshot,
                    "aria_snapshot_contains_password_value": "PASSWORD_FIXTURE" in snapshot,
                    "aria_snapshot_contains_opacity_zero": "OPACITY_FIXTURE" in snapshot,
                }
                handle = await page.evaluate_handle("document")
                try:
                    before = page.url
                    await page.reload()
                    result["same_url_after_reload"] = page.url == before
                    try:
                        result["old_document_handle_matches"] = await handle.evaluate(
                            "old => old === document")
                    except Error:
                        result["old_document_handle_matches"] = False
                finally:
                    await handle.dispose()
                return result
            finally:
                await context.close()
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", type=Path, required=True)
    args = parser.parse_args()
    if not args.chromium.is_file():
        parser.error("existing Chromium executable required")
    print(json.dumps(asyncio.run(asyncio.wait_for(
        probe(args.chromium.resolve()), timeout=60)), indent=2))
