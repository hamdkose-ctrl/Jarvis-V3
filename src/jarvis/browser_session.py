"""Own one isolated Chromium context for the first read-only browser slice.

The caller never receives a CDP transport or a mutable Playwright page. No
personal profile, existing debug port, external navigation or page effect.
"""

import asyncio
from contextlib import ExitStack, contextmanager
from threading import Lock, current_thread

from .browser_observation import observe_document
from .capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from .catalog import Catalog, CatalogEntry
from .core import Instruction
from .decision import ActionProposal
from .request import ContextReference, RequestSource
from .runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult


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


BROWSER_CHECK = Capability(
    "web.check_isolated_browser", "web", "web",
    "Test the isolated offline Chrome session only when requested; does not open a website",
    Support.SUPPORTED, (), ValueKind.BOOLEAN, EffectKind.READ_ONLY,
)


def with_browser_check(catalog):
    """Add a desktop-only proposal to the existing catalog, not the plan catalog."""
    summary = CatalogEntry(BROWSER_CHECK.capability_id, "Çevrimdışı tarayıcı denetimi", BROWSER_CHECK.summary)
    def bind_input(request, proposal):
        if request.source is RequestSource.TEXT and proposal == ActionProposal(BROWSER_CHECK.capability_id, ()):
            return Instruction(request, proposal)
        return catalog.bind_input(request, proposal) if catalog.bind_input is not None else None

    return Catalog(CapabilityHub(catalog.hub.capabilities + (BROWSER_CHECK,)), catalog.entries + (summary,),
                   bind_input=bind_input)


def _evidence(correlation):
    return (ContextReference("browser_observation", correlation.attempt_id),)


class BrowserWorker:
    """Use Core's shared dispatch to verify one offline-owned blank document."""

    async def run(self, authorization, *, correlation):
        return await asyncio.to_thread(self._check, authorization, correlation)

    @staticmethod
    def _check(authorization, correlation):
        proposal = authorization.proposal
        def failure():
            return WorkerResult(correlation, proposal.capability_id, ResultStatus.FAILED, EffectState.NONE,
                                problem=RuntimeProblem("browser_offline_session_unverified"),
                                arguments=proposal.arguments)
        if (authorization.correlation is not None or authorization.request.source is not RequestSource.TEXT
                or authorization.capability != BROWSER_CHECK
                or proposal != ActionProposal(BROWSER_CHECK.capability_id, ())):
            return failure()
        try:
            with open_isolated_browser() as browser:
                document = browser.document()
                verified = document.url == "about:blank" and document.ready_state == "complete"
        except (OSError, ValueError):
            return failure()
        if not verified:
            return failure()
        return WorkerResult(correlation, proposal.capability_id, ResultStatus.SUCCEEDED, EffectState.NONE,
                            value=True, evidence=_evidence(correlation))

    @staticmethod
    def verify(authorization, result):
        return (authorization.capability == BROWSER_CHECK and result.value is True
                and result.effect is EffectState.NONE and result.evidence == _evidence(result.correlation))
