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
                # Browser-native snapshot is a comparison candidate, not a
                # replacement reader. Never forward the raw string table.
                cdp = await context.new_cdp_session(page)
                try:
                    raw = await cdp.send("DOMSnapshot.captureSnapshot", {
                        "computedStyles": ["visibility", "opacity"],
                    })
                    strings = raw["strings"]
                    layout = raw["documents"][0]["layout"]
                    layout_text = {strings[index] for index in layout["text"] if index >= 0}
                    result.update({
                        "cdp_raw_contains_private": "PRIVATE_FIXTURE" in strings,
                        "cdp_raw_contains_password": "PASSWORD_FIXTURE" in strings,
                        "cdp_layout_contains_opacity_zero": "OPACITY_FIXTURE" in layout_text,
                        "cdp_layout_contains_aria_hidden": "ARIA_FIXTURE" in layout_text,
                        "cdp_layout_contains_display_none": "HIDDEN_FIXTURE" in layout_text,
                    })
                    del raw, strings, layout, layout_text
                    # A page can replace its own DOM accessor. Compare with
                    # the browser's separate JS world, not a second parser.
                    await page.evaluate("""() => Object.defineProperty(
                        HTMLElement.prototype, 'innerText', {
                            configurable: true, get: () => 'SPOOF_FIXTURE'
                        })""")
                    result["main_world_spoofed"] = await page.evaluate(
                        "document.querySelector('main').innerText") == "SPOOF_FIXTURE"
                    frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
                    world = await cdp.send("Page.createIsolatedWorld", {
                        "frameId": frame["id"], "worldName": "jarvis-probe"})
                    native = await cdp.send("Runtime.evaluate", {
                        "expression": "document.querySelector('main').innerText",
                        "contextId": world["executionContextId"], "returnByValue": True})
                    result["isolated_world_preserves_native_date"] = (
                        "2026-12-15" in native["result"].get("value", ""))
                    result["isolated_world_rejects_accessor_spoof"] = (
                        "SPOOF_FIXTURE" not in native["result"].get("value", ""))
                    del native
                finally:
                    await cdp.detach()

                # A locator can resolve a different physical node after a
                # rerender. Keep the experiment in the synthetic page.
                await page.set_content('<button>Onayla</button>')
                locator = page.get_by_role("button", name="Onayla", exact=True)
                old = await locator.element_handle()
                try:
                    await page.evaluate("""() => {
                        const next = document.createElement('button');
                        next.textContent = 'Onayla';
                        next.onclick = () => { document.body.dataset.clicked = 'new'; };
                        document.querySelector('button').replaceWith(next);
                    }""")
                    result["old_node_connected"] = await old.evaluate("el => el.isConnected")
                    try:
                        await old.click(timeout=500)
                        result["old_node_click_rejected"] = False
                    except Error:
                        result["old_node_click_rejected"] = True
                    result["no_replacement_click_from_old_handle"] = await page.evaluate(
                        "!document.body.dataset.clicked")
                    await locator.click(timeout=1000)
                    result["locator_retargeted_replacement"] = await page.evaluate(
                        "document.body.dataset.clicked === 'new'")
                finally:
                    await old.dispose()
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
                # Node identity is not semantic identity: a connected node can
                # change its label and effect after it was observed.
                await page.set_content('''<button id="action" data-target="first"
                    onclick="document.body.dataset.clicked=this.dataset.target">Onayla</button>''')
                old = await page.get_by_role("button", name="Onayla", exact=True).element_handle()
                try:
                    await page.evaluate('''() => {
                        const node = document.querySelector('#action');
                        node.dataset.target = 'second'; node.textContent = 'Farklı işlem';
                    }''')
                    result["same_node_still_connected"] = await old.evaluate("el => el.isConnected")
                    result["old_name_no_longer_matches"] = await page.get_by_role(
                        "button", name="Onayla", exact=True).count() == 0
                    await old.click(timeout=1000)
                    result["old_handle_acted_on_mutated_target"] = await page.evaluate(
                        "document.body.dataset.clicked === 'second'")
                finally:
                    await old.dispose()
                await page.set_content('''<button onclick="document.body.dataset.clicked='yes'">Onayla</button>
                    <div style="position:fixed;inset:0;background:rgba(0,0,0,.2)"></div>''')
                try:
                    await page.get_by_role("button", name="Onayla", exact=True).click(timeout=500)
                    result["covered_click_rejected"] = False
                except Error:
                    result["covered_click_rejected"] = True
                result["covered_click_no_effect"] = await page.evaluate("!document.body.dataset.clicked")
                await page.set_content('''<button onclick="document.body.dataset.clicked='yes'">Onayla</button>''')
                target = page.get_by_role("button", name="Onayla", exact=True)
                await target.click(trial=True, timeout=1000)
                await page.evaluate("document.querySelector('button').disabled = true")
                try:
                    await target.click(timeout=500)
                    result["trial_not_authority_for_later_click"] = False
                except Error:
                    result["trial_not_authority_for_later_click"] = True
                result["trial_and_disabled_click_no_effect"] = await page.evaluate(
                    "!document.body.dataset.clicked")
                # A live document can change its content without navigating.
                # No external or synthetic HTTP navigation is required here.
                await page.set_content('<main>First report</main>')
                cdp = await context.new_cdp_session(page)
                try:
                    async def document_identity():
                        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
                        return frame["id"], frame["loaderId"]

                    original = await document_identity()
                    original_url = page.url
                    original_text = await page.locator('main').inner_text()
                    await page.evaluate("document.querySelector('main').textContent = 'Changed report'")
                    result["same_document_same_url_changed_content"] = (
                        await document_identity() == original and page.url == original_url and
                        await page.locator('main').inner_text() != original_text)
                    await page.evaluate("location.hash = 'fixture-section'")
                    await page.wait_for_url("**#fixture-section", timeout=1000)
                    result["fragment_url_changed"] = page.url != original_url
                    result["fragment_preserved_document"] = await document_identity() == original
                finally:
                    await cdp.detach()
                # Exercise the actual production form metadata/binding expressions
                # in a native isolated world; no live page or HTTP request.
                from jarvis.browser_observation import _FORM_FIELDS, _FORM_BIND, _FORM_CALL
                cdp = await context.new_cdp_session(page)
                try:
                    form = ('<form id="f" action="https://example.invalid/search">'
                            '<label for="q">Ara</label><input id="q" name="q" type="search"></form>')
                    async def form_fields(form_id):
                        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
                        world = await cdp.send("Page.createIsolatedWorld", {
                            "frameId": frame["id"], "worldName": "jarvis-native-observation"})
                        ctx = world["executionContextId"]
                        raw = await cdp.send("Runtime.evaluate", {
                            "expression": f"({_FORM_FIELDS})({json.dumps(form_id)})",
                            "contextId": ctx, "returnByValue": True})
                        return ctx, raw["result"]["value"]["fields"]

                    for key, duplicate in (("form", '<form id="f"></form>'),
                                           ("field", '<input id="q" name="other">')):
                        await page.set_content(form)
                        ctx, fields = await form_fields("f")
                        if len(fields) != 1:
                            raise RuntimeError("unique fixture form not observed")
                        bound = await cdp.send("Runtime.evaluate", {
                            "expression": f"({_FORM_BIND})({json.dumps(fields[0])})",
                            "contextId": ctx, "returnByValue": False})
                        object_id = bound["result"]["objectId"]
                        try:
                            await page.evaluate(
                                '(html) => document.body.insertAdjacentHTML("beforeend",html)', duplicate)
                            raw = await cdp.send("Runtime.callFunctionOn", {
                                "objectId": object_id, "functionDeclaration": _FORM_CALL,
                                "arguments": [{"value": "fill"}, {"value": "test"}],
                                "returnByValue": True})
                            result[f"duplicate_{key}_after_binding_rejected"] = (
                                raw["result"]["value"] is False and
                                await page.locator("form input").first.input_value() == "")
                            _, fields = await form_fields("f")
                            result[f"duplicate_{key}_metadata_rejected"] = not fields
                        finally:
                            await cdp.send("Runtime.releaseObject", {"objectId": object_id})
                    # Same label/name but a different field identity cannot inherit
                    # the previously observed metadata.
                    await page.set_content(form)
                    ctx, fields = await form_fields("f")
                    old_field = fields[0]
                    await page.evaluate("""() => {
                        document.querySelector('input').id = 'replacement';
                        document.querySelector('label').htmlFor = 'replacement';
                    }""")
                    raw = await cdp.send("Runtime.evaluate", {
                        "expression": f"({_FORM_BIND})({json.dumps(old_field)})",
                        "contextId": ctx, "returnByValue": True})
                    result["changed_field_identity_rejected"] = raw["result"].get("value") is None
                    _, fields = await form_fields("f")
                    result["new_field_identity_observed"] = len(fields) == 1 and fields[0]["field_id"] == "replacement"
                    await page.evaluate("""() => {
                        const field = document.querySelector('input');
                        field.hidden = true;
                        field.style.display = 'inline';
                    }""")
                    _, fields = await form_fields("f")
                    result["explicitly_hidden_field_rejected"] = not fields
                    for key, markup in (
                        ("clipped_field", '<input id="q" name="q" style="clip-path:inset(100%)">'),
                        ("clipped_wrapper", '<div style="clip-path:inset(100%)"><input id="q" name="q"></div>'),
                        ("custom_wrapper", '<x-private><input id="q" name="q"></x-private>'),
                        ("transparent_field", '<input id="q" name="q" style="color:transparent">'),
                        ("normal_wrapper", '<div><input id="q" name="q"></div>'),
                    ):
                        await page.set_content(form.replace('<input id="q" name="q" type="search">', markup))
                        _, fields = await form_fields("f")
                        result[f"field_render_{key}"] = bool(fields) == (key == "normal_wrapper")
                    await page.set_content(form.replace('id="f"', 'id="f:1"').replace('for="q"', 'for="q.1"').replace('id="q"', 'id="q.1"'))
                    _, fields = await form_fields("f:1")
                    result["escaped_unique_form_field_supported"] = len(fields) == 1
                finally:
                    await cdp.detach()
                # Use the shared production text guard, not a second reader.
                from jarvis.browser_observation import _PUBLIC_TEXT
                cdp = await context.new_cdp_session(page)
                try:
                    for key, html in (
                        ("ordinary_text", "<main>Rapor <b>12</b></main>"),
                        ("custom_ancestor", "<x-private><main>private</main></x-private>"),
                        ("overridden_hidden", '<main>public <span hidden style="display:inline">private</span></main>'),
                        ("clipped", '<main>public <span style="clip-path:inset(100%)">private</span></main>'),
                        ("clipped_ancestor", '<div style="clip-path:inset(100%)"><main>private</main></div>'),
                        ("transparent", '<main>public <span style="color:transparent">private</span></main>'),
                        ("transparent_modern", '<main>public <span style="color:color(display-p3 0 0 0 / 0)">private</span></main>'),
                        ("transparent_fill", '<main>public <span style="-webkit-text-fill-color:transparent">private</span></main>'),
                        ("masked", '<main>public <span style="mask-image:linear-gradient(transparent,transparent)">private</span></main>'),
                        ("filter_opacity", '<main>public <span style="filter:opacity(0)">private</span></main>'),
                        ("legacy_clip", '<main>public <span style="position:absolute;clip:rect(0px,0px,0px,0px)">private</span></main>'),
                    ):
                        await page.set_content(html)
                        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
                        world = await cdp.send("Page.createIsolatedWorld", {
                            "frameId": frame["id"], "worldName": "jarvis-native-observation"})
                        raw = await cdp.send("Runtime.evaluate", {
                            "expression": f'({_PUBLIC_TEXT})(document.querySelector("main"),500,2000)',
                            "contextId": world["executionContextId"], "returnByValue": True})
                        result[f"shared_text_guard_{key}"] = raw["result"].get("value") == (
                            "Rapor 12" if key == "ordinary_text" else None)
                finally:
                    await cdp.detach()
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
    result = asyncio.run(asyncio.wait_for(probe(args.chromium.resolve()), timeout=60))
    print(json.dumps(result, indent=2))
    # These are production-expression regressions, not exploratory measurements.
    # A false or missing result must not look like a successful regression run.
    required = (
        "duplicate_form_after_binding_rejected", "duplicate_form_metadata_rejected",
        "duplicate_field_after_binding_rejected", "duplicate_field_metadata_rejected",
        "changed_field_identity_rejected", "new_field_identity_observed",
        "explicitly_hidden_field_rejected", "escaped_unique_form_field_supported",
        "shared_text_guard_ordinary_text", "shared_text_guard_custom_ancestor",
        "shared_text_guard_overridden_hidden",
        "shared_text_guard_clipped", "shared_text_guard_clipped_ancestor",
        "shared_text_guard_transparent", "shared_text_guard_transparent_modern",
        "shared_text_guard_transparent_fill", "shared_text_guard_masked",
        "shared_text_guard_filter_opacity", "shared_text_guard_legacy_clip",
        "field_render_clipped_field", "field_render_clipped_wrapper",
        "field_render_custom_wrapper", "field_render_transparent_field",
        "field_render_normal_wrapper",
    )
    if any(result.get(key) is not True for key in required):
        raise SystemExit(1)
