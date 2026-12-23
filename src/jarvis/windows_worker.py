"""One typed Windows Worker. Only observed postconditions can become receipts."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event, Lock
from time import monotonic

from .capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from .candidates import CandidateKind
from .file_changes import read_document_preview, read_folder_preview, read_folder_search, valid_folder_preview
from .file_documents import (DOCUMENT_ISOLATION_UNAVAILABLE, DocumentIsolationUnavailable,
                             SelectedPdfSearch, SelectedStructuredPreview, SelectedSummaryPreview, valid_text_preview)
from .file_identity import FileObservationError
from .file_changes import ContentIdentity
from .document_conversion import (DocumentExportSelection, prepare_selected_export,
                                  read_saved_document_export, save_selected_export)
from jarvis.documents.file_events import read_folder_watch
from .document_report import SelectedRevisionComparison, SelectedWorkbookSearch, CsvReportSave, SavedCsvReport, read_csv_report_preview, read_saved_csv_report, save_csv_report
from .catalog import Catalog, CatalogEntry
from .core import Authorization, Instruction, effect_target
from .decision import ActionProposal, Argument
from .datapolicy import contains_secret
from .request import ContextReference, RequestSource
from .runtime import Correlation, EffectState, ResultStatus, RuntimeProblem, WorkerResult
from .windows_device import (APPLICATIONS, PACKAGED_APPLICATIONS, ForegroundSwitchDeclined,
                             Level, Window, WindowsDevice,
                             desktop_effect_reservation, installation_paths, parse_window_token,
                             valid_calculator_display, volume_effect_reservation)

WINDOW_WAIT = 5.0
_FOREGROUND_READ = "pc.read_foreground_controls"
FOREGROUND_SELECT = "pc.select_foreground_item"
_FOREGROUND_IDENTIFY = "pc.identify_foreground_item"
_FIELD_IDENTIFY = "pc.identify_foreground_field"
FOREGROUND_WRITE = "pc.write_foreground_field"
FOREGROUND_FORM = "pc.write_foreground_form"
_FIELD_COPY = "pc.copy_foreground_field"
_BUTTON_IDENTIFY = "pc.identify_foreground_button"
FOREGROUND_INVOKE = "pc.invoke_foreground_button"
SAVE_NEW_TEXT = "pc.save_new_text"
OPEN_SAVED_NOTEPAD = "pc.open_saved_notepad"
_RENAME_TEXT_FILE = "pc.rename_text_file"
RENAME_SELECTED_FILE = "documents.rename_selected_file"
MOVE_SELECTED_FILE = "documents.move_selected_file"
QUARANTINE_SELECTED_FILE = "documents.quarantine_selected_file"
RESTORE_SELECTED_MOVE = "documents.restore_selected_move"
VERIFY_TEXT_FILE = "pc.verify_text_file"
VERIFY_NOTEPAD_TAB_PATH = "pc.verify_notepad_tab_path"
VERIFY_CALCULATOR_DISPLAY = "pc.verify_calculator_display"
READ_CALCULATOR_RESULT = "pc.read_calculator_result"
READ_SELECTED_TEXT = "documents.read_selected_text"
READ_FOLDER_INVENTORY = "documents.read_folder_inventory"
SEARCH_FOLDER_CONTENT = "documents.search_folder_content"
WATCH_SELECTED_FOLDER = "documents.watch_selected_folder"
READ_CSV_REPORT = "documents.read_csv_report"
SAVE_CSV_REPORT = "documents.save_csv_report"
SAVE_DOCUMENT_EXPORT = "documents.save_document_export"
_DOCUMENT_READS = {READ_SELECTED_TEXT: (CandidateKind.SELECTED_FILE, read_document_preview, valid_text_preview),
                   READ_FOLDER_INVENTORY: (CandidateKind.SELECTED_FOLDER, read_folder_preview, valid_folder_preview),
                   SEARCH_FOLDER_CONTENT: (CandidateKind.SELECTED_FOLDER, read_folder_search, valid_folder_preview),
                   READ_CSV_REPORT: (CandidateKind.SELECTED_CSV_SET, read_csv_report_preview, valid_text_preview),
                   WATCH_SELECTED_FOLDER: (CandidateKind.SELECTED_FOLDER, read_folder_watch, valid_folder_preview)}
CALCULATOR_DOCUMENT_SCOPE = "calculator_document"
INVOKE_CALCULATOR_DIGIT = "pc.invoke_calculator_digit"
_VERIFY_PACKAGED_FOREGROUND = "pc.verify_foreground_app"
_WINDOW_IDENTIFY = "pc.identify_foreground_window"
_WINDOW_SWITCH_IDENTIFY = "pc.identify_switch_window"
WINDOW_ACTIVATE = "pc.activate_window"
SWITCH_FOCUS_REQUIRED = "windows_switch_focus_required"
_WINDOW_MINIMIZE = "pc.minimize_window"
_WINDOW_RESTORE = "pc.restore_window"
_MENU_IDENTIFY = "pc.identify_foreground_menu"
MENU_EXPAND = "pc.expand_foreground_menu"
MENU_PREVIEW = "pc.preview_menu"
FORM_PREVIEW = "pc.preview_form"
_BOX_IDENTIFY = "pc.identify_foreground_box"
_BOX_CHECK = "pc.check_foreground_box"
_TYPED_OBSERVATIONS = frozenset((_FOREGROUND_IDENTIFY, _FIELD_IDENTIFY, _MENU_IDENTIFY, _BOX_IDENTIFY, _BUTTON_IDENTIFY))
_TYPED_EFFECTS = frozenset((FOREGROUND_SELECT, FOREGROUND_WRITE, FOREGROUND_FORM, _FIELD_COPY, MENU_EXPAND, _BOX_CHECK, FOREGROUND_INVOKE, INVOKE_CALCULATOR_DIGIT, SAVE_NEW_TEXT, OPEN_SAVED_NOTEPAD, _WINDOW_MINIMIZE, _WINDOW_RESTORE, WINDOW_ACTIVATE, _RENAME_TEXT_FILE, SAVE_CSV_REPORT, SAVE_DOCUMENT_EXPORT, RENAME_SELECTED_FILE, MOVE_SELECTED_FILE, QUARANTINE_SELECTED_FILE, RESTORE_SELECTED_MOVE))
_TYPED_ONLY = _TYPED_OBSERVATIONS | _TYPED_EFFECTS | {VERIFY_TEXT_FILE, VERIFY_CALCULATOR_DISPLAY,
                                                      _VERIFY_PACKAGED_FOREGROUND, _WINDOW_IDENTIFY, _WINDOW_SWITCH_IDENTIFY,
                                                      READ_CALCULATOR_RESULT, VERIFY_NOTEPAD_TAB_PATH} | _DOCUMENT_READS.keys()
_DESKTOP_OPERATIONS = _TYPED_EFFECTS | {"pc.open_app", "pc.close_app", READ_CALCULATOR_RESULT, VERIFY_NOTEPAD_TAB_PATH}
_READ_ONLY = _TYPED_OBSERVATIONS | {"clock.read", "date.read", _FOREGROUND_READ,
                                    VERIFY_TEXT_FILE, VERIFY_CALCULATOR_DISPLAY, _VERIFY_PACKAGED_FOREGROUND, _WINDOW_IDENTIFY,
                                    _WINDOW_SWITCH_IDENTIFY, READ_CALCULATOR_RESULT, VERIFY_NOTEPAD_TAB_PATH} | _DOCUMENT_READS.keys()


def read_instruction(request, proposal):
    """Bind trusted local clock/date arguments; never grants a write."""
    scopes = {_FOREGROUND_READ: ("foreground",), READ_CALCULATOR_RESULT: ("calculator", CALCULATOR_DOCUMENT_SCOPE)}
    if proposal is not None and proposal.capability_id in scopes:
        if any(proposal.arguments == (Argument("scope", scope),) for scope in scopes[proposal.capability_id]):
            return Instruction(request, proposal)
        return None
    if proposal is not None and proposal.capability_id in ("clock.read", "date.read"):
        return Instruction(request, ActionProposal(proposal.capability_id, (Argument("zone", "local"),)))
    return None


def _observation(correlation, capability_id):
    return ContextReference("windows_observation", correlation.attempt_id + "." + capability_id)


def _valid_file_identity(value):
    return type(value) is str and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _verify(authorization, result):
    proposal = authorization.proposal
    key = proposal.capability_id
    expected = proposal.arguments[0].value
    bound_effect = authorization.correlation is not None and key not in _READ_ONLY
    if (len(result.evidence) != (2 if bound_effect else 1)
            or result.evidence[0] != _observation(result.correlation, key)
            or bound_effect and result.evidence[1].kind != "effect_target"):
        return False
    if key == _FOREGROUND_READ:
        return expected == "foreground" and type(result.value) is int and 0 <= result.value <= 255
    if key == SAVE_NEW_TEXT:
        return bound_effect and _valid_file_identity(result.value)
    if key in _TYPED_EFFECTS:
        return bound_effect and result.value is True
    if key in _DOCUMENT_READS:
        return _DOCUMENT_READS[key][2](result.value)
    if key == READ_CALCULATOR_RESULT:
        return expected in ('calculator', CALCULATOR_DOCUMENT_SCOPE) and valid_calculator_display(result.value)
    if key in (VERIFY_TEXT_FILE, VERIFY_CALCULATOR_DISPLAY, _VERIFY_PACKAGED_FOREGROUND, VERIFY_NOTEPAD_TAB_PATH):
        return result.value is True
    if key in (_WINDOW_IDENTIFY, _WINDOW_SWITCH_IDENTIFY):
        try:
            parse_window_token(result.value)
        except ValueError:
            return False
        return True
    if key in _TYPED_OBSERVATIONS:
        if type(result.value) is not str:
            return False
        issued, dot, digest = result.value.partition(".")
        return (bool(dot) and 1 <= len(issued) <= 12 and issued.isascii() and issued.isdecimal()
                and len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest))
    if key == "clock.read":
        try:
            return expected == "local" and datetime.strptime(result.value, "%H:%M:%S").strftime("%H:%M:%S") == result.value
        except (TypeError, ValueError):
            return False
    if key == "date.read":
        try:
            return expected == "local" and datetime.strptime(result.value, "%Y-%m-%d").date().isoformat() == result.value
        except (TypeError, ValueError):
            return False
    if key in ("pc.set_volume", "pc.set_brightness"):
        return type(result.value) is int and 0 <= expected <= 100 and result.value == expected
    return key in ("pc.open_app", "pc.close_app") and result.value is (key == "pc.open_app")

_ZONE = ArgumentSpec("zone", ValueKind.TEXT)
_FOREGROUND = ArgumentSpec("scope", ValueKind.TEXT)
_CONTROL_ID = ArgumentSpec("control_id", ValueKind.TEXT)
_DOCUMENT_PATH = ArgumentSpec("path", ValueKind.TEXT)
_LEVEL = ArgumentSpec("level", ValueKind.INTEGER, requires_request_percent=True)
_APP = ArgumentSpec("app", ValueKind.TEXT, literal_ids=tuple(APPLICATIONS))
_PACKAGED_APP = ArgumentSpec("app", ValueKind.TEXT, literal_ids=tuple(PACKAGED_APPLICATIONS))


def _capability(key, summary, argument, result, effect, *, level_labels=(), level_subject=None):
    return Capability(key, "pc", "pc", summary, Support.SUPPORTED, (argument,), result, effect,
                      allow_direct_local_text=(argument.requires_request_percent or key == "pc.open_app"),
                      local_level_labels=level_labels, local_level_subject=level_subject)


_CAPABILITIES = (
    *(Capability(key, "documents", "documents", summary, Support.SUPPORTED,
                 (ArgumentSpec("selection", ValueKind.REFERENCE),), ValueKind.TEXT, EffectKind.READ_ONLY)
      for key, summary in ((READ_SELECTED_TEXT, "Local preview of explicitly selected text"),
                           (READ_FOLDER_INVENTORY, "Local inventory of one explicitly selected folder"),
                           (SEARCH_FOLDER_CONTENT, "Local content search in one explicitly selected folder"),
                           (WATCH_SELECTED_FOLDER, "Wait once for a local selected folder change"),
                           (READ_CSV_REPORT, "Local report preview for explicitly selected CSV files"))),
    _capability("clock.read", "Yerel saat (zone=local)", _ZONE, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability("date.read", "Yerel tarih (zone=local)", _ZONE, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(_FOREGROUND_READ, "On plandaki pencerenin gorunur kontrollerini say (scope=foreground)",
                _FOREGROUND, ValueKind.INTEGER, EffectKind.READ_ONLY),
    _capability(_FOREGROUND_IDENTIFY, "Typed local identification of one foreground control",
                _CONTROL_ID, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(FOREGROUND_SELECT, "Explicit local control selection",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_BOX_IDENTIFY, "Identify one foreground checkbox",
                _CONTROL_ID, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(_BOX_CHECK, "Set one foreground checkbox on and verify",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_MENU_IDENTIFY, "Typed local identification of an expandable foreground menu",
                _CONTROL_ID, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(MENU_EXPAND, "Expand a local menu and verify its resulting state",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_FIELD_IDENTIFY, "Typed local identification of one editable foreground field",
                _CONTROL_ID, ValueKind.TEXT, EffectKind.READ_ONLY),
    Capability(FOREGROUND_WRITE, "pc", "pc", "Explicit local text replacement", Support.SUPPORTED,
               (_CONTROL_ID, ArgumentSpec("text", ValueKind.TEXT)), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(FOREGROUND_FORM, "pc", "pc", "Fill and verify two explicit local form fields", Support.SUPPORTED,
               (_CONTROL_ID, ArgumentSpec("text", ValueKind.TEXT), ArgumentSpec("second_text", ValueKind.TEXT)),
               ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_FIELD_COPY, "Copy between two identified fields in one window without the clipboard",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_BUTTON_IDENTIFY, "Identify a button or menu option with a scoped local action",
                _CONTROL_ID, ValueKind.TEXT, EffectKind.READ_ONLY),
    Capability(FOREGROUND_INVOKE, "pc", "pc", "Invoke a scoped button which changes a separate result field",
               Support.SUPPORTED, (_CONTROL_ID, ArgumentSpec("text", ValueKind.TEXT)),
               ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(MOVE_SELECTED_FILE, "documents", "documents", "Move one locally selected document to a selected folder",
               Support.SUPPORTED, (ArgumentSpec("selection", ValueKind.TEXT),), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(QUARANTINE_SELECTED_FILE, "documents", "documents", "Set aside one selected document in a selected holding folder",
               Support.SUPPORTED, (ArgumentSpec("selection", ValueKind.TEXT),), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(RESTORE_SELECTED_MOVE, "documents", "documents", "Undo the current session's last verified document relocation or rename",
               Support.SUPPORTED, (ArgumentSpec("selection", ValueKind.TEXT),), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(RENAME_SELECTED_FILE, "documents", "documents", "Rename one locally selected document without changing its extension",
               Support.SUPPORTED, (ArgumentSpec("selection", ValueKind.TEXT),), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(SAVE_DOCUMENT_EXPORT, "documents", "documents", "Convert one locally selected document to a new local file",
               Support.SUPPORTED, (_DOCUMENT_PATH,), ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(SAVE_CSV_REPORT, "documents", "documents", "Save the current local CSV report to a new JSON file",
               Support.SUPPORTED, (_DOCUMENT_PATH, ArgumentSpec("report_digest", ValueKind.TEXT)),
               ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(SAVE_NEW_TEXT, "pc", "pc", "Create a new local text file and return its verified identity",
               Support.SUPPORTED, (_DOCUMENT_PATH, ArgumentSpec("text", ValueKind.TEXT)),
               ValueKind.TEXT, EffectKind.LOCAL_CHANGE),
    Capability(OPEN_SAVED_NOTEPAD, "pc", "pc", "Open an explicitly saved text file in Notepad and verify its tab",
               Support.SUPPORTED, (_DOCUMENT_PATH, ArgumentSpec("text", ValueKind.TEXT),
                                   ArgumentSpec("saved_identity", ValueKind.TEXT, required=False)),
               ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(VERIFY_NOTEPAD_TAB_PATH, "Verify the exact path of the selected Notepad tab under its visible tooltip",
                _DOCUMENT_PATH, ValueKind.BOOLEAN, EffectKind.READ_ONLY),
    Capability(VERIFY_TEXT_FILE, "pc", "pc", "Verify an explicit, existing local text file",
               Support.SUPPORTED, (_DOCUMENT_PATH, ArgumentSpec("text", ValueKind.TEXT)),
               ValueKind.BOOLEAN, EffectKind.READ_ONLY),
    Capability(INVOKE_CALCULATOR_DIGIT, "pc", "pc", "Invoke one bound Calculator digit and verify its display",
               Support.SUPPORTED, (_CONTROL_ID, ArgumentSpec("text", ValueKind.TEXT)),
               ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    Capability(VERIFY_CALCULATOR_DISPLAY, "pc", "pc", "Verify only the exact local Calculator display",
               Support.SUPPORTED, (ArgumentSpec("scope", ValueKind.TEXT, literal_ids=("foreground",)),
                                   ArgumentSpec("text", ValueKind.TEXT)), ValueKind.BOOLEAN, EffectKind.READ_ONLY),
    _capability(READ_CALCULATOR_RESULT, "Read the Calculator display locally. scope=calculator for viewing only; "
                "scope=calculator_document only when explicitly asked to save it in a new text file and open in Notepad",
                _FOREGROUND,
                ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(_VERIFY_PACKAGED_FOREGROUND, "Verify the actual Windows foreground application",
                _PACKAGED_APP, ValueKind.BOOLEAN, EffectKind.READ_ONLY),
    _capability(_WINDOW_IDENTIFY, "Identify a specific foreground packaged window",
                _PACKAGED_APP, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(_WINDOW_SWITCH_IDENTIFY, "Identify one foreground packaged switch target",
                _PACKAGED_APP, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability(WINDOW_ACTIVATE, "Activate only an explicitly bound Windows window",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_WINDOW_MINIMIZE, "Minimize an explicitly identified Windows window",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_WINDOW_RESTORE, "Restore an explicitly identified Windows window",
                _CONTROL_ID, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability(_RENAME_TEXT_FILE, "Rename one explicit local text file without replacing any other file",
                _DOCUMENT_PATH, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability("pc.set_volume", "Varsayılan çıkış sesi (level 0–100)", _LEVEL,
                ValueKind.INTEGER, EffectKind.LOCAL_CHANGE, level_subject="audio",
                level_labels=("ses", "sesi", "sesini", "sese", "hoparlör", "hoparlörü", "hoparlöre", "hoparlörün")),
    _capability("pc.set_brightness", "Tek destekli panel (level 0–100)", _LEVEL,
                ValueKind.INTEGER, EffectKind.LOCAL_CHANGE, level_subject="screen",
                level_labels=("ekran", "ekranı", "ekrana", "ekranın", "ekranını", "panel", "paneli",
                              "panele", "panelin", "parlaklık", "parlaklığı", "parlaklığını")),
    _capability("pc.open_app", "Kurulu tarayıcıyı aç (app: chrome, edge)", _APP,
                ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
    _capability("pc.close_app", "Tek tarayıcı penceresini kapat (app: chrome, edge)", _APP,
                ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE),
)


def _valid_level(reading):
    return (isinstance(reading, Level) and type(reading.target) is str and reading.target.strip()
            and type(reading.value) is int and 0 <= reading.value <= 100)


def _valid_windows(windows, path):
    return type(windows) is tuple and all(
        isinstance(w, Window) and w.path == path and type(w.pid) is int and w.pid > 0
        and type(w.handle) is int and w.handle > 0 for w in windows)


def _catalog(capabilities):
    return Catalog(CapabilityHub(capabilities), tuple(
        CatalogEntry(c.capability_id, c.capability_id, c.summary) for c in capabilities),
        bind_input=read_instruction)


@dataclass(frozen=True, slots=True)
class SavedTextPreview:
    """The exact output already verified by this session's save receipt."""
    path: str = field(repr=False)
    text: str = field(repr=False)
    identity: str = field(repr=False)


