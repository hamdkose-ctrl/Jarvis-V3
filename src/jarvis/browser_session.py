"""Own one isolated Chromium context for the first read-only browser slice.

The caller never receives a CDP transport or a mutable Playwright page. No
personal profile, existing debug port, external navigation or page effect.
"""

from contextlib import ExitStack, contextmanager
from threading import Lock, current_thread

from .browser_observation import observe_document


_BROWSER_OWNER = Lock()


def _playwright():
    # The rest of Jarvis does not require a browser installation.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise OSError("Optional local browser support is unavailable") from exc
    return sync_playwright()


class _OwnedPage:
    def __init__(self, page, cdp):
        self._page = page
        self._cdp = cdp
        self._owner = current_thread()
        self._live = True

    def _invalidate(self):
        self._live = False

    def document(self):
        """Read the live document identity on the owning thread only."""
        if not self._live or current_thread() is not self._owner:
            raise OSError("Browser observation is outside its owning scope")
        if self._page.is_closed():
            raise OSError("Browser page is closed")
        return observe_document(self._cdp)


@contextmanager
def open_isolated_browser():
    """Open an offline empty Chrome session, and release all resources on exit."""
    with ExitStack() as resources:
        if not _BROWSER_OWNER.acquire(blocking=False):
            raise OSError("An isolated browser already has an owner")
        resources.callback(_BROWSER_OWNER.release)
        playwright = resources.enter_context(_playwright())
        browser = playwright.chromium.launch(
            channel="chrome", headless=True, chromium_sandbox=True, timeout=15_000,
            args=["--disable-background-networking"])
        resources.callback(browser.close)
        context = browser.new_context(
            offline=True, accept_downloads=False, service_workers="block")
        resources.callback(context.close)
        context.route("**/*", lambda route: route.abort())
        page = context.new_page()
        cdp = context.new_cdp_session(page)
        resources.callback(cdp.detach)
        owned = _OwnedPage(page, cdp)
        resources.callback(owned._invalidate)
        yield owned
