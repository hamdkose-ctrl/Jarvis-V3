import gc
import unittest
from dataclasses import replace
from jarvis.conversation_view import (
    Activity, Control, ConversationView, Message, Snapshot, Speaker, ViewBinding, status_text,
)


def snapshot(**kwargs):
    base = Snapshot('p','s',0,(Message(Speaker.USER,'Chrome aç'),
        Message(Speaker.JARVIS,'Yürütülmedi: cihaz erişilemiyor.')))
    return replace(base, **kwargs)


class PresentationTests(unittest.TestCase):
    def test_one_identity_and_exact_failure(self):
        snap = snapshot()
        self.assertEqual(snap.messages[1].speaker.value, 'JARVIS')
        self.assertEqual(snap.messages[1].text, 'Yürütülmedi: cihaz erişilemiyor.')
        self.assertNotIn('Chrome aç', repr(snap))
        with self.assertRaises(ValueError):
            Message('Windows uzmanı', 'Yapıldı')

    def test_simultaneous_state_not_hidden(self):
        snap = snapshot(microphone_available=True, speaker_available=True, activities=frozenset({Activity.WORKING, Activity.LISTENING}))
        self.assertEqual(status_text(snap), 'Dinliyor · Çalışıyor')

    def test_voice_error_preserves_work_status(self):
        snap = snapshot(activities=frozenset({Activity.WORKING}))
        self.assertEqual(status_text(snap), 'Çalışıyor · Ses kullanılamıyor')

    def test_mute_does_not_imply_work_cancelled(self):
        snap = snapshot(microphone_available=True, speaker_available=True, muted=True, activities=frozenset({Activity.WORKING}))
        self.assertEqual(status_text(snap), 'Çalışıyor · Ses kapalı')

    def test_stale_or_wrong_profile_rejected(self):
        view = ViewBinding('p','s')
        latest = snapshot(revision=2)
        self.assertTrue(view.accept(latest))
        for old in (snapshot(), snapshot(revision=2), snapshot(profile_id='other', revision=3),
                    snapshot(session_id='other', revision=4)):
            self.assertFalse(view.accept(old))
        self.assertIs(view.snapshot, latest)

    def test_snapshot_type_validation(self):
        for args in ({'revision':True}, {'activities':{'working'}}, {'muted':1}, {'microphone_available':1}, {'speaker_available':1}, {'messages':[]}):
            with self.assertRaises(ValueError): snapshot(**args)


class TkViewTests(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk
        except ImportError as exc:
            self.skipTest(str(exc))
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self._close_view)
        self.root.withdraw()
        self.sent, self.controls = [], []
        self.accept = True
        def submit(text):
            self.sent.append(text)
            return self.accept
        self.view = ConversationView(self.root, profile_id='p', session_id='s',
                                     submit=submit, control=self.controls.append)
        self.view.frame.pack()
        self.root.update_idletasks()

    def _close_view(self):
        self.root.destroy()
        self.view = self.root = None
        # Tcl must be collected on the creating thread, before the next
        # case starts another worker that can trigger cyclic GC.
        gc.collect()

    def test_real_widgets_render_literal_truth_and_owner_history(self):
        self.view.render(snapshot())
        self.assertIn('JARVIS\nYürütülmedi: cihaz erişilemiyor.', self.view.history.get('1.0','end'))
        self.assertEqual(str(self.view.history.cget('state')), 'disabled')
        self.assertFalse(self.view.render(snapshot(profile_id='other', revision=1)))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.controls, [])

    def test_excel_only_search_buttons_belong_to_the_view(self):
        from unittest.mock import patch

        searches = []
        self.view.frame.destroy()
        self.view = ConversationView(self.root, profile_id='p', session_id='s',
                                     submit=self.sent.append, control=self.controls.append,
                                     search_workbooks=lambda *args, **kwargs: searches.append((args, kwargs)))
        self.view.frame.pack()
        self.view.render(snapshot())
        files, folder = self.view.workbook_search, self.view.workbook_folder_search
        self.assertIs(files.master.master, self.view.frame)
        self.assertIs(folder.master, files.master)
        self.assertFalse(files.instate(["disabled"]))
        self.assertFalse(folder.instate(["disabled"]))
        with patch("tkinter.filedialog.askopenfilenames", return_value=("fixture.xlsx",)), \
                patch("tkinter.simpledialog.askstring", return_value="kehribar"):
            files.invoke()
        with patch("tkinter.filedialog.askdirectory", return_value="fixture"), \
                patch("jarvis.conversation_view.choose_workbook_folder_options",
                      return_value=("kehribar", None)):
            folder.invoke()
        self.assertEqual(searches, [((("fixture.xlsx",), "kehribar"), {}),
                                    (("fixture", "kehribar"), {"row_filter": None})])

    def test_submission_no_fake_reply_and_rejected_draft_retained(self):
        self.view.render(snapshot())
        self.view.entry.insert(0,'  Sesi değiştirme  ')
        self.accept = False
        self.view.send.invoke()
        self.assertEqual(self.view.entry.get(), '  Sesi değiştirme  ')
        self.accept = True
        self.view.send.invoke()
        self.assertEqual(self.sent, ['  Sesi değiştirme  ']*2)
        self.assertEqual(self.view.entry.get(), '')
        self.assertNotIn('Sesi değiştirme', self.view.history.get('1.0','end'))

    def test_controls_are_typed_and_do_not_mutate_state(self):
        self.view.render(snapshot(microphone_available=True, speaker_available=True, activities=frozenset({Activity.WORKING, Activity.SPEAKING})))
        self.view.capture.invoke(); self.view.stop.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls,[Control.STOP_SPEECH, Control.MUTE])
        self.assertTrue(self.view.send.instate(['disabled']))
        self.assertFalse(self.view.binding.snapshot.muted)
        self.assertIn('Çalışıyor', self.view.status.cget('text'))
        self.view.render(snapshot(revision=1,microphone_available=True, speaker_available=True, muted=True,capture_open=True))
        self.view.capture.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls[-2:], [Control.END_CAPTURE,Control.UNMUTE])

    def test_voice_unavailable_does_not_disable_text(self):
        self.view.render(snapshot())
        self.view.capture.invoke(); self.view.stop.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls,[])
        self.view.entry.insert(0,'Merhaba'); self.view.send.invoke()
        self.assertEqual(self.sent,['Merhaba'])

    def test_independent_device_failure_preserves_other_controls(self):
        self.view.render(snapshot(microphone_available=False, speaker_available=True))
        self.view.capture.invoke(); self.view.stop.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls,[Control.MUTE])
        self.assertIn('Mikrofon kullanılamıyor',self.view.status.cget('text'))
        self.view.render(snapshot(revision=1,microphone_available=True,speaker_available=False))
        self.view.capture.invoke(); self.view.stop.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls[-1:], [Control.BEGIN_CAPTURE])
        self.assertEqual(len(self.controls),2)
        self.assertIn('Hoparlör kullanılamıyor',self.view.status.cget('text'))
        self.view.entry.insert(0,'Merhaba'); self.view.send.invoke()
        self.assertEqual(self.sent,['Merhaba'])

    def test_fault_does_not_prevent_ending_active_capture_or_speech(self):
        self.view.render(snapshot(capture_open=True, activities=frozenset({Activity.SPEAKING,Activity.WORKING})))
        self.view.capture.invoke(); self.view.stop.invoke(); self.view.mute.invoke()
        self.assertEqual(self.controls,[Control.END_CAPTURE,Control.STOP_SPEECH])
        self.assertIn('Çalışıyor',self.view.status.cget('text'))

