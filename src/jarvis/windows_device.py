"""Windows I/O for one authorized operation; no shell commands from user text."""

import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from queue import Empty, Queue
import subprocess
from threading import Lock, Thread
from time import monotonic, sleep, time
from unicodedata import normalize

from .datapolicy import contains_secret
from .windows_audio import endpoint


@dataclass(frozen=True)
class Level:
    target: str
    value: int


@dataclass(frozen=True)
class Window:
    path: Path
    pid: int
    handle: int
    process_started: int = 0
    thread_id: int = 0


def _require_window_identity(window):
    if (not isinstance(window, Window) or not isinstance(window.path, Path)
            or not window.path.is_absolute()
            or any(type(value) is not int or value <= 0 for value in (
                window.pid, window.handle, window.process_started, window.thread_id))
            or window.pid > 0xffffffff or window.thread_id > 0xffffffff
            or window.handle > 0x7fffffffffffffff
            or window.process_started > 0x7fffffffffffffff):
        raise OSError("observed window identity required")


@dataclass(frozen=True)
class WindowObservation:
    identity: Window
    class_name: str
    title: str = field(repr=False)
    dpi: int | None = None
    minimized: bool = False
    maximized: bool = False
    physical_bounds: tuple[int, int, int, int] | None = None
    application_model_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class DesktopObservation:
    windows: tuple[WindowObservation, ...]
    foreground: Window | None
    complete: bool


APPLICATIONS = {
    "chrome": Path("Google/Chrome/Application/chrome.exe"),
    "edge": Path("Microsoft/Edge/Application/msedge.exe"),
}

# The only script input is a JSON data record. Never interpolate an instance name.
_PANEL = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$request = [Console]::ReadLine() | ConvertFrom-Json
$panels = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness |
    Where-Object Active)
if ($panels.Count -ne 1) { throw 'no unique panel' }
$panel = $panels[0]
$methods = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods |
    Where-Object { $_.Active -and $_.InstanceName -ceq $panel.InstanceName })