class WindowsWorker:
    catalog = _catalog(tuple(c for c in _CAPABILITIES if c.capability_id not in _TYPED_ONLY))
    # These two proposals prepare a local preview only. They are not registered
    # Worker effects and are deliberately absent from the execution catalogs.
    desktop_brain_catalog = _catalog(tuple(
        c for c in _CAPABILITIES if c.capability_id not in _TYPED_ONLY or c.capability_id == READ_CALCULATOR_RESULT) + (
        _capability(MENU_PREVIEW, "Preview one named menu for local confirmation",
                    ArgumentSpec("label", ValueKind.TEXT), ValueKind.BOOLEAN, EffectKind.READ_ONLY),
        Capability(FORM_PREVIEW, "pc", "pc", "Preview two named fields and exact user-supplied values",
                   Support.SUPPORTED, tuple(ArgumentSpec(name, ValueKind.TEXT)
                                            for name in ("label", "text", "second_label", "second_text")),
                   ValueKind.BOOLEAN, EffectKind.READ_ONLY),
    ))
    desktop_plan_catalog = _catalog(tuple(
        c for c in _CAPABILITIES if c.capability_id not in _TYPED_ONLY
        or c.capability_id in (SAVE_NEW_TEXT, OPEN_SAVED_NOTEPAD)))
    typed_catalog = _catalog(_CAPABILITIES)
    attached_text_catalog = _catalog(tuple(c for c in _CAPABILITIES if c.capability_id == READ_SELECTED_TEXT))

    def __init__(self, device: WindowsDevice):
        self.device = device
        self._document_lock = Lock()
        self._document_inputs = {}
        self.registry = {c.capability_id: self for c in self.typed_catalog.hub.capabilities}
        self.verifiers = dict.fromkeys(self.registry, _verify)

    @contextmanager
    def bind_document_input(self, request, goal, version, token, value):
        """Carry a local input only for the lifetime of its current request or plan driver."""
        key = (request, goal, version, token)
        with self._document_lock:
            if key in self._document_inputs:
                raise ValueError("document input already active")
            self._document_inputs[key] = value
        try:
            yield
        finally:
            with self._document_lock:
                self._document_inputs.pop(key)

    def _document_text(self, authorization):
        token = authorization.proposal.arguments[1].value
        trace = authorization.correlation
        key = (authorization.request, trace.goal, trace.plan_version, token)
        with self._document_lock:
            return self._document_inputs.get(key)

    def observe_effect(self, operation, capability):
        """Current level on the same endpoint, never evidence of a historical write."""
        if capability in ("pc.set_volume", "pc.set_brightness"):
            reading = self.device.read_level(capability)
            if _valid_level(reading):
                return ActionProposal(capability, (Argument("level", reading.value),)), reading.target
        return None

    async def run(self, authorization: Authorization, *, correlation: Correlation) -> WorkerResult:
        if authorization.correlation is not None and authorization.proposal.capability_id not in _READ_ONLY:
            raise ValueError("planned Windows change requires live effect admission")
        return await self._run_native(authorization, correlation)

    async def run_guarded(self, authorization: Authorization, admit) -> WorkerResult:
        if (authorization.correlation is None or not callable(admit)
                or authorization.proposal.capability_id in _READ_ONLY):
            raise ValueError("unsupported guarded Windows change")
        return await self._run_native(authorization, authorization.correlation, admit)

    async def _run_native(self, authorization, correlation, admit=None):
        cancelled = Event()

        def perform():
            key = authorization.proposal.capability_id
            if key in _DESKTOP_OPERATIONS:
                with desktop_effect_reservation() as acquired:
                    if not acquired or cancelled.is_set():
                        return WorkerResult(correlation, key, ResultStatus.FAILED, EffectState.NONE,
                                            problem=RuntimeProblem("windows_desktop_unavailable"),
                                            arguments=authorization.proposal.arguments)
                    return self._perform(authorization, cancelled, correlation, admit)
            if key == "pc.set_volume":
                # Do not observe or admit a write until this Windows session
                # owns the endpoint for the duration of execution and readback.
                with volume_effect_reservation() as acquired:
                    if not acquired or cancelled.is_set():
                        return WorkerResult(correlation, key, ResultStatus.FAILED, EffectState.NONE,
                                            problem=RuntimeProblem("windows_volume_unavailable"),
                                            arguments=authorization.proposal.arguments)
                    return self._perform(authorization, cancelled, correlation, admit)
            return self._perform(authorization, cancelled, correlation, admit)

        try:
            return await asyncio.to_thread(perform)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def _perform(self, authorization, cancelled, correlation, admit=None):
        action = authorization.proposal
        key = action.capability_id
        value = action.arguments[0].value

        def success(observed, target=None):
            evidence = (_observation(correlation, key),)
            if admit is not None:
                evidence += (effect_target(action, target),)
            return WorkerResult(
                correlation, key, ResultStatus.SUCCEEDED,
                EffectState.NONE if key in _READ_ONLY else EffectState.CONFIRMED,
                value=observed, evidence=evidence,
                arguments=action.arguments,
            )

        def failure(code, *, uncertain=False):
            return WorkerResult(
                correlation, key,
                ResultStatus.UNKNOWN if uncertain else ResultStatus.FAILED,
                EffectState.UNKNOWN if uncertain else EffectState.NONE,
                problem=RuntimeProblem(code), arguments=action.arguments,
            )

        attempted = False
        try:
            if key in (_WINDOW_IDENTIFY, _WINDOW_SWITCH_IDENTIFY):
                ui = authorization.request.ui
                if ui is None or ui.action_id != key or cancelled.is_set():
                    return failure("windows_typed_control_required")
                observe = (self.device.packaged_switch_token if key == _WINDOW_SWITCH_IDENTIFY
                           else self.device.packaged_window_token)
                return success(observe(value))
            if key == _VERIFY_PACKAGED_FOREGROUND:
                ui = authorization.request.ui
                if ui is None or ui.action_id != key or cancelled.is_set():
                    return failure("windows_typed_control_required")
                verified = self.device.verify_packaged_foreground(value)
                if verified is not True or cancelled.is_set():
                    return failure("windows_foreground_app_unverified")
                return success(True)
            if key == VERIFY_NOTEPAD_TAB_PATH:
                ui = authorization.request.ui
                if ui is None or ui.action_id != key or cancelled.is_set():
                    return failure("windows_typed_control_required")
                if self.device.verify_notepad_tab_path(value) is not True or cancelled.is_set():
                    return failure("windows_notepad_tab_unverified")
                return success(True)
            if key in _DOCUMENT_READS:
                kind, read, _ = _DOCUMENT_READS[key]
                request = authorization.request
                attached_text = request.source is RequestSource.TEXT and key == READ_SELECTED_TEXT
                explicit_control = request.ui is not None and request.ui.action_id == key
                if (not (explicit_control or attached_text) or authorization.correlation is not None
                        or value != ContextReference(kind.value, request.request_id)
                        or cancelled.is_set()):
                    return failure("windows_typed_control_required")
                with self._document_lock:
                    selection = self._document_inputs.get((request, None, None, value.reference_id))
                try:
                    if key == READ_SELECTED_TEXT and isinstance(selection, SavedTextPreview):
                        if not _valid_file_identity(selection.identity):
                            return failure("selected_file_unavailable")
                        self.device.verify_text_file(selection.path, selection.text, saved_identity=selection.identity)
                        text = selection.text
                    elif (key == READ_SELECTED_TEXT and isinstance(selection, SavedCsvReport)
                          and explicit_control):
                        text = read_saved_csv_report(selection)
                    elif key == READ_SELECTED_TEXT and type(selection) is ContentIdentity and explicit_control:
                        text = read_saved_document_export(selection)
                    elif (key == READ_SELECTED_TEXT and explicit_control
                          and type(selection) in (SelectedStructuredPreview, SelectedPdfSearch, SelectedSummaryPreview,
                                              SelectedRevisionComparison, SelectedWorkbookSearch)):
                        text = selection.read()
                    else:
                        text = read(selection)
                except DocumentIsolationUnavailable:
                    return failure(DOCUMENT_ISOLATION_UNAVAILABLE)
                except (OSError, ValueError):
                    return failure("selected_file_unavailable")
                if cancelled.is_set():
                    return failure("selected_file_cancelled")
                return success(text)
            if key == READ_CALCULATOR_RESULT:
                request = authorization.request
                ui = request.ui
                local_read = (request.source is RequestSource.TEXT and authorization.correlation is None)
                if (not (local_read or (ui is not None and ui.action_id == key))
                        or value not in (("calculator", CALCULATOR_DOCUMENT_SCOPE) if local_read else ("calculator",))
                        or cancelled.is_set()):
                    return failure("windows_typed_control_required")
                display = self.device.read_calculator_result()
                if cancelled.is_set() or not valid_calculator_display(display) or contains_secret(display):
                    return failure("windows_calculator_display_unverified")
                return success(display)
            if key in (VERIFY_TEXT_FILE, VERIFY_CALCULATOR_DISPLAY):
                ui = authorization.request.ui
                text = action.arguments[1].value
                if ui is None or ui.action_id != key or contains_secret(text) or cancelled.is_set():
                    return failure("windows_typed_control_required")
                if key == VERIFY_CALCULATOR_DISPLAY:
                    if value != "foreground" or self.device.verify_calculator_display(text) is not True:
                        return failure("windows_calculator_display_unverified")
                else:
                    self.device.verify_text_file(value, text)
                if cancelled.is_set():
                    return failure("windows_cancelled")
                return success(True)
            if key in _TYPED_OBSERVATIONS:
                ui = authorization.request.ui
                if ui is None or ui.action_id != key:
                    return failure("windows_typed_control_required")
                if key == _BUTTON_IDENTIFY:
                    observe = self.device.foreground_button_token
                elif key == _BOX_IDENTIFY:
                    observe = self.device.foreground_box_token
                elif key == _MENU_IDENTIFY:
                    observe = self.device.foreground_menu_token
                elif key == _FIELD_IDENTIFY:
                    observe = self.device.foreground_field_token
                else:
                    observe = self.device.foreground_item_token
                return success(observe(value))
            if key in _TYPED_EFFECTS:
                request = authorization.request
                ui = request.ui
                planned_document = (key in (SAVE_NEW_TEXT, OPEN_SAVED_NOTEPAD)
                                    and request.source is RequestSource.TEXT
                                    and authorization.correlation is not None
                                    and authorization.correlation.goal is not None)
                if admit is None or not (planned_document or (ui is not None and ui.action_id == key)):
                    return failure("windows_effect_not_admitted")
                admitted_target = None
                observed = True

                def authorize_selection(target):
                    nonlocal attempted, admitted_target
                    if cancelled.is_set() or attempted:
                        return False
                    if admit(target) is not True or cancelled.is_set():
                        return False
                    attempted, admitted_target = True, target
                    return True

                if key == WINDOW_ACTIVATE:
                    selected = self.device.activate_packaged_window(value, admit=authorize_selection)
                elif key in (_WINDOW_MINIMIZE, _WINDOW_RESTORE):
                    selected = self.device.set_packaged_window_state(
                        value, key == _WINDOW_MINIMIZE, admit=authorize_selection)
                elif key == _RENAME_TEXT_FILE:
                    selected = self.device.rename_text_file(value, admit=authorize_selection)
                elif key in (MOVE_SELECTED_FILE, QUARANTINE_SELECTED_FILE, RENAME_SELECTED_FILE, RESTORE_SELECTED_MOVE):
                    from hashlib import sha256
                    from .file_changes import ChangeKind, FILE_MOVE_MAX_BYTES, SelectedFileMove
                    from jarvis.windows.windows_file_effects import execute_candidate
                    with self._document_lock:
                        binding = self._document_inputs.get((request, None, None, request.request_id))
                    if (not isinstance(binding, SelectedFileMove) or value != request.request_id
                            or binding.observed is not None):
                        return failure("selected_move_binding_invalid")
                    kind = {QUARANTINE_SELECTED_FILE: ChangeKind.QUARANTINE,
                            RENAME_SELECTED_FILE: ChangeKind.RENAME}.get(key, ChangeKind.MOVE)
                    change = binding.prepare(restore=key == RESTORE_SELECTED_MOVE, kind=kind)
                    selected = sha256(repr((request.request_id, change)).encode()).hexdigest()
                    binding.observed = execute_candidate(
                        change, byte_budget=FILE_MOVE_MAX_BYTES, fence=lambda _: authorize_selection(selected))
                elif key == OPEN_SAVED_NOTEPAD:
                    text = self._document_text(authorization) if planned_document else action.arguments[1].value
                    if text is None:
                        return failure("windows_document_input_unavailable")
                    if contains_secret(text):
                        return failure("windows_private_field_input")
                    file_id = next((arg.value for arg in action.arguments if arg.name == "saved_identity"), None)
                    if (planned_document or file_id is not None) and not _valid_file_identity(file_id):
                        return failure("windows_saved_file_identity_required")
                    identity = {} if file_id is None else {"saved_identity": file_id}
                    selected = self.device.open_saved_notepad(
                        value, text, admit=authorize_selection, cancelled=cancelled, **identity)
                elif key == SAVE_DOCUMENT_EXPORT:
                    with self._document_lock:
                        binding = self._document_inputs.get((request, None, None, request.request_id))
                    if (type(binding) is not DocumentExportSelection or str(binding.path) != value
                            or binding.observed is not None or authorization.correlation is None
                            or authorization.correlation.goal is None
                            or authorization.correlation.goal.goal_id != request.request_id):
                        return failure("document_export_binding_invalid")
                    try:
                        prepared = prepare_selected_export(binding.source, binding.path, folder=binding.folder)
                    except FileObservationError as error:
                        if str(error) == "ambiguous_csv_delimiter":
                            return failure("ambiguous_csv_delimiter")
                        raise
                    binding.observed = save_selected_export(prepared, admit=authorize_selection)
                    selected = str(binding.observed.selection.path)
                elif key == SAVE_CSV_REPORT:
                    with self._document_lock:
                        binding = self._document_inputs.get((request, None, None, request.request_id))
                    if (not isinstance(binding, CsvReportSave) or str(binding.path) != value
                            or binding.preview.digest != action.arguments[1].value):
                        return failure("csv_report_binding_invalid")
                    selected = save_csv_report(binding, admit=authorize_selection)
                elif key == SAVE_NEW_TEXT:
                    text = self._document_text(authorization) if planned_document else action.arguments[1].value
                    if text is None:
                        return failure("windows_document_input_unavailable")
                    if contains_secret(text):
                        return failure("windows_private_field_input")
                    selected, observed = self.device.save_new_text(value, text, admit=authorize_selection)
                elif key == FOREGROUND_WRITE:
                    text = action.arguments[1].value
                    if contains_secret(text):
                        return failure("windows_private_field_input")
                    selected = self.device.write_foreground_field(value, text, admit=authorize_selection)
                elif key == INVOKE_CALCULATOR_DIGIT:
                    text = action.arguments[1].value
                    if contains_secret(text):
                        return failure("windows_private_field_input")
                    selected = self.device.invoke_calculator_digit(value, text, admit=authorize_selection)
                elif key in (FOREGROUND_FORM, _FIELD_COPY, FOREGROUND_INVOKE):
                    bindings = tuple(value.split("|"))
                    texts = tuple(argument.value for argument in action.arguments[1:])
                    if len(bindings) != 2 or any(contains_secret(text) for text in texts):
                        return failure("windows_form_input_invalid")
                    if key == _FIELD_COPY:
                        selected = self.device.copy_foreground_field(bindings, admit=authorize_selection)
                    elif key == FOREGROUND_INVOKE:
                        selected = self.device.invoke_foreground_button(bindings, texts[0], admit=authorize_selection)
                    else:
                        selected = self.device.write_foreground_form(bindings, texts, admit=authorize_selection)
                elif key == _BOX_CHECK:
                    selected = self.device.check_foreground_box(value, admit=authorize_selection)
                elif key == MENU_EXPAND:
                    selected = self.device.expand_foreground_menu(value, admit=authorize_selection)
                else:
                    selected = self.device.select_foreground_item(value, admit=authorize_selection)
                if not attempted or not selected or selected != admitted_target:
                    return failure("windows_selection_unverified", uncertain=attempted)
                return success(observed, selected)
            if key == _FOREGROUND_READ:
                if value != "foreground":
                    return failure("windows_scope_unsupported")
                tree = self.device.observe_foreground_controls()
                if not tree.complete or not tree.controls:
                    return failure("windows_controls_unverified")
                if cancelled.is_set():
                    return failure("windows_cancelled")
                # Only send a count across the Worker boundary. Never publish
                # window titles, control names, IDs, values or password fields.
                return success(sum(not item.offscreen and not item.password
                                   for item in tree.controls[1:]))
            if key in ("clock.read", "date.read"):
                if value != "local":
                    return failure("windows_zone_unsupported")
                now = datetime.now()
                return success(now.strftime("%H:%M:%S") if key == "clock.read" else now.date().isoformat())
            if key in ("pc.set_volume", "pc.set_brightness"):
                if type(value) is not int or not 0 <= value <= 100:
                    return failure("windows_level_invalid")
                before = self.device.read_level(key)
                if not _valid_level(before):
                    return failure("windows_target_unverified")
                if cancelled.is_set():
                    return failure("windows_cancelled")
                if admit is not None and admit(before.target) is not True:
                    return failure("windows_effect_not_admitted")
                if before.value != value:
                    attempted = True
                    self.device.write_level(key, before.target, value)
                after = self.device.read_level(key)
                if not _valid_level(after) or after.target != before.target:
                    return failure("windows_same_target_not_observed", uncertain=attempted)
                if after.value != value:
                    return failure("windows_level_not_observed", uncertain=attempted)
                return success(after.value, after.target)
            if key not in ("pc.open_app", "pc.close_app") or value not in APPLICATIONS:
                return failure("windows_app_unsupported")
            path = self.device.application(value)
            if not isinstance(path, Path) or path not in installation_paths(value):
                return failure("windows_installation_unverified")
            windows = self.device.windows(path)
            opening = key == "pc.open_app"
            if not _valid_windows(windows, path) or (not opening and len(windows) != 1):
                return failure("windows_window_unverified")
            if cancelled.is_set():
                return failure("windows_cancelled")
            target = str(path) if opening else f"{path}:{windows[0].pid}:{windows[0].handle}"
            if admit is not None:
                if admit(target) is not True:
                    return failure("windows_effect_not_admitted")
            if opening and not windows:
                attempted = True
                self.device.launch(path)
            elif not opening:
                attempted = True
                self.device.close(windows[0])
            deadline = monotonic() + WINDOW_WAIT
            while True:
                observed = self.device.windows(path)
                if not _valid_windows(observed, path):
                    break
                if bool(observed) is opening:
                    return success(bool(observed), target)
                if monotonic() >= deadline or cancelled.wait(0.1):
                    break
            return failure("windows_window_state_unknown", uncertain=attempted)
        except ForegroundSwitchDeclined:
            if key == WINDOW_ACTIVATE and attempted:
                return failure(SWITCH_FOCUS_REQUIRED)
            return failure("windows_effect_unknown", uncertain=attempted)
        except (OSError, ValueError):
            if not attempted:
                return failure("windows_read_failed")
            return failure("windows_effect_unknown", uncertain=True)
