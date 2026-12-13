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


@dataclass(frozen=True)
class WindowObservation:
    identity: Window
    class_name: str
    title: str = field(repr=False)
    dpi: int | None = None
    minimized: bool = False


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


def _panel(*, target=None, level=None):
    directory = ct.create_unicode_buffer(32768)
    if not 0 < ct.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise OSError("missing system directory")
    shell = Path(directory.value) / "WindowsPowerShell/v1.0/powershell.exe"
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
    process = open_process(0x1000, False, pid.value)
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
        if not started or not image.value:
            raise OSError("incomplete process identity")
        title, dpi, minimized = "", None, False
        if details:
            text = ct.create_unicode_buffer(1024)
            read_title = _signature(user, "GetWindowTextW", ct.c_int,
                                    wt.HWND, wt.LPWSTR, ct.c_int)
            read_title(hwnd, text, len(text))
            title = text.value
            read_dpi = _signature(user, "GetDpiForWindow", wt.UINT, wt.HWND)
            dpi = read_dpi(hwnd) or None
            minimized = bool(_signature(user, "IsIconic", wt.BOOL, wt.HWND)(hwnd))
        # Process and window can disappear during the native reads. Do not
        # return a partly mixed observation. Reusing a HWND in the same process
        # is still possible; a UIA element must also be re-resolved before effect.
        latest_pid = wt.DWORD()
        latest_name = ct.create_unicode_buffer(256)
        if (process_id(hwnd, ct.byref(latest_pid)) != thread
                or latest_pid.value != pid.value or not visible(hwnd)
                or not classname(hwnd, latest_name, len(latest_name))
                or latest_name.value != name.value):
            raise OSError("window changed during observation")
        return WindowObservation(Window(Path(image.value), pid.value, handle,
                                        started, thread), name.value, title, dpi, minimized)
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
                if latest is not None and latest.identity == candidate.identity:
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

    def launch(self, path):
        if path.resolve(strict=True) != path:
            raise OSError("application changed")
        subprocess.Popen([str(path)], cwd=path.parent, close_fds=True)

    def close(self, window):
        if self.windows(window.path) != (window,) or _window(window.handle) != window:
            raise OSError("window changed")
        if not ct.windll.user32.PostMessageW(wt.HWND(window.handle), 0x0010, 0, 0):  # WM_CLOSE
            raise OSError("close request failed")
