"""Windows I/O for one authorized operation. No commands or paths from user text."""

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess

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


@dataclass(frozen=True)
class WindowContext:
    """One short-lived observation; neither a lease nor proof of no interference."""
    window: WindowObservation
    foreground: bool
    last_input_tick: int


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


def _system_powershell():
    directory = ct.create_unicode_buffer(32768)
    if not 0 < ct.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise OSError("missing system directory")
    return Path(directory.value) / "WindowsPowerShell/v1.0/powershell.exe"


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


class _LastInputInfo(ct.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def _last_input_tick():
    # A session-local activity hint, not proof of who generated the input.
    info = _LastInputInfo(ct.sizeof(_LastInputInfo), 0)
    read = _signature(ct.windll.user32, "GetLastInputInfo", wt.BOOL,
                      ct.POINTER(_LastInputInfo))
    if not read(ct.byref(info)):
        raise OSError("last input unavailable")
    return info.dwTime


def _inspect_window(handle, *, browser_only=False, details=True):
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
        title, dpi, minimized, maximized, bounds = "", None, False, False, None
        if details:
            text = ct.create_unicode_buffer(1024)
            read_title = _signature(user, "GetWindowTextW", ct.c_int,
                                    wt.HWND, wt.LPWSTR, ct.c_int)
            read_title(hwnd, text, len(text))
            title = text.value
            read_dpi = _signature(user, "GetDpiForWindow", wt.UINT, wt.HWND)
            dpi = read_dpi(hwnd) or None
            minimized = bool(_signature(user, "IsIconic", wt.BOOL, wt.HWND)(hwnd))
            maximized = bool(_signature(user, "IsZoomed", wt.BOOL, wt.HWND)(hwnd))
            if not minimized:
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
                                 minimized, maximized, bounds)
    finally:
        close(process)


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


def _observe_window_context(window):
    _require_window_identity(window)
    activity = _last_input_tick()
    foreground = _foreground_handle()
    first = _inspect_window(window.handle)
    second = _inspect_window(window.handle)
    if (first is None or first.identity != window or second != first
            or _foreground_handle() != foreground or _last_input_tick() != activity):
        raise OSError("window context changed")
    return WindowContext(first, foreground == window.handle, activity)


def window_context_unchanged(before, after):
    """Detect observed changes; never grant permission or guarantee exclusive input."""
    return (isinstance(before, WindowContext) and isinstance(after, WindowContext)
            and before == after and before.window.dpi is not None
            and before.window.physical_bounds is not None
            and not before.window.minimized and before.foreground)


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


@dataclass(frozen=True)
class ControlTree:
    window: Window
    controls: tuple[ControlObservation, ...]
    complete: bool


@dataclass(frozen=True)
class ControlTarget:
    """Selected from a fresh, complete local observation; not authorization."""
    window: Window
    root_runtime_id: tuple[int, ...]
    control: ControlObservation


@dataclass(frozen=True)
class ControlState:
    target: ControlTarget
    value: str | None = field(default=None, repr=False)
    read_only: bool | None = None
    selected: bool | None = None

    def __post_init__(self):
        if not isinstance(self.target, ControlTarget):
            raise ValueError("control target required")
        value_state = (type(self.value) is str and type(self.read_only) is bool
                       and self.selected is None)
        selection_state = (self.value is None and self.read_only is None
                           and type(self.selected) is bool)
        if not (value_state or selection_state):
            raise ValueError("exactly one typed control state required")


def _control_identity(item):
    # RuntimeId alone is not durable. Include observed semantic identity, not
    # an arbitrary title lookup or a coordinate from a model.
    return (item.runtime_id, item.automation_id, item.name, item.control_type)


def _resolve_control(tree, target):
    if (not isinstance(target, ControlTarget) or not tree.complete
            or tree.window != target.window or not tree.controls
            or tree.controls[0].runtime_id != target.root_runtime_id):
        raise OSError("stale or incomplete control tree")
    candidates = [item for item in tree.controls
                  if item.runtime_id == target.control.runtime_id]
    if len(candidates) != 1:
        raise OSError("control absent or ambiguous")
    item = candidates[0]
    if (_control_identity(item) != _control_identity(target.control)
            or item.password or not item.enabled or item.offscreen):
        raise OSError("control identity or availability changed")
    return item