if ($methods.Count -ne 1) { throw 'no unique control' }
if ($null -ne $request.level) {
    if ($request.target -cne $panel.InstanceName -or $panel.Level -notcontains $request.level) {
        throw 'unsupported target or level'
    }
    $argsForPanel = @{Timeout=[uint32]0; Brightness=[byte]$request.level}
    $result = Invoke-CimMethod -InputObject $methods[0] -MethodName WmiSetBrightness -Arguments $argsForPanel
    # Windows providers do not all expose the documented numeric status.
    # CIM invocation errors still throw; a nonnumeric status cannot prove
    # success. The worker must observe the requested level on the same panel.
    $status = $result.ReturnValue
    if ($null -ne $status -and $status -isnot [bool]) {
        if (($status -isnot [uint32] -and $status -isnot [int32]) -or $status -ne 0) {
            throw 'write failed'
        }
    }
} else {
    @{target=$panel.InstanceName; value=$panel.CurrentBrightness} | ConvertTo-Json -Compress
}
"""


def _system_directory():
    directory = ct.create_unicode_buffer(32768)
    if not 0 < ct.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise OSError("missing system directory")
    return Path(directory.value)


def _system_powershell():
    return _system_directory() / "WindowsPowerShell/v1.0/powershell.exe"


def _panel(*, target=None, level=None):
    shell = _system_powershell()
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _PANEL],
            input=json.dumps({"target": target, "level": level}) + "\n",
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=10, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.SubprocessError:
        raise OSError("panel unavailable") from None
    if level is None:
        data = json.loads(result.stdout.lstrip("\ufeff"))
        if not isinstance(data, dict):
            raise ValueError("no panel observation")
        return Level(data.get("target"), data.get("value"))


def _program_files():
    for folder in (0x26, 0x2A):  # CSIDL_PROGRAM_FILES, CSIDL_PROGRAM_FILESX86
        location = ct.create_unicode_buffer(260)
        if ct.windll.shell32.SHGetFolderPathW(None, folder, None, 0, location) == 0:
            yield Path(location.value)


def installation_paths(app):
    return {base / APPLICATIONS[app] for base in _program_files()}


def _signature(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _physical_bounds(hwnd):
    """Visible DWM frame bounds in screen pixels, not DPI-virtualized GetWindowRect."""
    rect = wt.RECT()
    get_attribute = _signature(ct.windll.dwmapi, "DwmGetWindowAttribute", ct.c_long,
                               wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD)
    # DWMWA_EXTENDED_FRAME_BOUNDS = 9; unavailable on some hidden/cloaked windows.
    if get_attribute(hwnd, 9, ct.byref(rect), ct.sizeof(rect)) != 0:
        return None
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return None
    return (rect.left, rect.top, rect.right, rect.bottom)


PACKAGED_APPLICATIONS = {
    "notepad": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
    "calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
}


def _core_window_handles(frame):
    """Enumerate the bounded CoreWindow descendants of a system-owned frame."""
    user = ct.windll.user32
    callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    enumerate_children = _signature(user, "EnumChildWindows", wt.BOOL, wt.HWND,
                                    callback, wt.LPARAM)
    classname = _signature(user, "GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
    root = _signature(user, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    visited = 0
    complete = True
    handles = []

    @callback
    def visit(child, _):
        nonlocal visited, complete
        visited += 1
        name = ct.create_unicode_buffer(256)
        if visited > 256 or not classname(child, name, len(name)):
            complete = False
            return False
        if name.value == "Windows.UI.Core.CoreWindow":
            if root(child, 2) != frame:  # GA_ROOT
                complete = False
                return False
            handles.append(child)
        return True

    enumerate_children(frame, visit, 0)
    if not complete:
        raise OSError("incomplete hosted window observation")
    return tuple(handles)


def _application_model_id(process):
    query = _signature(ct.windll.kernel32, "GetApplicationUserModelId", wt.LONG,
                       wt.HANDLE, ct.POINTER(wt.UINT), wt.LPWSTR)
    size = wt.UINT()
    if query(process, ct.byref(size), None) != 122 or not 2 <= size.value <= 256:
        return None
    value = ct.create_unicode_buffer(size.value)
    if query(process, ct.byref(size), value) != 0:
        return None
    return value.value or None


def _inspect_window(handle, *, browser_only=False, details=True, package_identity=False,
                    placement=False):
    """Read one live top-level window; do not infer identity from its title."""
    user = ct.windll.user32
    kernel = ct.windll.kernel32
    hwnd = wt.HWND(handle)
    visible = _signature(user, "IsWindowVisible", wt.BOOL, wt.HWND)
    classname = _signature(user, "GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
    process_id = _signature(user, "GetWindowThreadProcessId", wt.DWORD,
                            wt.HWND, ct.POINTER(wt.DWORD))
    if not visible(hwnd):
        return None
    name = ct.create_unicode_buffer(256)
    if not classname(hwnd, name, len(name)):
        raise OSError("unreadable window")
    if browser_only and name.value != "Chrome_WidgetWin_1":
        return None
    pid = wt.DWORD()
    thread = process_id(hwnd, ct.byref(pid))
    if not thread or not pid.value:
        raise OSError("missing process")
    open_process = _signature(kernel, "OpenProcess", wt.HANDLE,
                              wt.DWORD, wt.BOOL, wt.DWORD)
    close = _signature(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
    query_image = _signature(kernel, "QueryFullProcessImageNameW", wt.BOOL,
                             wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
    times = _signature(kernel, "GetProcessTimes", wt.BOOL, wt.HANDLE,
                       *([ct.POINTER(wt.FILETIME)] * 4))
    wait = _signature(kernel, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE. GetProcessTimes'
    # exit timestamp is undefined while running, so use the process signal.
    process = open_process(0x101000, False, pid.value)
    if not process:
        raise OSError("process unavailable")
    try:
        image = ct.create_unicode_buffer(32768)
        size = wt.DWORD(len(image))
        created, exited, kernel_time, user_time = (wt.FILETIME() for _ in range(4))
        if not query_image(process, 0, image, ct.byref(size)):
            raise OSError("unverified process image")
        if not times(process, ct.byref(created), ct.byref(exited),
                     ct.byref(kernel_time), ct.byref(user_time)):
            raise OSError("unverified process lifetime")
        started = (created.dwHighDateTime << 32) | created.dwLowDateTime
        if not started or not image.value or wait(process, 0) != 0x102:
            raise OSError("incomplete process identity")
        app_id = _application_model_id(process) if package_identity else None
        title, dpi, minimized, maximized, bounds = "", None, False, False, None
        if details:
            text = ct.create_unicode_buffer(1024)
            read_title = _signature(user, "GetWindowTextW", ct.c_int,
                                    wt.HWND, wt.LPWSTR, ct.c_int)
            read_title(hwnd, text, len(text))
            title = text.value
            read_dpi = _signature(user, "GetDpiForWindow", wt.UINT, wt.HWND)
            dpi = read_dpi(hwnd) or None
        if details or placement:
            minimized = bool(_signature(user, "IsIconic", wt.BOOL, wt.HWND)(hwnd))
            maximized = bool(_signature(user, "IsZoomed", wt.BOOL, wt.HWND)(hwnd))
            if details and not minimized:
                bounds = _physical_bounds(hwnd)
        # Process and window can disappear during the native reads. Do not
        # return a partly mixed observation. Reusing a HWND in the same process
        # is still possible; a UIA element must also be re-resolved before effect.
        latest_pid = wt.DWORD()
        latest_name = ct.create_unicode_buffer(256)
        if (not times(process, ct.byref(created), ct.byref(exited),
                      ct.byref(kernel_time), ct.byref(user_time))
                or wait(process, 0) != 0x102
                or ((created.dwHighDateTime << 32) | created.dwLowDateTime) != started
                or process_id(hwnd, ct.byref(latest_pid)) != thread
                or latest_pid.value != pid.value or not visible(hwnd)
                or not classname(hwnd, latest_name, len(latest_name))
                or latest_name.value != name.value):
            raise OSError("window changed during observation")
        return WindowObservation(Window(Path(image.value), pid.value, handle,
                                        started, thread), name.value, title, dpi,
                                 minimized, maximized, bounds, app_id)
    finally:
        close(process)


def _packaged_window_identity(observation):
    item = observation.identity
    return json.dumps([observation.application_model_id, str(item.path), item.pid,
                       item.handle, item.process_started, item.thread_id], separators=(",", ":"))


def valid_calculator_display(value):
    return (type(value) is str and 1 <= len(value) <= 128 and value.isprintable()
            and any(ch in "0123456789" for ch in value))


def _calculator_proof_ids(result):
    ids = (result.get("root_id"), result.get("runtime_id"))
    if any(not isinstance(item, list) or not 1 <= len(item) <= 32
           or any(type(part) is not int for part in item) for item in ids):
        raise OSError("Calculator display identity unavailable")
    return tuple(tuple(item) for item in ids)


def parse_window_token(token):
    parts = token.split(".") if type(token) is str else ()
    if (len(parts) != 3 or any(not x.isascii() or not x.isdecimal() or len(x) > limit
                               for x, limit in zip(parts[:2], (12, 19), strict=True))
            or len(parts[2]) != 64 or any(x not in "0123456789abcdef" for x in parts[2])):
        raise ValueError("invalid window token")
    issued, handle = map(int, parts[:2])
    if not 0 < handle <= 0x7fffffffffffffff:
        raise ValueError("invalid window handle")
    return issued, handle, parts[2]


class ForegroundSwitchDeclined(OSError):
    """Windows declined activation and the original foreground was retained."""


def _activate_window_once(handle):
    activate = _signature(ct.windll.user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
    return bool(activate(handle))


def _show_window_state(handle, minimized):
    # SW_SHOWMINNOACTIVE / SW_SHOWNOACTIVATE: no explicit focus activation.
    show = _signature(ct.windll.user32, "ShowWindowAsync", wt.BOOL, wt.HWND, ct.c_int)
    if not show(wt.HWND(handle), 7 if minimized else 4):
        raise OSError("window placement request was not accepted")


def _window(handle):
    """The stage 06 browser path uses the same native identity source."""
    observed = _inspect_window(handle, browser_only=True, details=False)
    return observed.identity if observed is not None else None


def _enumerate_handles():
    handles = []
    callback_type = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    @callback_type
    def visit(handle, _):
        handles.append(handle)
        return True

    enumerate_windows = _signature(ct.windll.user32, "EnumWindows", wt.BOOL,
                                   callback_type, wt.LPARAM)
    if not enumerate_windows(visit, 0):
        raise OSError("incomplete window list")
    return tuple(handles)


def _foreground_handle():
    return _signature(ct.windll.user32, "GetForegroundWindow", wt.HWND)()


def _observe_desktop():
    before = _foreground_handle()
    windows = []
    complete = True
    for handle in _enumerate_handles():
        try:
            observed = _inspect_window(handle)
        except OSError:
            # Access-denied or vanished windows cannot be treated as absent.
            complete = False
            continue
        if observed is not None:
            windows.append(observed)
    after = _foreground_handle()
    foreground = None
    if before and before == after:
        candidate = next((item for item in windows if item.identity.handle == after), None)
        if candidate is not None:
            try:
                latest = _inspect_window(after)
                if (latest is not None and latest.identity == candidate.identity
                        and _foreground_handle() == after):
                    foreground = candidate.identity
                else:
                    complete = False
            except OSError:
                complete = False
        else:
            complete = False
    elif before != after:
        complete = False
    return DesktopObservation(tuple(windows), foreground, complete)


@dataclass(frozen=True)
class ControlObservation:
    runtime_id: tuple[int, ...]
    automation_id: str = field(repr=False)
    name: str = field(repr=False)
    control_type: str
    enabled: bool
    offscreen: bool
    password: bool
    patterns: tuple[str, ...]
    selection_label_digest: str = field(default="", repr=False)
    field_label_runtime_id: tuple[int, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class ControlTree:
    window: Window
    controls: tuple[ControlObservation, ...]
    complete: bool


_CONTROL_PATTERNS = frozenset(("invoke", "value", "select", "expand", "toggle"))
_CONTROL_OBSERVATION_LIFETIME = 30


@dataclass(frozen=True)
class ControlTarget:
    """Selected from a fresh, complete local observation; not authorization."""
    window: Window
    root_runtime_id: tuple[int, ...]
    control: ControlObservation
    pattern: str


def _control_identity(item):
    # RuntimeId alone is not durable. Include observed semantic identity, not
    # an arbitrary title lookup or a coordinate from a model.
    return (item.runtime_id, item.automation_id, item.name, item.control_type,
            item.selection_label_digest, item.field_label_runtime_id)


def _resolve_control(tree, target):
    if (not isinstance(target, ControlTarget) or not tree.complete
            or tree.window != target.window or not tree.controls
            or tree.controls[0].runtime_id != target.root_runtime_id
            or target.control.runtime_id == target.root_runtime_id):
        raise OSError("stale or incomplete control tree")
    candidates = [item for item in tree.controls
                  if item.runtime_id == target.control.runtime_id]
    if len(candidates) != 1:
        raise OSError("control absent or ambiguous")
    item = candidates[0]
    if (_control_identity(item) != _control_identity(target.control)
            or item.password or not item.enabled or item.offscreen
            or target.pattern not in _CONTROL_PATTERNS or target.pattern not in item.patterns
            or item.control_type in ("ControlType.Pane", "ControlType.Custom")
            or target.pattern == "select" and not item.name and not item.selection_label_digest):
        raise OSError("control identity or availability changed")
    return item


def select_control(tree, runtime_id, *, pattern):
    """Bind one supported control operation to a concrete observed child."""
    if type(pattern) is not str or pattern not in _CONTROL_PATTERNS:
        raise ValueError("unsupported control pattern")
    if not isinstance(tree, ControlTree) or not tree.complete or not tree.controls:
        raise OSError("complete control tree required")
    if (type(runtime_id) is not tuple or not 1 <= len(runtime_id) <= 64
            or any(type(part) is not int or not -(2**31) <= part < 2**31
                   for part in runtime_id)):
        raise ValueError("invalid runtime identity")
    items = [item for item in tree.controls if item.runtime_id == runtime_id]
    if len(items) != 1:
        raise OSError("control absent or ambiguous")
    target = ControlTarget(tree.window, tree.controls[0].runtime_id, items[0], pattern)
    _resolve_control(tree, target)
    return target


def _valid_selection_control_id(control_id):
    return (type(control_id) is str and 1 <= len(control_id) <= 128 and control_id.isascii()
            and all(ch.isalnum() or ch in "-_.:" for ch in control_id))


def bind_search_result(tree, label):
    return _bind_named_target(tree, label, "ControlType.ListItem", "select")


def _bind_named_target(tree, label, control_type, pattern):
    """Only an exact, unique visible control can be bound."""
    if not tree.complete or not tree.controls:
        raise OSError("incomplete control observation")
    if type(label) is not str or not 1 <= len(label) <= 256 or not label.isprintable():
        raise ValueError("exact result name required")

    def name_matches(item):
        if pattern == "value":
            if not item.field_label_runtime_id:
                return False
        elif item.name:
            return item.name == label
        parts = ",".join(map(str, item.runtime_id))
        if item.field_label_runtime_id:
            parts += "|" + ",".join(map(str, item.field_label_runtime_id))
        data = f"{tree.window.handle}:{tree.window.process_started}:{parts}:{label}".encode()
        return bool(item.selection_label_digest and sha256(data).hexdigest() == item.selection_label_digest)

    matches = [item for item in tree.controls[1:]
               if item.control_type == control_type and name_matches(item)]
    if len(matches) != 1:
        raise OSError("search result absent or ambiguous")
    item = matches[0]
    if (not _valid_selection_control_id(item.automation_id)
            or sum(candidate.automation_id == item.automation_id for candidate in tree.controls[1:]) != 1):
        raise OSError("selection control id absent or ambiguous")
    return select_control(tree, item.runtime_id, pattern=pattern)


# UIA starts read-only. An explicit typed selection uses the same observed root
# and awaits the existing Core effect gate. The model never supplies an HWND. Discovery
# never reads control values. Traversal and subprocess duration are bounded.
_UIA_READ = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$request = [Console]::ReadLine() | ConvertFrom-Json
$process = [Diagnostics.Process]::GetProcessById([int]$request.pid)
try {
    if ($process.HasExited -or $process.StartTime.ToFileTimeUtc() -ne [long]$request.process_started) {
        throw 'wrong process lifetime'
    }
    $root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$request.handle)
    if ($null -eq $root -or $root.Current.ProcessId -ne $request.pid) { throw 'wrong root' }
    function SelectionLabelDigest([string]$label, [string]$runtime) {
        if ([string]::IsNullOrWhiteSpace($label)) { return '' }
        $data = [Text.Encoding]::UTF8.GetBytes("$($request.handle):$($request.process_started):$($runtime):$label")
        $hasher = [Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($hasher.ComputeHash($data)).Replace('-', '').ToLowerInvariant() }
        finally { $hasher.Dispose() }
    }
    function ReadFieldLabel($info, [string]$runtime) {
        # LabeledBy is a separate UIA element, never the Edit's Name or Value.
        $label = $info.LabeledBy
        if ($null -eq $label) { return }
        $labelInfo = $label.Current
        $editable = $null
        if ($labelInfo.ProcessId -ne $request.pid -or $labelInfo.IsPassword -or $labelInfo.IsOffscreen -or
            $labelInfo.ControlType -ne [Windows.Automation.ControlType]::Text -or
            $label.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$editable) -or
            $label.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern, [ref]$editable)) { return }
        $labelId = @($label.GetRuntimeId())
        $rootId = $root.GetRuntimeId() -join ','
        $walker = [Windows.Automation.TreeWalker]::RawViewWalker
        $parent = $label
        for ($i = 0; $i -lt 32; $i++) {
            $parent = $walker.GetParent($parent)
            if ($null -eq $parent) { return }
            if (($parent.GetRuntimeId() -join ',') -ceq $rootId) {
                $name = [string]$label.Current.Name
                if ($name.Length -gt 256) { return }
                $digest = SelectionLabelDigest $name "$runtime|$($labelId -join ',')"
                if ($digest) { return @{ digest=$digest; id=$labelId } }
                return
            }
        }
    }
    if ($null -ne $request.notepad_path) {
        Add-Type -Name TooltipPointer -Namespace JarvisInterop -MemberDefinition '
            [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
            public struct Point { public int X; public int Y; }
            [System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
            [System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr value);
            [System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool GetPhysicalCursorPos(out Point point);'
        $beforeDpi = [JarvisInterop.TooltipPointer]::SetThreadDpiAwarenessContext([IntPtr](-4))
        if ($beforeDpi -eq [IntPtr]::Zero) { throw 'DPI unavailable' }
        try {
            function PointOnSelectedTab($root) {
                if ([JarvisInterop.TooltipPointer]::GetForegroundWindow().ToInt64() -ne [long]$request.handle) {
                    throw 'Notepad is not foreground'
                }
                $point = New-Object JarvisInterop.TooltipPointer+Point
                if (-not [JarvisInterop.TooltipPointer]::GetPhysicalCursorPos([ref]$point)) { throw 'pointer unavailable' }
                $condition = [Windows.Automation.PropertyCondition]::new(
                    [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::TabItem)
                $tabs = $root.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
                if ($tabs.Count -gt 200) { throw 'incomplete tab observation' }
                $found = $null
                foreach ($tab in $tabs) {
                    $state = $tab.Current
                    if ($state.ProcessId -ne $request.pid -or $state.IsOffscreen -or
                        -not $state.BoundingRectangle.Contains([Windows.Point]::new($point.X, $point.Y))) { continue }
                    $selection = $null
                    if ($tab.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$selection) -and
                        $selection.Current.IsSelected) {
                        if ($null -ne $found) { throw 'ambiguous selected tab' }
                        $found = $tab
                    }
                }
                if ($null -eq $found -or [JarvisInterop.TooltipPointer]::GetForegroundWindow().ToInt64() -ne [long]$request.handle) {
                    throw 'pointer is not on the selected Notepad tab'
                }
                return $found
            }
            $tab = PointOnSelectedTab $root
            $tabId = @($tab.GetRuntimeId())
            $rootId = @($root.GetRuntimeId())
            $condition = [Windows.Automation.PropertyCondition]::new(
                [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::ToolTip)
            $tip = $null
            foreach ($candidate in $root.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
                $info = $candidate.Current
                if ($info.ProcessId -ne $request.pid -or $info.IsOffscreen -or $info.IsPassword) { continue }
                if ($null -ne $tip) { throw 'ambiguous Notepad tooltip' }
                $tip = $candidate
            }
            if ($null -eq $tip) { throw 'Notepad path tooltip is not visible' }
            $tipId = @($tip.GetRuntimeId())
            $matched = [string]::Equals($tip.Current.Name, [string]$request.notepad_path, [StringComparison]::Ordinal)
            $after = PointOnSelectedTab $root
            $current = [Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$request.handle)
            if ($process.HasExited -or $null -eq $current -or $current.Current.ProcessId -ne $request.pid -or
                ($current.GetRuntimeId() -join ',') -cne ($rootId -join ',') -or
                ($after.GetRuntimeId() -join ',') -cne ($tabId -join ',') -or
                $tip.Current.IsOffscreen -or
                -not [string]::Equals($tip.Current.Name, [string]$request.notepad_path, [StringComparison]::Ordinal)) {
                $matched = $false
            }
            @{matched=$matched;root_id=$rootId;tab_id=$tabId;tooltip_id=$tipId} | ConvertTo-Json -Depth 3 -Compress
            return
        } finally { [void][JarvisInterop.TooltipPointer]::SetThreadDpiAwarenessContext($beforeDpi) }
    }
    $calculator = $null -ne $request.calculator_label -or $request.calculator_display -eq $true
    $calculatorMatches = 0
    $calculatorResult = $null
    $buttonMatches = 0
    $calculatorButton = $null
    $calculatorApply = $null -ne $request.foreground
    $walker = if ($calculator -or $calculatorApply) { [Windows.Automation.TreeWalker]::RawViewWalker }
              else { [Windows.Automation.TreeWalker]::ControlViewWalker }
    $queue = [Collections.Generic.Queue[Windows.Automation.AutomationElement]]::new()
    $queue.Enqueue($root)
    $controls = [Collections.Generic.List[object]]::new()
    $chosen = $null
    $matches = 0
    $peer = $null
    $peerMatches = 0
    $complete = $true
    $visited = 0
    while ($queue.Count -gt 0) {
        if ($visited -ge 256) { $complete = $false; break }
        $element = $queue.Dequeue()
        $visited++
        $current = $element.Current
        if ($current.ProcessId -ne $request.pid) { $complete = $false; continue }
        if ($calculator) {
            if ($null -ne $request.calculator_digit -and
                $current.AutomationId -ceq ('num' + $request.calculator_digit + 'Button')) {
                $buttonMatches++
                $invoke = $null
                if ($current.ControlType.ProgrammaticName -ceq 'ControlType.Button' -and
                    $current.IsEnabled -and -not $current.IsOffscreen -and -not $current.IsPassword -and
                    $element.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$invoke)) {
                    $calculatorButton = $element
                }
            }
            if ($current.AutomationId -ceq 'CalculatorResults') {
                $calculatorMatches++
                if (-not $current.IsPassword -and -not $current.IsOffscreen -and
                    $current.ControlType.ProgrammaticName -ceq 'ControlType.Text') {
                    $calculatorResult = $element
                }
            }
        } else {
            $password = [bool]$current.IsPassword
            $patterns = @()
            $knownPatterns = @{
                invoke = [Windows.Automation.InvokePattern]::Pattern
                value = [Windows.Automation.ValuePattern]::Pattern
                select = [Windows.Automation.SelectionItemPattern]::Pattern
                expand = [Windows.Automation.ExpandCollapsePattern]::Pattern
                toggle = [Windows.Automation.TogglePattern]::Pattern
            }
            foreach ($kind in $knownPatterns.Keys) {
                $supported = $null
                if ($element.TryGetCurrentPattern($knownPatterns[$kind], [ref]$supported)) {
                    $patterns += $kind
                }
            }
            $runtimeId = @($element.GetRuntimeId())
            if ($null -ne $request.selection -and $current.AutomationId -ceq $request.selection.automation_id) {
                $matches++
            }
            if ($null -ne $request.selection -and
                ($runtimeId -join ',') -ceq ($request.selection.runtime_id -join ',')) {
                if ($null -ne $chosen) { throw 'ambiguous selection' }
                $chosen = $element
            }
            if ($null -ne $request.peer) {
                if ($current.AutomationId -ceq $request.peer.automation_id) { $peerMatches++ }
                if (($runtimeId -join ',') -ceq ($request.peer.runtime_id -join ',')) {
                    if ($null -ne $peer) { throw 'ambiguous second field' }
                    $peer = $element
                }
            }
            $controlType = [string]$current.ControlType.ProgrammaticName
            # UIA proxies can expose editable text as the Name of a generic pane.
            $nameAllowed = -not $password -and $patterns.Count -gt 0 -and
                $patterns -cnotcontains 'value' -and
                @('ControlType.Pane', 'ControlType.Custom', 'ControlType.Edit', 'ControlType.Document') -cnotcontains $controlType
            # Explorer can expose proxies without a programmatic type. Keep
            # their identity for ambiguity checks, but never make them actionable.
            if ([string]::IsNullOrEmpty($controlType)) {
                $nameAllowed = $false
                $patterns = @()
            }
            $labelDigest = ''
            $fieldLabelId = @()
            if (-not $password -and -not $nameAllowed -and $controlType -ceq 'ControlType.ListItem' -and
                $patterns -ccontains 'select') {
                # File-list proxies expose a usable label and also ValuePattern.
                # Bind the exact label locally without emitting the readable name.
                $labelDigest = SelectionLabelDigest ([string]$current.Name) ($runtimeId -join ',')
            } elseif (-not $password -and $controlType -ceq 'ControlType.Edit' -and
                      $patterns -ccontains 'value') {
                $fieldLabel = ReadFieldLabel $current ($runtimeId -join ',')
                if ($null -ne $fieldLabel) {
                    $labelDigest = $fieldLabel.digest
                    $fieldLabelId = @($fieldLabel.id)
                }
            }
            if (-not $calculatorApply) { $controls.Add(@{
                runtime_id = $runtimeId
                automation_id = $(if ($password) { '' } else { [string]$current.AutomationId })
                name = $(if ($nameAllowed) { [string]$current.Name } else { '' })
                control_type = $controlType
                selection_label_digest = $labelDigest
                field_label_runtime_id = $fieldLabelId
                enabled = [bool]$current.IsEnabled
                offscreen = [bool]$current.IsOffscreen
                password = $password
                patterns = @($patterns)
            }) }
        }
        $child = $walker.GetFirstChild($element)
        while ($null -ne $child) {
            if ($visited + $queue.Count -ge 256) { $complete = $false; break }
            $queue.Enqueue($child)
            $child = $walker.GetNextSibling($child)
        }
    }
    if ($process.HasExited -or $root.Current.ProcessId -ne $request.pid) {
        throw 'process changed'
    }
    if ($calculator) {
        $rootId = @($root.GetRuntimeId())
        $verified = $false
        $resultId = @()
        $display = $null
        if ($complete -and $calculatorMatches -eq 1 -and $null -ne $calculatorResult) {
            $result = $calculatorResult.Current
            if ($result.ProcessId -eq $request.pid -and -not $result.IsPassword -and -not $result.IsOffscreen -and
                $result.AutomationId -ceq 'CalculatorResults' -and
                $result.ControlType.ProgrammaticName -ceq 'ControlType.Text') {
                $resultId = @($calculatorResult.GetRuntimeId())
                $verified = [string]::Equals($result.Name, [string]$request.calculator_label,
                                             [StringComparison]::Ordinal)
                if ($request.calculator_display -eq $true -and ([string]$result.Name).Length -le 128) {
                    $display = [string]$result.Name
                }
            }
        }
        $currentRoot = [Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$request.handle)
        if ($process.HasExited -or $null -eq $currentRoot -or $currentRoot.Current.ProcessId -ne $request.pid -or
            ($currentRoot.GetRuntimeId() -join ',') -cne ($rootId -join ',')) { throw 'calculator root changed' }
        $buttonId = @()
        if ($complete -and $buttonMatches -eq 1 -and $null -ne $calculatorButton) {
            $buttonId = @($calculatorButton.GetRuntimeId())
        }
        @{complete=$complete; matches=$calculatorMatches; matched=$verified; root_id=$rootId; runtime_id=$resultId;
          button_matches=$buttonMatches; button_id=$buttonId; display=$display} |
            ConvertTo-Json -Depth 4 -Compress
        return
    }
    if ($null -ne $request.selection) {
        if (-not $complete -or $matches -ne 1 -or $null -eq $chosen -or
            ($root.GetRuntimeId() -join ',') -cne ($request.selection.root_id -join ',')) {
            throw 'incomplete or stale selection'
        }
        Add-Type -Name Foreground -Namespace JarvisInterop -MemberDefinition '
            [System.Runtime.InteropServices.DllImport("user32.dll")]
            public static extern System.IntPtr GetForegroundWindow();
            [System.Runtime.InteropServices.DllImport("user32.dll")]
            public static extern System.IntPtr GetAncestor(System.IntPtr hwnd, uint flags);
            [System.Runtime.InteropServices.DllImport("user32.dll")]
            public static extern uint GetWindowThreadProcessId(System.IntPtr hwnd, out uint pid);'
        function ForegroundIsCurrent {
            $actual = [JarvisInterop.Foreground]::GetForegroundWindow()
            if (-not $calculatorApply) { return ($actual.ToInt64() -eq [long]$request.handle) }
            if ($actual.ToInt64() -ne [long]$request.foreground.handle) { return $false }
            [uint32]$owner = 0
            $thread = [JarvisInterop.Foreground]::GetWindowThreadProcessId($actual, [ref]$owner)
            if ($owner -ne $request.foreground.pid -or $thread -ne $request.foreground.thread_id -or
                [JarvisInterop.Foreground]::GetAncestor([IntPtr][long]$request.handle, 2) -ne $actual) {
                return $false
            }
            $foregroundProcess = [Diagnostics.Process]::GetProcessById([int]$owner)
            try {
                return (-not $foregroundProcess.HasExited -and
                    $foregroundProcess.StartTime.ToFileTimeUtc() -eq [long]$request.foreground.process_started)
            } finally { $foregroundProcess.Dispose() }
        }
        function ControlIsCurrent($control, $binding) {
            $info = $control.Current
            if ($info.IsPassword) { return $false }
            $runtime = $control.GetRuntimeId() -join ','
            $labelMatches = ($calculatorApply -or $binding.pattern -ceq 'value' -or $info.Name -ceq $binding.name)
            if ($binding.pattern -ceq 'select' -and $binding.selection_label_digest) {
                $labelMatches = (SelectionLabelDigest ([string]$info.Name) $runtime) -ceq $binding.selection_label_digest
            } elseif ($binding.pattern -ceq 'value' -and $binding.field_label_runtime_id.Count -gt 0) {
                $fieldLabel = ReadFieldLabel $info $runtime
                $labelMatches = ($null -ne $fieldLabel -and $fieldLabel.digest -ceq $binding.selection_label_digest -and
                    ($fieldLabel.id -join ',') -ceq ($binding.field_label_runtime_id -join ','))
            }
            return ($info.ProcessId -eq $request.pid -and
                $runtime -ceq ($binding.runtime_id -join ',') -and
                $info.AutomationId -ceq $binding.automation_id -and
                $info.ControlType.ProgrammaticName -ceq $binding.control_type -and
                $labelMatches -and
                ($binding.pattern -ceq 'read_calculator' -or $info.IsEnabled) -and -not $info.IsOffscreen -and -not $info.IsPassword)
        }
        if ($null -ne $request.peer -and
            ($null -eq $peer -or $peerMatches -ne 1 -or
             ($request.peer.runtime_id -join ',') -ceq ($request.selection.runtime_id -join ',') -or
             ($request.peer.root_id -join ',') -cne ($request.selection.root_id -join ',') -or
             ($request.peer.pattern -cne 'value' -and -not $calculatorApply) -or
             @('value', 'invoke') -cnotcontains $request.selection.pattern)) {
            throw 'incomplete or mismatched form'
        }
        if ($calculatorApply -and
            ($null -eq $peer -or $request.selection.pattern -cne 'invoke' -or
             $request.selection.automation_id -cnotmatch '^num[0-9]Button$' -or
             $request.selection.control_type -cne 'ControlType.Button' -or
             $request.peer.pattern -cne 'read_calculator' -or
             $request.peer.automation_id -cne 'CalculatorResults' -or
             $request.peer.control_type -cne 'ControlType.Text')) { throw 'invalid Calculator scope' }
        function ReadWindowRoot {
            return [Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$request.handle)
        }
        function SelectionIsCurrent {
            if ($process.HasExited -or
                -not (ForegroundIsCurrent) -or
                -not (ControlIsCurrent $chosen $request.selection) -or
                ($null -ne $request.peer -and -not (ControlIsCurrent $peer $request.peer))) {
                return $false
            }
            $currentRoot = ReadWindowRoot
            return ($null -ne $currentRoot -and $currentRoot.Current.ProcessId -eq $request.pid -and
                ($currentRoot.GetRuntimeId() -join ',') -ceq ($request.selection.root_id -join ',') -and
                -not $process.HasExited -and
                (ForegroundIsCurrent))
        }
        function SelectionCanApply {
            return ((SelectionIsCurrent) -and
                [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -lt [long]$request.selection.expires_at)
        }
        if (-not (SelectionCanApply)) { throw 'selection changed or expired before admission' }
        $pattern = $null
        $resultPattern = $null
        function ReadResult {
            if ($calculatorApply) { return [string]$peer.Current.Name }
            return [string]$resultPattern.Current.Value
        }
        if ($request.selection.pattern -ceq 'value') {
            if (-not $chosen.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern) -or
                ($pattern.Current.IsReadOnly -and -not $request.copy_field)) {
                throw 'editable field unavailable'
            }
            $peerPattern = $null
            if ($null -ne $request.peer -and
                (-not $peer.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$peerPattern) -or
                 $peerPattern.Current.IsReadOnly)) { throw 'second editable field unavailable' }
            # Hold only the inspected controls' local values across admission.
            # Changed window or control identity is already checked separately.
            $beforeField = [string]$pattern.Current.Value
            if ($null -ne $peerPattern) { $beforePeer = [string]$peerPattern.Current.Value }
        } elseif ($request.selection.pattern -ceq 'invoke') {
            if ($null -eq $peer -or
                (-not $calculatorApply -and
                 -not $peer.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$resultPattern)) -or
                -not $chosen.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
                throw 'button or observable result unavailable'
            }
            $beforeResult = ReadResult
            if ($beforeResult -ceq $request.peer.text) { throw 'result already present' }
        } elseif ($request.selection.pattern -ceq 'select') {
            if (-not $chosen.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
                throw 'selection pattern unavailable'
            }
        } elseif ($request.selection.pattern -ceq 'expand') {
            if ($chosen.Current.ControlType -ne [Windows.Automation.ControlType]::MenuItem -or
                -not $chosen.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pattern) -or
                $pattern.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::LeafNode) {
                throw 'expandable menu unavailable'
            }
        } elseif ($request.selection.pattern -ceq 'toggle') {
            if ($chosen.Current.ControlType -ne [Windows.Automation.ControlType]::CheckBox -or
                -not $chosen.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$pattern) -or
                $pattern.Current.ToggleState -eq [Windows.Automation.ToggleState]::Indeterminate) {
                throw 'checkbox toggle unavailable'
            }
        } else { throw 'unsupported typed action' }
        [Console]::WriteLine('READY')
        [Console]::Out.Flush()
        if ([Console]::ReadLine() -cne 'APPLY' -or -not (SelectionCanApply)) {
            throw 'selection not admitted or target changed'
        }
        if ($request.selection.pattern -ceq 'value') {
            function WriteField($fieldPattern, $expectedText, $observedText) {
                if (-not (SelectionCanApply)) { throw 'target changed or expired before write' }
                $field = $fieldPattern.Current
                if ($field.IsReadOnly -or $field.Value -cne $observedText) {
                    throw 'field changed since preparation'
                }
                if ($field.Value -cne $expectedText) {
                    if (-not (SelectionCanApply)) { throw 'target changed or expired before write' }
                    $fieldPattern.SetValue([string]$expectedText)
                }
                if (-not (SelectionIsCurrent) -or $fieldPattern.Current.Value -cne $expectedText) {
                    throw 'write outcome unverified'
                }
            }
            if ($null -ne $peerPattern) {
                $peerState = $peerPattern.Current
                if ($peerState.IsReadOnly -or $peerState.Value -cne $beforePeer) {
                    throw 'second field changed since preparation'
                }
            }
            if ($request.copy_field) {
                if (-not (SelectionCanApply) -or $null -eq $peerPattern) { throw 'copy target unavailable' }
                $sourceValue = [string]$pattern.Current.Value
                if ($sourceValue.Length -lt 1 -or $sourceValue.Length -gt 512 -or
                    $sourceValue -match '[\p{Cc}\p{Zl}\p{Zp}]') { throw 'unsupported source value' }
                if ($sourceValue -cne $beforeField -or $pattern.Current.Value -cne $sourceValue) {
                    throw 'source changed before copy'
                }
                WriteField $peerPattern $sourceValue $beforePeer
                if ($pattern.Current.Value -cne $sourceValue -or -not (SelectionIsCurrent)) {
                    throw 'copy source changed'
                }
            } else {
                WriteField $pattern $request.selection.text $beforeField
                if ($null -ne $peerPattern) {
                    WriteField $peerPattern $request.peer.text $beforePeer
                    if ($pattern.Current.Value -cne $request.selection.text -or -not (SelectionIsCurrent)) {
                        throw 'earlier field changed during form write'
                    }
                }
            }
        } elseif ($request.selection.pattern -ceq 'invoke') {
            $currentResult = ReadResult
            if ($currentResult -ceq $request.peer.text -or
                ($calculatorApply -and $currentResult -cne $beforeResult) -or -not (SelectionCanApply)) {
                throw 'button target or result changed before invoke'
            }
            $pattern.Invoke()
            $elapsed = [Diagnostics.Stopwatch]::StartNew()
            while ($true) {
                if (-not (SelectionIsCurrent)) { throw 'button outcome unverified' }
                if ((ReadResult) -ceq $request.peer.text -and (SelectionIsCurrent)) { break }
                if ($elapsed.ElapsedMilliseconds -ge 800) { throw 'button outcome unverified' }
                Start-Sleep -Milliseconds 25
            }
        } elseif ($request.selection.pattern -ceq 'expand') {
            if ($pattern.Current.ExpandCollapseState -ne [Windows.Automation.ExpandCollapseState]::Expanded) {
                if (-not (SelectionCanApply)) { throw 'menu changed or expired before expand' }
                $pattern.Expand()
            }
            if (-not (SelectionIsCurrent) -or
                $pattern.Current.ExpandCollapseState -ne [Windows.Automation.ExpandCollapseState]::Expanded) {
                throw 'menu outcome unverified'
            }
        } elseif ($request.selection.pattern -ceq 'toggle') {
            $expected = [Windows.Automation.ToggleState]::On
            $before = $pattern.Current.ToggleState
            if ($before -eq [Windows.Automation.ToggleState]::Indeterminate) {
                throw 'checkbox state ambiguous'
            }
            if ($before -ne $expected) {
                if (-not (SelectionCanApply) -or $pattern.Current.ToggleState -ne $before) {
                    throw 'checkbox changed or expired before click'
                }
                $pattern.Toggle()
            }
            if (-not (SelectionIsCurrent) -or $pattern.Current.ToggleState -ne $expected) {
                throw 'checkbox outcome unverified'
            }
        } else {
            if (-not $pattern.Current.IsSelected) {
                if (-not (SelectionCanApply)) { throw 'target changed or expired before selection' }
                $pattern.Select()
            }
            if (-not (SelectionIsCurrent) -or -not $pattern.Current.IsSelected) {
                throw 'selection outcome unverified'
            }
        }
        [Console]::WriteLine('VERIFIED')
    } else {
        @{controls=@($controls.ToArray()); complete=$complete} | ConvertTo-Json -Depth 5 -Compress
    }
} finally { $process.Dispose() }
"""


