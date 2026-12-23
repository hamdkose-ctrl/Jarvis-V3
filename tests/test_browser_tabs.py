import unittest
from dataclasses import replace

from jarvis.web.browser_observation import TabCandidate, bind_tab, observe_tabs


CONTEXT = "context-1"
TAB = TabCandidate(CONTEXT, "tab-1", "Example", "https://example.invalid/")


def raw(tab=TAB, kind="page"):
    return {"type": kind, "browserContextId": tab.context_id, "targetId": tab.target_id,
            "title": tab.title, "url": tab.url}


class BrowserSession:
    def __init__(self, tabs=(), current=TAB, after=None, document_url=None):
        self.tabs = tabs
        self.current = current
        self.after = current if after is None else after
        self.document_url = current.url if document_url is None else document_url
        self.calls = []

    def send(self, method, params=None):
        self.calls.append(method)
        if method == "Target.getTargets":
            return {"targetInfos": list(self.tabs)}
        if method == "Target.getTargetInfo":
            return {"targetInfo": raw(self.current if self.calls.count(method) == 1 else self.after)}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "frame", "loaderId": "loader", "url": self.document_url}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"url": self.document_url, "ready": "complete"}}}
        raise AssertionError(method)


class TabTests(unittest.TestCase):
    def test_only_authorized_context_pages_and_explicit_target_identity(self):
        second = replace(TAB, target_id="tab-2")
        session = BrowserSession(tabs=(raw(), raw(second), raw(replace(TAB, context_id="other")),
                                       raw(TAB, "service_worker"), raw() | {"url": "file:///private"}))
        self.assertEqual(observe_tabs(session, context_id=CONTEXT), (TAB, second))
        self.assertNotIn(TAB.url, repr(TAB))
        self.assertNotIn(TAB.title, repr(TAB))

    def test_ambiguous_tab_identity_is_refused(self):
        with self.assertRaises(ValueError):
            observe_tabs(BrowserSession(tabs=(raw(), raw())), context_id=CONTEXT)
        with self.assertRaises(ValueError):
            observe_tabs(BrowserSession(tabs=tuple(raw(replace(TAB, target_id=str(i))) for i in range(101))),
                         context_id=CONTEXT)

    def test_binding_matches_exact_target_context_and_document(self):
        session = BrowserSession()
        state = bind_tab(session, context_id=CONTEXT, selected=TAB)
        self.assertEqual(state.url, TAB.url)
        self.assertEqual(state.loader_id, "loader")
        self.assertEqual(session.calls[0], "Target.getTargetInfo")
        self.assertEqual(session.calls[-1], "Target.getTargetInfo")
        for current in (replace(TAB, target_id="wrong"), replace(TAB, context_id="other"),
                        replace(TAB, title="Changed"), replace(TAB, url="https://other.invalid/")):
            session = BrowserSession(current=current)
            with self.subTest(current=current), self.assertRaises(ValueError):
                bind_tab(session, context_id=CONTEXT, selected=TAB)
            self.assertEqual(session.calls, ["Target.getTargetInfo"])

    def test_binding_rejects_change_during_observation_and_wrong_context(self):
        for session in (BrowserSession(after=replace(TAB, title="Changed")),
                        BrowserSession(document_url="https://other.invalid/")):
            with self.assertRaises(ValueError):
                bind_tab(session, context_id=CONTEXT, selected=TAB)
        session = BrowserSession()
        with self.assertRaises(ValueError):
            bind_tab(session, context_id="other", selected=TAB)
        self.assertEqual(session.calls, [])