def select_control(tree, runtime_id):
    """Typed selection from actual observations, never fuzzy target inference."""
    if not isinstance(tree, ControlTree) or not tree.complete or not tree.controls:
        raise OSError("complete control tree required")
    if (type(runtime_id) is not tuple or not 1 <= len(runtime_id) <= 64
            or any(type(part) is not int or not -(2**31) <= part < 2**31
                   for part in runtime_id)):
        raise ValueError("invalid runtime identity")
    items = [item for item in tree.controls if item.runtime_id == runtime_id]
    if len(items) != 1:
        raise OSError("control absent or ambiguous")
    target = ControlTarget(tree.window, tree.controls[0].runtime_id, items[0])
    _resolve_control(tree, target)
    return target


# UIA is local and read-only here. The native root is selected from a previously
# observed Window, not an HWND or script supplied by the model. No values in
# discovery; an explicit state read fetches only the selected non-password control.
# Bound traversal and process time.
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
    $walker = [Windows.Automation.TreeWalker]::ControlViewWalker
    $queue = [Collections.Generic.Queue[Windows.Automation.AutomationElement]]::new()
    $queue.Enqueue($root)
    $controls = [Collections.Generic.List[object]]::new()
    $complete = $true
    $visited = 0
    $selected = @()
    while ($queue.Count -gt 0) {
        if ($visited -ge 256) { $complete = $false; break }
        $element = $queue.Dequeue()
        $visited++
        $current = $element.Current
        if ($current.ProcessId -ne $request.pid) { $complete = $false; continue }
        $password = [bool]$current.IsPassword
        $patterns = @()
        $knownPatterns = @{
            invoke = [Windows.Automation.InvokePattern]::Pattern
            value = [Windows.Automation.ValuePattern]::Pattern
            select = [Windows.Automation.SelectionItemPattern]::Pattern
        }
        foreach ($kind in $knownPatterns.Keys) {
            $supported = $null
            if ($element.TryGetCurrentPattern($knownPatterns[$kind], [ref]$supported)) {
                $patterns += $kind
            }
        }
        $runtimeId = @($element.GetRuntimeId())
        if ($null -ne $request.target -and
            ($runtimeId -join ',') -ceq (@($request.target.runtime_id) -join ',')) {
            $selected += $element
        }
        $controls.Add(@{
            runtime_id = $runtimeId
            automation_id = $(if ($password) { '' } else { [string]$current.AutomationId })
            name = $(if ($password) { '' } else { [string]$current.Name })
            control_type = [string]$current.ControlType.ProgrammaticName
            enabled = [bool]$current.IsEnabled
            offscreen = [bool]$current.IsOffscreen
            password = $password
            patterns = @($patterns)
        })
        $child = $walker.GetFirstChild($element)
        while ($null -ne $child) {
            if ($visited + $queue.Count -ge 256) { $complete = $false; break }
            $queue.Enqueue($child)
            $child = $walker.GetNextSibling($child)
        }
    }
    $state = $null
    if ($null -ne $request.target) {
        if (-not $complete -or $selected.Count -ne 1 -or
            (@($root.GetRuntimeId()) -join ',') -cne (@($request.target.root_runtime_id) -join ',')) {
            throw 'stale target'
        }
        $element = $selected[0]
        $current = $element.Current
        if ($current.ProcessId -ne $request.pid -or $current.IsPassword -or
            -not $current.IsEnabled -or $current.IsOffscreen -or
            $current.AutomationId -cne $request.target.automation_id -or
            $current.Name -cne $request.target.name -or
            $current.ControlType.ProgrammaticName -cne $request.target.control_type) {
            throw 'target changed'
        }
        $state = @{value=$null; read_only=$null; selected=$null}
        if ($request.target.pattern -ceq 'value') {
            $pattern = $null
            if (-not $element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                throw 'value pattern unavailable'
            }
            $state.read_only = [bool]$pattern.Current.IsReadOnly
            $state.value = [string]$pattern.Current.Value
        } elseif ($request.target.pattern -ceq 'select') {
            $pattern = $null
            if (-not $element.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
                throw 'selection pattern unavailable'
            }
            $state.selected = [bool]$pattern.Current.IsSelected
        } else {
            throw 'unsupported state pattern'
        }
    }
    if ($process.HasExited -or $root.Current.ProcessId -ne $request.pid) {
        throw 'process changed'
    }
    @{controls=@($controls.ToArray()); complete=$complete; state=$state} | ConvertTo-Json -Depth 5 -Compress
} finally { $process.Dispose() }
"""


def _uia_read(window, *, target=None, pattern=None):
    _require_window_identity(window)
    request = {"handle": window.handle, "pid": window.pid,
               "process_started": window.process_started}
    if target is not None:
        control = target.control
        request["target"] = {
            "root_runtime_id": target.root_runtime_id,
            "runtime_id": control.runtime_id, "automation_id": control.automation_id,
            "name": control.name, "control_type": control.control_type,
            "pattern": pattern}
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
        if (type(runtime_id) is not list or not runtime_id or len(runtime_id) > 64
                or any(type(part) is not int or not -(2**31) <= part < 2**31
                       for part in runtime_id)
                or type(patterns) is not list
                or any(type(part) is not str or part not in (
                    "invoke", "value", "select") for part in patterns)
                or len(set(patterns)) != len(patterns)
                or any(type(row.get(key)) is not str for key in (
                    "automation_id", "name", "control_type"))
                or not row["control_type"]
                or any(type(row.get(key)) is not bool for key in (
                    "enabled", "offscreen", "password"))):
            raise OSError("invalid control observation")
        identity = tuple(runtime_id)
        if identity in ids:
            raise OSError("ambiguous control identity")
        ids.add(identity)
        if row["password"] and (row["name"] or row["automation_id"]):
            raise OSError("private control metadata rejected")
        controls.append(ControlObservation(identity, row["automation_id"], row["name"],
                        row["control_type"], row["enabled"], row["offscreen"],
                        row["password"], tuple(patterns)))
    return ControlTree(window, tuple(controls), payload["complete"])


def _observe_controls(window):
    _require_window_identity(window)
    before = _inspect_window(window.handle)
    if before is None or before.identity != window:
        raise OSError("target window changed")
    result = _parse_controls(window, _uia_read(window))
    after = _inspect_window(window.handle)
    if after is None or after.identity != window:
        raise OSError("target window changed during UI Automation observation")
    return result


def _observe_control_state(target, pattern):
    if (not isinstance(target, ControlTarget) or pattern not in ("value", "select")
            or pattern not in target.control.patterns or target.control.password):
        raise OSError("unsupported control state")
    window = target.window
    _require_window_identity(window)
    before = _inspect_window(window.handle)
    if before is None or before.identity != window:
        raise OSError("target window changed")
    payload = _uia_read(window, target=target, pattern=pattern)
    tree = _parse_controls(window, payload)
    current = _resolve_control(tree, target)
    if pattern not in current.patterns:
        raise OSError("control pattern changed")
    state = payload.get("state")
    if type(state) is not dict or set(state) != {"value", "read_only", "selected"}:
        raise OSError("invalid control state")
    value, read_only, selected = state["value"], state["read_only"], state["selected"]
    if pattern == "value":
        if type(value) is not str or type(read_only) is not bool or selected is not None:
            raise OSError("invalid value state")
    elif value is not None or read_only is not None or type(selected) is not bool:
        raise OSError("invalid selection state")
    after = _inspect_window(window.handle)
    if after is None or after.identity != window:
        raise OSError("target window changed during state read")
    return ControlState(target, value, read_only, selected)


def value_verified(target, expected, observation):
    """A read-back predicate, not an effect receipt or permission."""
    return (type(expected) is str and isinstance(observation, ControlState)
            and observation.target == target and type(observation.value) is str
            and observation.value == expected)


def selection_verified(target, observation):
    return (isinstance(observation, ControlState) and observation.target == target
            and observation.selected is True)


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

    def observe_window_context(self, window):
        """Read a specific window and session activity without altering either."""
        return _observe_window_context(window)

    def observe_controls(self, window):
        """Observe the controls of an already identified local window."""
        return _observe_controls(window)

    def observe_control_state(self, target, pattern):
        """Read only the explicitly selected local control's requested state."""
        return _observe_control_state(target, pattern)

    def launch(self, path):
        if path.resolve(strict=True) != path:
            raise OSError("application changed")
        subprocess.Popen([str(path)], cwd=path.parent, close_fds=True)

    def close(self, window):
        if self.windows(window.path) != (window,) or _window(window.handle) != window:
            raise OSError("window changed")
        if not ct.windll.user32.PostMessageW(wt.HWND(window.handle), 0x0010, 0, 0):  # WM_CLOSE
            raise OSError("close request failed")