class DesktopFlowTests(unittest.TestCase):
    def test_temporary_capture_failure_keeps_microphone_available_for_retry(self):
        from threading import Event
        from unittest.mock import Mock
        from jarvis.desktop_session import DesktopSession

        desktop = DesktopSession(Mock())
        microphone = desktop._microphone = object()
        desktop._capture_stop, desktop._capture_ready = Event(), Event()
        desktop._consume("mic_error", None)
        self.assertIs(desktop._microphone, microphone)
        self.assertIsNone(desktop._capture_stop)
        self.assertTrue(desktop._requests.empty())

    def test_stop_button_dispatches_before_a_pending_reply_can_take_the_audio_lock(self):
        from unittest.mock import Mock
        from jarvis.desktop_session import DesktopSession

        desktop = DesktopSession(Mock())
        output = desktop._output = Mock()
        with desktop._audio_lock:
            desktop._control(Control.STOP_SPEECH)
            output.interrupt_current.assert_called_once_with()
            output.stop.assert_not_called()

    def test_desktop_listening_status_requires_an_open_stream(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from jarvis.desktop_session import DesktopSession

        desktop = DesktopSession(Mock())
        desktop._text_origin = SimpleNamespace(profile_id="p", session_id="s")
        desktop._microphone = object()
        desktop.view = Mock()
        with patch("jarvis.desktop_session.Thread"):
            desktop._control(Control.BEGIN_CAPTURE)
        worker = Mock()
        desktop._refresh(worker)
        first = desktop.view.render.call_args.args[0]
        self.assertNotIn(Activity.LISTENING, first.activities)
        desktop._capture_ready.set()
        desktop._refresh(worker)
        self.assertIn(Activity.LISTENING, desktop.view.render.call_args.args[0].activities)
        desktop._control(Control.END_CAPTURE)
        desktop._refresh(worker)
        finished = desktop.view.render.call_args.args[0]
        self.assertNotIn(Activity.LISTENING, finished.activities)
        self.assertIn(Activity.THINKING, finished.activities)

    def test_desktop_microphone_uses_one_released_turn_and_the_same_receipt(self):
        self.addCleanup(gc.collect)
        import tkinter as tk
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from jarvis.__main__ import text_session
        from jarvis.providers.provider import ModelAccess, ModelRoute
        from jarvis.brain import BrainTurn
        from jarvis.decision import (
            ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape,
        )
        from jarvis.desktop_session import DesktopSession
        from jarvis.recall.memory import Memory
        from jarvis.paths import ProfilePaths
        from jarvis.request import RequestSource
        from jarvis.voice_input import CaptureGate

        calls = []
        observed = []
        text = "Şu anda yerel saat nedir?"

        def capture(_recognizer, _driver, _device, stop, *, origin, ready):
            gate = CaptureGate()
            handle = gate.begin(origin.profile_id, origin.session_id)
            ready.set()
            if not stop.wait(2):
                raise RuntimeError("not released")
            gate.release(handle)
            return gate.final(handle, text), {}

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            calls.append((context.request.request_id, context.request.source))
            result = BrainDecision(
                context.request, DecisionKind.TASK, "yerel saat",
                relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT, domain_id="pc",
                action=ActionProposal("clock.read", (Argument("zone", "local"),)),
            )
            return BrainTurn(result, 5, route.provider_id, route.model_id)

        with TemporaryDirectory() as folder:
            profile = ProfilePaths(Path(folder) / "profile")
            root = tk.Tk()
            root.withdraw()
            desktop = DesktopSession(root)
            route = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            driver = SimpleNamespace(PortAudioError=OSError)

            def interact():
                view = desktop.view
                if view is not None:
                    if not observed:
                        view.capture.invoke()
                        observed.append("pressed")
                    elif observed == ["pressed"] and Activity.LISTENING in view.binding.snapshot.activities:
                        view.capture.invoke()
                        observed.append("released")
                    elif observed == ["pressed", "released"] and "clock.read; gözlenen=" in view.history.get("1.0", "end"):
                        view.entry.insert(0, "Saat kaç?")
                        view.send.invoke()
                        observed.append("typed")
                    elif view.history.get("1.0", "end").count("clock.read; gözlenen=") == 2:
                        observed.append(view.history.get("1.0", "end"))
                        root.after_cancel(deadline)
                        desktop.close()
                        return
                root.after(15, interact)

            deadline = root.after(4000, desktop.close)
            root.after(15, interact)
            with patch("jarvis.__main__.brain_decide", new=answer), \
                    patch("jarvis.desktop_session.open_microphone", return_value=(object(), driver, 0)), \
                    patch("jarvis.desktop_session.capture", new=capture):
                self.assertEqual(desktop.run(lambda ui: text_session(
                    profile, 0, hub=None, route=route, desktop=ui, voice_model_dir=Path(folder))), 0)

            self.assertEqual(observed[:3], ["pressed", "released", "typed"])
            self.assertEqual(len(observed), 4)
            self.assertEqual(observed[3].count(text), 1)
            self.assertEqual(observed[3].count("clock.read; gözlenen="), 2)
            memory = Memory(profile)
            conversation_id, = memory.conversations()
            voice, typed = memory.history(conversation_id)
            self.assertEqual(calls, [(voice.request.request_id, RequestSource.VOICE)])
            self.assertIs(typed.request.source, RequestSource.TEXT)
            self.assertEqual(voice.request.session_id, typed.request.session_id)
            self.assertIn(voice.reply, observed[3])
            self.assertIn(typed.reply, observed[3])

    def test_desktop_sends_clock_to_shared_session_and_renders_receipt(self):
        self.addCleanup(gc.collect)
        import tkinter as tk
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from jarvis.__main__ import text_session
        from jarvis.providers.provider import ModelAccess, ModelRoute
        from jarvis.brain import BrainTurn
        from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
        from jarvis.desktop_session import DesktopSession
        from jarvis.recall.memory import Memory
        from jarvis.paths import ProfilePaths

        with TemporaryDirectory() as folder:
            profile = ProfilePaths(Path(folder) / "profile")
            root = tk.Tk()
            root.withdraw()
            desktop = DesktopSession(root)
            observed = []

            async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
                decision = BrainDecision(
                    context.request, DecisionKind.TASK, "yerel saat",
                    relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                    action=ActionProposal("clock.read", (Argument("zone", "local"),)),
                    reply="Doğrulanmamış model sonucu.",
                )
                return BrainTurn(decision, 5, route.provider_id, route.model_id)

            def interact():
                if desktop.view is not None:
                    view = desktop.view
                    if not observed and not desktop._busy:
                        view.entry.insert(0, "Şu anda yerel saat nedir?")
                        view.send.invoke()
                        observed.append("submitted")
                    elif "clock.read; gözlenen=" in view.history.get("1.0", "end"):
                        observed.append(view.history.get("1.0", "end"))
                        desktop.close()
                        return
                root.after(25, interact)

            root.after(25, interact)
            root.after(4000, desktop.close)
            with patch("jarvis.__main__.brain_decide", new=answer):
                route = ModelRoute("test", "test", ModelAccess.FREE_REMOTE)
                self.assertEqual(desktop.run(lambda ui: text_session(
                    profile, 0, hub=None, route=route, desktop=ui)), 0)
            self.assertEqual(len(observed), 2)
            self.assertRegex(observed[1], r"clock.read; gözlenen=\d{2}:\d{2}:\d{2}")
            self.assertNotIn("Doğrulanmamış model sonucu", observed[1])
            memory = Memory(profile)
            turn, = memory.history(memory.conversations()[0])
            self.assertIn(turn.reply, observed[1])


if __name__ == '__main__': unittest.main()
