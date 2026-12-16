import unittest
from dataclasses import replace

from jarvis.browser_observation import TabCandidate, bind_tab, observe_tabs, open_blank_tab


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


class CreationSession:
    def __init__(self, *, contexts=(CONTEXT,), created="new", actual=None, failure=None):
        self.contexts = contexts
        self.created = created
        self.actual = actual if actual is not None else replace(TAB, target_id="new", url="about:blank")
        self.failure = failure
        self.calls = []

    def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Target.getBrowserContexts":
            return {"browserContextIds": list(self.contexts)}
        if method == "Target.getTargets":
            return {"targetInfos": [raw()]}
        if method == "Target.createTarget":
            if self.failure is not None:
                raise self.failure
            return {"targetId": self.created}
        if method == "Target.getTargetInfo":
            return {"targetInfo": raw(self.actual)}
        raise AssertionError(method)


class TabCreationTests(unittest.TestCase):
    def test_create_once_after_admission_and_verify_exact_context(self):
        session = CreationSession()

        def admit(target):
            session.calls.append(("admit", target))
            return True

        result = open_blank_tab(session, context_id=CONTEXT, admit=admit)
        self.assertEqual(result, session.actual)
        self.assertEqual([method for method, _ in session.calls], [
            "Target.getBrowserContexts", "Target.getTargets", "admit", "Target.createTarget", "Target.getTargetInfo"])
        self.assertEqual(session.calls[3][1], {"url": "about:blank", "browserContextId": CONTEXT})
        self.assertEqual(session.calls[4][1], {"targetId": "new"})

    def test_denied_or_missing_context_never_creates(self):
        for contexts, admission in (((), True), ((CONTEXT, CONTEXT), True), ((CONTEXT,), False), ((CONTEXT,), 1)):
            session = CreationSession(contexts=contexts)
            with self.subTest(contexts=contexts, admission=admission), self.assertRaises(ValueError):
                open_blank_tab(session, context_id=CONTEXT, admit=lambda _: admission)
            self.assertNotIn("Target.createTarget", [method for method, _ in session.calls])

    def test_wrong_target_context_or_url_and_transport_are_unknown(self):
        for kwargs in ({"created": TAB.target_id}, {"created": None},
                       {"actual": replace(TAB, target_id="new", context_id="other", url="about:blank")},
                       {"actual": replace(TAB, target_id="wrong", url="about:blank")},
                       {"actual": replace(TAB, target_id="new")}, {"failure": OSError("lost response")}):
            session = CreationSession(**kwargs)
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(open_blank_tab(session, context_id=CONTEXT, admit=lambda _: True))
            methods = [method for method, _ in session.calls]
            self.assertEqual(methods.count("Target.createTarget"), 1)
            self.assertNotIn("Target.closeTarget", methods)