_NOTEPAD_OPEN = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.Encoding]::UTF8
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$q=[Console]::ReadLine() | ConvertFrom-Json
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] > $null
[Windows.System.Launcher,Windows.System,ContentType=WindowsRuntime] > $null
[Windows.System.LauncherOptions,Windows.System,ContentType=WindowsRuntime] > $null
$convert=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $parameters=$_.GetParameters()
    $_.Name -ceq 'AsTask' -and $_.IsGenericMethodDefinition -and $parameters.Length -eq 1 -and
    $parameters[0].ParameterType.IsGenericType -and $parameters[0].ParameterType.GetGenericTypeDefinition().Name -ceq 'IAsyncOperation`1'
}
if (@($convert).Count -ne 1) { throw 'WinRT binding unavailable' }
function Await($operation,[Type]$kind) {
    $task=$convert.MakeGenericMethod($kind).Invoke($null,@($operation))
    if (-not $task.Wait(6000)) { throw 'WinRT handoff timeout' }
    return $task.Result
}
$file=Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync([string]$q.path)) ([Windows.Storage.StorageFile])
if (-not [string]::Equals($file.Path, [string]$q.path, [StringComparison]::OrdinalIgnoreCase)) { throw 'wrong file' }
$options=[Windows.System.LauncherOptions]::new()
$options.TargetApplicationPackageFamilyName='Microsoft.WindowsNotepad_8wekyb3d8bbwe'
$options.DisplayApplicationPicker=$false
@{opened=(Await ([Windows.System.Launcher]::LaunchFileAsync($file,$options)) ([bool]))} | ConvertTo-Json -Compress
"""


def _handoff_notepad(path):
    """Use the fixed Windows Notepad package, not the user's default handler."""
    try:
        result = subprocess.run(
            [str(_system_powershell()), "-NoProfile", "-NonInteractive", "-Command", _NOTEPAD_OPEN],
            input=json.dumps({"path": str(path)}) + "\n",
            capture_output=True, encoding="utf-8", errors="strict",
            timeout=14, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return json.loads(result.stdout.lstrip("\ufeff")).get("opened") is True
    except (subprocess.SubprocessError, UnicodeError, ValueError, AttributeError):
        raise OSError("Notepad handoff unavailable") from None


def _uia_read(window, *, calculator_label=None, calculator_digit=None, calculator_display=False, notepad_path=None):
    _require_window_identity(window)
    request = {"handle": window.handle, "pid": window.pid,
               "process_started": window.process_started}
    if calculator_label is not None:
        request["calculator_label"] = calculator_label
    if calculator_digit is not None:
        request["calculator_digit"] = calculator_digit
    if calculator_display:
        request["calculator_display"] = True
    if notepad_path is not None:
        request["notepad_path"] = notepad_path
    try:
        result = subprocess.run(
            [str(_system_powershell()), "-NoProfile", "-NonInteractive",
             "-Command", _UIA_READ],
            input=json.dumps(request) + "\n",
            capture_output=True, encoding="utf-8", errors="strict",
            timeout=12, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return json.loads(result.stdout.lstrip("\ufeff"))
    except (subprocess.SubprocessError, UnicodeError, ValueError):
        raise OSError("UI Automation observation unavailable") from None


def _control_target_identity(target):
    window, item = target.window, target.control
    return json.dumps([str(window.path), window.pid, window.handle, window.process_started,
                       window.thread_id, target.root_runtime_id, item.runtime_id,
                       item.automation_id, item.control_type, item.name, item.selection_label_digest,
                       item.field_label_runtime_id, target.pattern],
                      separators=(",", ":"))


def _selection_token(target, issued):
    identity = f"{issued}:{_control_target_identity(target)}"
    return f"{issued}." + sha256(identity.encode("utf-8")).hexdigest()


def _field_payload(target, text):
    item = target.control
    return {"root_id": target.root_runtime_id, "runtime_id": item.runtime_id,
            "automation_id": item.automation_id, "control_type": item.control_type,
            "name": item.name, "pattern": target.pattern, "text": text,
            "selection_label_digest": item.selection_label_digest,
            "field_label_runtime_id": item.field_label_runtime_id}


def _uia_apply(target, admit, *, expires_at, text=None, peer=None, peer_text=None,
               copy_field=False, foreground=None):
    """Prepare scoped controls, then authorize and verify the local effect."""
    window = target.window
    _require_window_identity(window)
    request = {"handle": window.handle, "pid": window.pid, "process_started": window.process_started,
               "selection": {**_field_payload(target, text), "expires_at": expires_at}}
    if foreground is not None:
        _require_window_identity(foreground)
        if (copy_field or target.pattern != "invoke" or peer is None or peer.pattern != "read_calculator"):
            raise OSError("invalid Calculator control scope")
        request["foreground"] = {key: getattr(foreground, key)
                                 for key in ("handle", "pid", "thread_id", "process_started")}
    # These identities are only used as input to the existing Core target digest.
    identity = _control_target_identity(target)
    if peer is not None:
        if (peer.window != window or peer.root_runtime_id != target.root_runtime_id
                or peer.control.runtime_id == target.control.runtime_id
                or target.pattern not in ("value", "invoke")
                or peer.pattern != ("read_calculator" if foreground is not None else "value")):
            raise OSError("form requires distinct fields in one observed window")
        request["peer"] = _field_payload(peer, peer_text)
        request["copy_field"] = copy_field
        identity = json.dumps([identity, _control_target_identity(peer)], separators=(",", ":"))
    if foreground is not None:
        identity = json.dumps([request["foreground"], identity], separators=(",", ":"))
    child = subprocess.Popen(
        [str(_system_powershell()), "-NoProfile", "-NonInteractive", "-Command", _UIA_READ],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)

    def reply():
        line = Queue(maxsize=1)
        Thread(target=lambda: line.put(child.stdout.readline()), daemon=True).start()
        return line.get(timeout=12).strip().lstrip("\ufeff")

    try:
        child.stdin.write(json.dumps(request) + "\n")
        child.stdin.flush()
        if (reply() != "READY" or time() >= expires_at
                or not admit(identity) or time() >= expires_at):
            raise OSError("selection not ready or admitted")
        child.stdin.write("APPLY\n")
        child.stdin.flush()
        if reply() != "VERIFIED" or child.wait(timeout=3) != 0:
            raise OSError("selection not verified")
        return identity
    except (Empty, subprocess.SubprocessError) as error:
        raise OSError("selection observation unavailable") from error
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
        child.stdin.close()
        child.stdout.close()


def _parse_controls(window, payload):
    if (type(payload) is not dict or type(payload.get("complete")) is not bool
            or type(payload.get("controls")) is not list
            or not 1 <= len(payload["controls"]) <= 256):
        raise OSError("invalid UI Automation observation")
    controls = []
    ids = set()
    for row in payload["controls"]:
        if type(row) is not dict:
            raise OSError("invalid control observation")
        runtime_id = row.get("runtime_id")
        patterns = row.get("patterns")
        digest = row.get("selection_label_digest", "")
        if (type(runtime_id) is not list or not runtime_id or len(runtime_id) > 64
                or any(type(part) is not int or not -(2**31) <= part < 2**31
                       for part in runtime_id)
                or type(patterns) is not list
                or any(type(part) is not str or part not in _CONTROL_PATTERNS for part in patterns)
                or len(set(patterns)) != len(patterns)
                or any(type(row.get(key)) is not str for key in (
                    "automation_id", "name", "control_type"))
                or any(type(row.get(key)) is not bool for key in (
                    "enabled", "offscreen", "password"))):
            raise OSError("invalid control observation")
        field_label = row.get("field_label_runtime_id", [])
        if (type(field_label) is not list or len(field_label) > 64 or
                any(type(part) is not int or not -(2**31) <= part < 2**31 for part in field_label)):
            raise OSError("invalid field label identity")
        label_type, label_pattern = ("ControlType.Edit", "value") if field_label else ("ControlType.ListItem", "select")
        if type(digest) is not str or field_label and not digest or digest and (
                len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest)
                or row["password"] or row["control_type"] != label_type
                or label_pattern not in patterns or row["name"]):
            raise OSError("invalid private selection identity")
        identity = tuple(runtime_id)
        if identity in ids:
            raise OSError("ambiguous control identity")
        ids.add(identity)
        if row["password"] and (row["name"] or row["automation_id"]):
            raise OSError("private control metadata rejected")
        # Do not expose ambiguous proxy labels or input values as control names.
        name = (row["name"] if patterns and "value" not in patterns and row["control_type"] not in
                ("ControlType.Pane", "ControlType.Custom", "ControlType.Edit", "ControlType.Document")
                else "")
        control_type = row["control_type"]
        if not control_type:
            if not controls:
                raise OSError("untyped UI Automation root")
            name, patterns = "", ()
            control_type = "ControlType.Unknown"
        controls.append(ControlObservation(identity, row["automation_id"], name,
                        control_type, row["enabled"], row["offscreen"],
                        row["password"], tuple(patterns), digest, tuple(field_label)))
    return ControlTree(window, tuple(controls), payload["complete"])


def _observe_controls(window):
    _require_window_identity(window)
    before = _inspect_window(window.handle, details=False)
    if before is None or before.identity != window:
        raise OSError("target window changed")
    result = _parse_controls(window, _uia_read(window))
    after = _inspect_window(window.handle, details=False)
    if after is None or after.identity != window:
        raise OSError("target window changed during UI Automation observation")
    return result


_VOLUME_WAIT_MS = 2500
_portable_volume_lock = Lock()


@contextmanager
def desktop_effect_reservation():
    """Keep the existing fail-fast reservation for desktop effects."""
    if not hasattr(ct, "windll"):
        yield True
        return
    with _windows_effect_reservation(r"LocalJarvisV3.ActiveDesktopEffect", wait_ms=0) as acquired:
        yield acquired


@contextmanager
def volume_effect_reservation():
    """Serialize read, write and readback on the default output across Windows Workers."""
    if hasattr(ct, "windll"):
        with _windows_effect_reservation(r"Local\JarvisV3.ActiveOutputVolumeEffect",
                                         wait_ms=_VOLUME_WAIT_MS) as acquired:
            yield acquired
        return
    # The product runs on Windows; preserve thread serialization for portable fixtures.
    acquired = _portable_volume_lock.acquire(timeout=_VOLUME_WAIT_MS / 1000)
    try:
        yield acquired
    finally:
        if acquired:
            _portable_volume_lock.release()


@contextmanager
def _windows_effect_reservation(name, *, wait_ms):
    kernel = ct.windll.kernel32
    create = _signature(kernel, "CreateMutexW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
    wait = _signature(kernel, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
    release = _signature(kernel, "ReleaseMutex", wt.BOOL, wt.HANDLE)
    close = _signature(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
    handle = create(None, False, name)
    if not handle:
        yield False
        return
    try:
        status = wait(handle, wait_ms)
        try:
            yield status == 0
        finally:
            if status in (0, 0x80):  # Abandoned also grants ownership, but is not safe to use.
                release(handle)
    finally:
        close(handle)


class WindowsDevice:
    def read_level(self, capability):
        if capability == "pc.set_volume":
            return Level(*endpoint())
        if capability == "pc.set_brightness":
            return _panel()
        raise ValueError("unknown device")

    def write_level(self, capability, target, value):
        if capability == "pc.set_volume":
            endpoint(expected=target, level=value)
        elif capability == "pc.set_brightness":
            _panel(target=target, level=value)
        else:
            raise ValueError("unknown device")

    def application(self, app):
        paths = installation_paths(app)
        installed = [p for p in paths if p.is_file() and p.resolve(strict=True) == p]
        return installed[0] if len(installed) == 1 else None

    def windows(self, path):
        matches = []
        for handle in _enumerate_handles():
            window = _window(handle)
            if window and window.path == path:
                matches.append(window)
        return tuple(matches)

    def observe_desktop(self):
        """Read-only, local observation; not permission to select or act."""
        return _observe_desktop()

    @staticmethod
    def _packaged_target(app, handle, *, observe_hosted):
        expected = PACKAGED_APPLICATIONS.get(app)
        if expected is None or not handle:
            raise OSError("no supported window")
        frame = _inspect_window(handle, details=False, package_identity=True)
        if frame is not None and frame.application_model_id == expected:
            return frame, frame.identity
        if (not observe_hosted or app != "calculator" or frame is None
                or frame.application_model_id is not None
                or frame.class_name != "ApplicationFrameWindow"
                or frame.identity.path != _system_directory() / "ApplicationFrameHost.exe"):
            raise OSError("foreground application identity did not match")
        children = _core_window_handles(handle)
        if len(children) != 1:
            raise OSError("hosted application is ambiguous or absent")
        child = _inspect_window(children[0], details=False, package_identity=True)
        if (child is None or child.identity.handle != children[0]
                or child.identity.pid == frame.identity.pid
                or child.class_name != "Windows.UI.Core.CoreWindow"
                or child.application_model_id != expected):
            raise OSError("hosted application identity did not match")
        return frame, child.identity


    def _packaged_foreground(self, app, *, observe_hosted=False):
        """Verify the foreground and its associated packaged process."""
        handle = _foreground_handle()
        first, first_child = self._packaged_target(app, handle, observe_hosted=observe_hosted)
        current, current_child = self._packaged_target(app, handle, observe_hosted=observe_hosted)
        if (current.identity != first.identity or current_child != first_child
                or _foreground_handle() != handle):
            raise OSError("foreground application changed during verification")
        return current, current_child

    def verify_packaged_foreground(self, app):
        self._packaged_foreground(app, observe_hosted=True)
        return True

    def verify_calculator_display(self, expected_label):
        """Compare only the trusted Calculator display; never disclose its contents."""
        if (type(expected_label) is not str or not expected_label.strip()
                or len(expected_label) > 128 or not expected_label.isprintable()):
            raise ValueError("invalid expected Calculator display label")

        def read(child):
            result = _uia_read(child, calculator_label=expected_label)
            if (not isinstance(result, dict) or result.get("complete") is not True
                    or type(result.get("matches")) is not int or result["matches"] != 1
                    or result.get("matched") is not True):
                raise OSError("Calculator display did not match")
            return _calculator_proof_ids(result)

        binding = self._packaged_foreground("calculator", observe_hosted=True)
        first = read(binding[1])
        if self._packaged_foreground("calculator", observe_hosted=True) != binding:
            raise OSError("Calculator window changed during observation")
        second = read(binding[1])
        if (self._packaged_foreground("calculator", observe_hosted=True) != binding or first != second):
            raise OSError("Calculator window or result control changed during observation")
        return True

    def read_calculator_result(self):
        """Read only the verified result control without changing foreground or clipboard."""
        frame, child = self._unique_packaged_window("calculator")

        def read():
            result = _uia_read(child, calculator_display=True)
            if (not isinstance(result, dict) or result.get("complete") is not True
                    or type(result.get("matches")) is not int or result["matches"] != 1
                    or not valid_calculator_display(result.get("display"))):
                raise OSError("Calculator display unavailable")
            return _calculator_proof_ids(result), result["display"]

        first = read()
        if self._packaged_target("calculator", frame.identity.handle, observe_hosted=True) != (frame, child):
            raise OSError("Calculator changed during reading")
        second = read()
        if second != first or self._unique_packaged_window("calculator") != (frame, child):
            raise OSError("Calculator window or result changed during reading")
        return second[1]

    def invoke_calculator_digit(self, binding, expected, *, admit):
        digit, sep, token = binding.partition("|")
        if (not sep or len(digit) != 1 or digit not in "0123456789"
                or type(expected) is not str or not expected.strip()
                or len(expected) > 128 or not expected.isprintable()):
            raise ValueError("a bound Calculator digit and expected display are required")
        issued, handle, digest = parse_window_token(token)
        expires_at = issued + _CONTROL_OBSERVATION_LIFETIME + 1
        if not issued <= int(time()) < expires_at:
            raise OSError("Calculator binding expired")
        frame, child = self._packaged_foreground("calculator", observe_hosted=True)
        if frame.identity.handle != handle or self._switch_window_digest(issued, frame, child) != digest:
            raise OSError("Calculator binding changed")
        proof = _uia_read(child, calculator_label=expected, calculator_digit=digit)
        if (not isinstance(proof, dict) or proof.get("complete") is not True
                or proof.get("matched") is not False
                or any(type(proof.get(key)) is not int or proof[key] != 1
                       for key in ("matches", "button_matches"))):
            raise OSError("Calculator button or result not observable")
        ids = tuple(proof.get(key) for key in ("root_id", "runtime_id", "button_id"))
        if any(not isinstance(parts, list) or not 1 <= len(parts) <= 32
               or any(type(part) is not int for part in parts) for parts in ids):
            raise OSError("Calculator control identity unavailable")
        root, result_id, button_id = map(tuple, ids)
        if len({root, result_id, button_id}) != 3:
            raise OSError("Calculator controls are not distinct")
        button = ControlObservation(button_id, f"num{digit}Button", "", "ControlType.Button",
                                    True, False, False, ("invoke",))
        result = ControlObservation(result_id, "CalculatorResults", "", "ControlType.Text",
                                    True, False, False, ())

        def authorize(identity):
            try:
                return (self._packaged_foreground("calculator", observe_hosted=True) == (frame, child)
                        and time() < expires_at and admit(identity))
            except OSError:
                return False

        return _uia_apply(ControlTarget(child, root, button, "invoke"), authorize, expires_at=expires_at,
                          peer=ControlTarget(child, root, result, "read_calculator"),
                          peer_text=expected, foreground=frame.identity)

    def packaged_window_token(self, app):
        selected, _ = self._packaged_foreground(app)
        issued = int(time())
        digest = sha256(f"{issued}:{_packaged_window_identity(selected)}".encode()).hexdigest()
        return f"{issued}.{selected.identity.handle}.{digest}"

    @staticmethod
    def _switch_window_digest(issued, frame, child):
        identity = f"activate:{issued}:{_packaged_window_identity(frame)}:{child!r}"
        return sha256(identity.encode()).hexdigest()

    def packaged_switch_token(self, app):
        frame, child = self._packaged_foreground(app, observe_hosted=True)
        issued = int(time())
        return f"{issued}.{frame.identity.handle}.{self._switch_window_digest(issued, frame, child)}"

    @staticmethod
    def _own_foreground(handle):
        window = _inspect_window(handle, details=False) if _foreground_handle() == handle else None
        if window is None or window.identity.pid != os.getpid() or _foreground_handle() != handle:
            raise OSError("Jarvis window is no longer foreground")
        return window.identity

    def _unique_packaged_window(self, app):
        found = None
        for handle in _enumerate_handles():
            try:
                target = self._packaged_target(app, handle, observe_hosted=True)
            except OSError:
                continue
            if found is not None:
                raise OSError("ambiguous application windows")
            found = target
        if found is None:
            raise OSError("application window unavailable")
        return found

    def notepad_return_binding(self, source):
        initial = self._own_foreground(source)
        frame, child = self._unique_packaged_window("notepad")
        if self._own_foreground(source) != initial:
            raise OSError("source window unavailable")
        issued = int(time())
        digest = self._switch_window_digest(issued, frame, child)
        return f"notepad|{issued}.{frame.identity.handle}.{digest}|{source}"

    def activate_packaged_window(self, binding, *, admit):
        app, sep, token = binding.partition("|")
        if not sep or app not in PACKAGED_APPLICATIONS:
            raise ValueError("invalid switch binding")
        token, source_separator, required_source = token.partition("|")
        source_identity = None
        if source_separator:
            if (app != "notepad" or not required_source.isascii()
                    or not required_source.isdecimal() or not 1 <= len(required_source) <= 19):
                raise ValueError("invalid source window")
            source_identity = self._own_foreground(int(required_source))
        issued, handle, digest = parse_window_token(token)
        if not 0 <= int(time()) - issued <= _CONTROL_OBSERVATION_LIFETIME:
            raise OSError("switch binding expired")

        def read_target():
            frame, child = self._packaged_target(app, handle, observe_hosted=True)
            if self._switch_window_digest(issued, frame, child) != digest:
                raise OSError("switch target changed")
            return frame, child

        source = _foreground_handle()
        if not source:
            raise OSError("foreground is unavailable")
        if source_identity is not None and source != source_identity.handle:
            raise OSError("source window changed")
        original = read_target()
        identity = json.dumps([_packaged_window_identity(original[0]), digest], separators=(",", ":"))
        if not admit(identity):
            raise OSError("switch was not admitted")
        if _foreground_handle() != source or read_target() != original or _foreground_handle() != source:
            raise OSError("foreground or switch target changed during admission")
        if source_identity is not None and self._own_foreground(source) != source_identity:
            raise OSError("source identity changed during admission")
        if not 0 <= int(time()) - issued <= _CONTROL_OBSERVATION_LIFETIME:
            raise OSError("switch binding expired during admission")
        if source == handle:
            return identity
        if not _activate_window_once(handle):
            if _foreground_handle() == source and read_target() == original and _foreground_handle() == source:
                raise ForegroundSwitchDeclined("Windows declined the foreground switch")
            raise OSError("foreground became uncertain after Windows declined the switch")
        for attempt in range(12):
            actual = _foreground_handle()
            # Windows may report no foreground window during activation.
            if actual and actual not in (source, handle):
                raise OSError("a different window took focus")
            if actual == handle and read_target() == original and _foreground_handle() == handle:
                return identity
            if attempt < 11:
                sleep(.05)
        raise OSError("foreground switch was not verified")

    def set_packaged_window_state(self, binding, minimized, *, admit):
        app, sep, token = binding.partition("|")
        expected = PACKAGED_APPLICATIONS.get(app)
        if type(minimized) is not bool or not sep or expected is None:
            raise ValueError("invalid window binding")
        issued, handle, digest = parse_window_token(token)
        if not 0 <= int(time()) - issued <= _CONTROL_OBSERVATION_LIFETIME:
            raise OSError("window binding expired or invalid")

        def observe():
            row = _inspect_window(handle, details=False, package_identity=True, placement=True)
            if row is None or row.application_model_id != expected or row.identity.handle != handle:
                raise OSError("window owner changed")
            identity = _packaged_window_identity(row)
            if sha256(f"{issued}:{identity}".encode()).hexdigest() != digest:
                raise OSError("observed window changed")
            return row, identity

        _, identity = observe()
        if not admit(identity):
            raise OSError("window placement not admitted")
        current, _ = observe()
        if not 0 <= int(time()) - issued <= _CONTROL_OBSERVATION_LIFETIME:
            raise OSError("window binding expired during admission")
        if current.minimized == minimized:
            return identity
        _show_window_state(handle, minimized)
        for attempt in range(20):
            current, _ = observe()
            if current.minimized == minimized:
                return identity
            if attempt < 19:
                sleep(.05)
        raise OSError("window placement result unverified")

    def observe_controls(self, window):
        """Observe the controls of an already identified local window."""
        return _observe_controls(window)

    def wait_for_desktop_handoff(self, source, stop, *, expected=None, explorer_only=True):
        """Wait only for this explicit local action; do not force Windows focus."""
        deadline = monotonic() + 8
        while not stop.is_set() and monotonic() < deadline:
            handle = _foreground_handle()
            if handle and handle != source:
                window = _inspect_window(handle, details=expected is None)
                if window is None or _foreground_handle() != handle:
                    raise OSError("foreground changed during handoff")
                if expected is not None:
                    if window.identity != expected:
                        raise OSError("different window received focus")
                elif explorer_only and (window.identity.path != Path(os.environ.get("SystemRoot", "")) / "explorer.exe"
                                        or window.class_name not in ("CabinetWClass", "ExploreWClass")):
                    raise OSError("File Explorer did not receive focus")
                if stop.is_set():
                    break
                return window
            stop.wait(.05)
        raise OSError("desktop handoff cancelled or timed out")

    def observe_search_result(self, window, label):
        return self._observe_named_target(window, label, bind_search_result)

    def observe_named_menu(self, window, label):
        return self._observe_named_target(
            window, label, lambda tree, name: _bind_named_target(tree, name, "ControlType.MenuItem", "expand"))

    def observe_named_form(self, window, labels):
        if len(labels) != 2 or labels[0] == labels[1]:
            raise ValueError("two distinct field labels required")
        tree = self._observe_target_tree(window)
        first, second = (_bind_named_target(tree, label, "ControlType.Edit", "value") for label in labels)
        if (first.control.runtime_id == second.control.runtime_id or
                first.control.field_label_runtime_id == second.control.field_label_runtime_id):
            raise OSError("form fields must be distinct")
        issued = int(time())
        return tuple(f"{_selection_token(target, issued)}:{target.control.automation_id}" for target in (first, second))

    def _observe_target_tree(self, window):
        tree = self.observe_foreground_controls()
        if tree.window != window:
            raise OSError("foreground window changed")
        return tree

    def _observe_named_target(self, window, label, bind):
        target = bind(self._observe_target_tree(window), label)
        return f"{_selection_token(target, int(time()))}:{target.control.automation_id}"

    def find_visible_text(self, window, text, *, cancelled):
        """Only confirm an exact requested line; never return screen content."""
        from .screen_ocr import find_visible_line

        _require_window_identity(window)
        if type(text) is not str or not 1 <= len(text) <= 160 or not text.isprintable() or contains_secret(text):
            raise ValueError("invalid visible text")
        requested = " ".join(normalize("NFC", text).split())
        if not requested:
            raise ValueError("empty visible text")

        def verify():
            if cancelled.is_set() or _foreground_handle() != window.handle:
                raise OSError("visible text request cancelled or foreground changed")
            observed = _inspect_window(window.handle, details=False)
            if (observed is None or observed.identity != window
                    or _foreground_handle() != window.handle or cancelled.is_set()):
                raise OSError("visible text window changed")

        verify()
        method = find_visible_line(window, requested, cancelled=cancelled, powershell=_system_powershell)
        verify()
        return method

    def observe_foreground_controls(self):
        """Read only the verified foreground window, without reading its title."""
        handle = _foreground_handle()
        if not handle:
            raise OSError("no foreground window")
        observed = _inspect_window(handle, details=False)
        if observed is None or _foreground_handle() != handle:
            raise OSError("foreground changed before observation")
        tree = self.observe_controls(observed.identity)
        if tree.window != observed.identity or _foreground_handle() != handle:
            raise OSError("foreground changed during observation")
        return tree

    def _foreground_item(self, control_id, *, pattern):
        target, = self._foreground_items((control_id,), pattern=pattern)
        return target

    def _foreground_items(self, control_ids, *, pattern):
        if any(not _valid_selection_control_id(control_id) for control_id in control_ids):
            raise ValueError("invalid selection control id")
        if len(set(control_ids)) != len(control_ids):
            raise OSError("repeated form control")
        tree = self.observe_foreground_controls()
        if not tree.complete:
            raise OSError("incomplete control observation")
        kinds = {
            "value": ("ControlType.Edit",),
            "invoke": ("ControlType.Button", "ControlType.MenuItem"),
            "select": ("ControlType.ListItem", "ControlType.TabItem"),
            "expand": ("ControlType.MenuItem",),
            "toggle": ("ControlType.CheckBox",),
        }
        patterns = (pattern,) * len(control_ids) if type(pattern) is str else pattern
        by_id = {control_id: [] for control_id in control_ids}
        for item in tree.controls[1:]:
            if item.automation_id in by_id:
                by_id[item.automation_id].append(item)
        targets = []
        for candidates, operation in zip(by_id.values(), patterns, strict=True):
            if len(candidates) != 1 or candidates[0].control_type not in kinds[operation]:
                raise OSError("selection target ambiguous or changed")
            targets.append(select_control(tree, candidates[0].runtime_id, pattern=operation))
        return tuple(targets)

    def foreground_item_token(self, control_id):
        """Identify one explicitly named item without exposing window text."""
        return _selection_token(self._foreground_item(control_id, pattern="select"), int(time()))

    def foreground_field_token(self, control_id):
        return _selection_token(self._foreground_item(control_id, pattern="value"), int(time()))

    def foreground_button_token(self, control_id):
        return _selection_token(self._foreground_item(control_id, pattern="invoke"), int(time()))

    def foreground_menu_token(self, control_id):
        return _selection_token(self._foreground_item(control_id, pattern="expand"), int(time()))

    def foreground_box_token(self, control_id):
        return _selection_token(self._foreground_item(control_id, pattern="toggle"), int(time()))

    @staticmethod
    def _parse_control_binding(binding):
        if type(binding) is not str:
            raise ValueError("invalid selection binding")
        token, separator, control_id = binding.partition(":")
        issued, dot, digest = token.partition(".")
        if (not separator or not dot or not 1 <= len(issued) <= 12
                or not issued.isascii() or not issued.isdecimal()
                or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest)):
            raise ValueError("selection requires an observed item token")
        timestamp = int(issued)
        if not 0 <= int(time()) - timestamp <= _CONTROL_OBSERVATION_LIFETIME:
            raise OSError("control observation expired")
        return token, timestamp, control_id

    @staticmethod
    def _verify_control_binding(target, token, timestamp):
        if (not 0 <= int(time()) - timestamp <= _CONTROL_OBSERVATION_LIFETIME
                or _selection_token(target, timestamp) != token):
            raise OSError("observed window or control changed")
        return timestamp + _CONTROL_OBSERVATION_LIFETIME + 1

    def _bound_foreground_item(self, binding, *, pattern):
        token, timestamp, control_id = self._parse_control_binding(binding)
        target = self._foreground_item(control_id, pattern=pattern)
        return target, self._verify_control_binding(target, token, timestamp)

    def _bound_form_fields(self, bindings, *, first_pattern="value"):
        if len(bindings) != 2:
            raise ValueError("two field bindings required")
        parsed = tuple(self._parse_control_binding(binding) for binding in bindings)
        targets = self._foreground_items(tuple(data[2] for data in parsed), pattern=(first_pattern, "value"))
        expires_at = min(self._verify_control_binding(target, token, issued)
                         for target, (token, issued, _) in zip(targets, parsed, strict=True))
        return targets[0], targets[1], expires_at

    def select_foreground_item(self, binding, *, admit):
        target, expires_at = self._bound_foreground_item(binding, pattern="select")
        return _uia_apply(target, admit, expires_at=expires_at)

    def expand_foreground_menu(self, binding, *, admit):
        target, expires_at = self._bound_foreground_item(binding, pattern="expand")
        return _uia_apply(target, admit, expires_at=expires_at)

    def check_foreground_box(self, binding, *, admit):
        target, expires_at = self._bound_foreground_item(binding, pattern="toggle")
        return _uia_apply(target, admit, expires_at=expires_at)

    def write_foreground_field(self, binding, text, *, admit):
        if type(text) is not str or not 1 <= len(text) <= 512 or not text.isprintable():
            raise ValueError("one printable line required")
        target, expires_at = self._bound_foreground_item(binding, pattern="value")
        return _uia_apply(target, admit, expires_at=expires_at, text=text)

    def write_foreground_form(self, bindings, texts, *, admit):
        if len(bindings) != 2 or len(texts) != 2 or any(
                type(text) is not str or not 1 <= len(text) <= 512 or not text.isprintable()
                for text in texts):
            raise ValueError("two printable form values required")
        first, second, expires_at = self._bound_form_fields(bindings)
        return _uia_apply(first, admit, expires_at=expires_at,
                          text=texts[0], peer=second, peer_text=texts[1])

    def copy_foreground_field(self, bindings, *, admit):
        source, destination, expires_at = self._bound_form_fields(bindings)
        return _uia_apply(source, admit, expires_at=expires_at, peer=destination, copy_field=True)

    def invoke_foreground_button(self, bindings, expected, *, admit):
        if type(expected) is not str or not 1 <= len(expected) <= 512 or not expected.isprintable():
            raise ValueError("one explicit result value required")
        button, observed_result, expires_at = self._bound_form_fields(bindings, first_pattern="invoke")
        return _uia_apply(button, admit, expires_at=expires_at, peer=observed_result, peer_text=expected)

    @classmethod
    def _local_text_path(cls, value):
        return cls._local_document_path(value, ".txt")

    @staticmethod
    def _local_document_path(value, suffix):
        """Accept only a literal, absolute Windows document path."""
        if type(value) is not str or not value.isprintable():
            raise ValueError("one explicit local file required")
        path = Path(value)
        if (not path.is_absolute() or len(path.drive) != 2 or not path.drive[0].isascii()
                or not path.drive[0].isalpha() or path.drive[1] != ":"
                or (suffix is not None and path.suffix.casefold() != suffix) or ".." in path.parts
                or any(os.path.isreserved(part) for part in path.parts[1:])):
            raise ValueError("only an absolute local document is supported")
        return path

    @classmethod
    def _pinned_text_path(cls, value):
        return cls._pinned_local_path(value, ".txt")

    @classmethod
    @contextmanager
    def _pinned_local_path(cls, value, suffix):
        """Validate the path and keep its local parent chain in place."""
        path = cls._local_document_path(value, suffix)
        with cls._pinned_folder(str(path.parent)):
            yield path

    @classmethod
    @contextmanager
    def _pinned_folder(cls, value):
        """Hold an explicitly selected local directory and its ancestors."""
        path = cls._local_document_path(value, None)
        kernel = ct.windll.kernel32
        drive_type = _signature(kernel, "GetDriveTypeW", wt.UINT, wt.LPCWSTR)
        if drive_type(path.anchor) != 3:  # DRIVE_FIXED
            raise OSError("not a fixed local drive")
        open_dir = _signature(kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD,
                              wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
        close = _signature(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        pinned = []
        try:
            for parent in (*reversed(path.parents), path):
                # Hold ancestors without share-delete and never follow a reparse point.
                handle = open_dir(str(parent), 0x80, 3, None, 3, 0x02200000, None)
                if not handle or handle == ct.c_void_p(-1).value:
                    raise OSError("document directory unavailable")
                pinned.append(handle)
                entry = parent.lstat()
                if (not stat.S_ISDIR(entry.st_mode)
                        or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise OSError("document directory is redirected")
            if path.resolve(strict=True) != path:
                raise OSError("document directory changed")
            yield path
        finally:
            for handle in reversed(pinned):
                close(handle)

    @staticmethod
    def _document_bytes(text):
        if type(text) is not str or not 1 <= len(text) <= 512 or not text.isprintable():
            raise ValueError("one printable document line required")
        return text.encode("utf-8")

    def verify_notepad_tab_path(self, value):
        """Verify an explicit local path against the selected tab's visible tooltip.

        This read never moves the pointer, activates a window, or reads a document.
        No proof is valid once the Notepad window, tab, or tooltip changes.
        """
        with self._pinned_text_path(value) as path:
            entry = path.lstat()
            if (not stat.S_ISREG(entry.st_mode)
                    or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise OSError("not an ordinary text file")
            return self._verify_notepad_path(path, entry)

    def _verify_notepad_path(self, path, entry):
        window = self._packaged_foreground("notepad")
        samples = []
        for _ in range(2):
            observation = _uia_read(window[1], notepad_path=str(path))
            if not isinstance(observation, dict) or observation.get("matched") is not True:
                raise OSError("Notepad tab path did not match")
            ids = tuple(observation.get(key) for key in ("root_id", "tab_id", "tooltip_id"))
            if any(not isinstance(parts, list) or not 1 <= len(parts) <= 32
                   or any(type(part) is not int for part in parts) for parts in ids):
                raise OSError("incomplete Notepad tab identity")
            samples.append(tuple(map(tuple, ids)))
            if self._packaged_foreground("notepad") != window:
                raise OSError("Notepad window changed")
        if samples[0] != samples[1] or not os.path.samestat(entry, path.lstat()):
            raise OSError("Notepad tab or file changed")
        return True

    @staticmethod
    def _saved_file_identity(info):
        # Bind the object, not its pathname or the saved bytes.
        if info.st_ino <= 0:
            raise OSError("saved document identity unavailable")
        birth = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
        return sha256(f"{info.st_dev}:{info.st_ino}:{birth}".encode("ascii")).hexdigest()

    def save_new_text(self, value, text, *, admit):
        """Create only the explicit local file; never replace an existing entry."""
        data = self._document_bytes(text)
        with self._pinned_text_path(value) as path:
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                raise OSError("document already exists")
            identity = str(path)
            if not admit(identity):
                raise OSError("document creation not admitted")
            with path.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                saved = os.fstat(stream.fileno())
                with path.open("rb") as reopened:
                    if (not os.path.samestat(saved, os.fstat(reopened.fileno()))
                            or reopened.read(len(data) + 1) != data
                            or not os.path.samestat(saved, path.lstat())):
                        raise OSError("saved document not verified")
            return identity, self._saved_file_identity(saved)

    def verify_text_file(self, value, expected, *, saved_identity=None):
        """Read and compare an explicit existing file without exposing its data."""
        with self._checked_text_file(value, expected, saved_identity=saved_identity):
            pass

    def open_saved_notepad(self, value, expected, *, admit, cancelled, saved_identity=None):
        """Hand off exactly once; without confirmed tab identity the effect is unknown."""
        with self._checked_text_file(value, expected, saved_identity=saved_identity) as (path, opened):
            identity = str(path)
            if cancelled.is_set() or not admit(identity) or cancelled.is_set():
                raise OSError("Notepad handoff not admitted")
            if not _handoff_notepad(path):
                raise OSError("Windows did not accept Notepad handoff")
            self._wait_for_notepad_path(path, opened, cancelled)
            return identity

    def verify_open_saved_notepad(self, value, expected, *, cancelled, saved_identity=None):
        """Recheck the current tab and saved bytes without another file handoff."""
        if cancelled.is_set():
            raise OSError("Notepad verification cancelled")
        with self._checked_text_file(value, expected, saved_identity=saved_identity) as (path, opened):
            return self._wait_for_notepad_path(path, opened, cancelled)

    def _wait_for_notepad_path(self, path, opened, cancelled):
        deadline = monotonic() + 15
        while not cancelled.is_set() and monotonic() < deadline:
            try:
                self._verify_notepad_path(path, opened)
            except OSError:
                cancelled.wait(min(0.25, max(0, deadline - monotonic())))
            else:
                if not cancelled.is_set() and monotonic() < deadline:
                    return True
                break
        raise OSError("Notepad tab was not verified")


    @contextmanager
    def _checked_text_file(self, value, expected, *, saved_identity=None):
        """Compare the exact held file against the previously saved text."""
        expected_bytes = self._document_bytes(expected)
        with self._checked_local_file(value, ".txt") as (path, fd, opened):
            if saved_identity is not None and self._saved_file_identity(opened) != saved_identity:
                raise OSError("saved document was replaced")
            if opened.st_size != len(expected_bytes) or os.read(fd, len(expected_bytes) + 1) != expected_bytes:
                raise OSError("document content did not match")
            self._verify_file_entry(path, opened)
            yield path, opened

    @classmethod
    @contextmanager
    def _checked_local_file(cls, value, suffix):
        """Hold an ordinary fixed-drive file and its ancestors without write/delete sharing."""
        import msvcrt
        with cls._pinned_local_path(value, suffix) as path:
            entry = path.lstat()
            if (not stat.S_ISREG(entry.st_mode)
                    or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise OSError("not an ordinary local file")
            kernel = ct.windll.kernel32
            open_file = _signature(kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD,
                                   wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
            close = _signature(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
            handle = open_file(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
            if not handle or handle == ct.c_void_p(-1).value:
                raise OSError("document unavailable")
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            except OSError:
                close(handle)
                raise
            try:
                opened = os.fstat(fd)
                if not os.path.samestat(entry, opened):
                    raise OSError("document changed before reading")
                cls._verify_file_entry(path, opened)
                yield path, fd, opened
            finally:
                os.close(fd)

    @staticmethod
    def _verify_file_entry(path, opened):
        current = path.lstat()
        if (not os.path.samestat(opened, current)
                or current.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError("document changed while reading")

    def rename_text_file(self, binding, *, admit):
        """Rename the exact open file without replacement, within its pinned folder."""
        import msvcrt
        source, sep, destination = binding.partition("|")
        if not sep:
            raise ValueError("both file paths are required")
        target = self._local_text_path(destination)
        with self._pinned_text_path(source) as path:
            if target.parent != path.parent or target == path:
                raise ValueError("choose two names in the same directory")
            entry = path.lstat()
            if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                    or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise OSError("not a single ordinary text file")
            try:
                target.lstat()
            except FileNotFoundError:
                pass
            else:
                raise OSError("destination already exists")
            kernel = ct.windll.kernel32
            open_file = _signature(kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD,
                                   wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
            close = _signature(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
            # DELETE | FILE_READ_ATTRIBUTES, no share-write or share-delete,
            # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
            h = open_file(str(path), 0x10080, 1, None, 3, 0x00200000, None)
            if not h or h == ct.c_void_p(-1).value:
                raise OSError("source unavailable for rename")
            try:
                fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
            except OSError:
                close(h)
                raise
            try:
                opened = os.fstat(fd)
                current = path.lstat()
                if (not os.path.samestat(entry, opened) or not os.path.samestat(opened, current)
                        or current.st_nlink != 1
                        or current.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise OSError("source changed before admission")
                identity = json.dumps([str(path), str(target), opened.st_dev, opened.st_ino],
                                      separators=(",", ":"))
                if not admit(identity):
                    raise OSError("rename not admitted")
                name = str(target).encode("utf-16-le")

                class RenameInfo(ct.Structure):
                    _fields_ = [("flags", wt.DWORD), ("root", wt.HANDLE), ("name_bytes", wt.DWORD),
                                ("name", ct.c_ubyte * (len(name) + 2))]

                info = RenameInfo()
                # Zero-initialized FileRenameInfo: ReplaceIfExists = FALSE.
                info.name_bytes = len(name)
                ct.memmove(ct.addressof(info) + RenameInfo.name.offset, name, len(name))
                rename = _signature(kernel, "SetFileInformationByHandle", wt.BOOL,
                                    wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
                if not rename(h, 3, ct.byref(info), ct.sizeof(info)):  # FileRenameInfo
                    raise OSError("file rename did not complete")
                observed = target.lstat()
                if (not os.path.samestat(opened, observed)
                        or observed.st_size != opened.st_size
                        or observed.st_mtime_ns != opened.st_mtime_ns):
                    raise OSError("destination did not match the source file")
                try:
                    path.lstat()
                except FileNotFoundError:
                    return identity
                raise OSError("source name remains occupied")
            finally:
                os.close(fd)

    def launch(self, path):
        if path.resolve(strict=True) != path:
            raise OSError("application changed")
        subprocess.Popen([str(path)], cwd=path.parent, close_fds=True)

    def close(self, window):
        if self.windows(window.path) != (window,) or _window(window.handle) != window:
            raise OSError("window changed")
        if not ct.windll.user32.PostMessageW(wt.HWND(window.handle), 0x0010, 0, 0):  # WM_CLOSE
            raise OSError("close request failed")
