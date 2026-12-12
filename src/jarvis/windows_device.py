"""Windows I/O for one authorized operation. No commands or paths from user text."""

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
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


def _window(handle):
    """Use the image of the owning process, never titles or a process basename."""
    user = ct.windll.user32
    kernel = ct.windll.kernel32
    hwnd = wt.HWND(handle)
    if not user.IsWindowVisible(hwnd):
        return None
    name = ct.create_unicode_buffer(256)
    if not user.GetClassNameW(hwnd, name, len(name)):
        raise OSError("unreadable window")
    if name.value != "Chrome_WidgetWin_1":
        return None
    pid = wt.DWORD()
    if not user.GetWindowThreadProcessId(hwnd, ct.byref(pid)):
        raise OSError("missing process")
    kernel.OpenProcess.restype = wt.HANDLE
    process = wt.HANDLE(kernel.OpenProcess(0x1000, False, pid))  # QUERY_LIMITED_INFORMATION
    if not process:
        raise OSError("process unavailable")
    try:
        image = ct.create_unicode_buffer(32768)
        size = wt.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(process, 0, image, ct.byref(size)):
            raise OSError("unverified process")
        return Window(Path(image.value), pid.value, handle)
    finally:
        kernel.CloseHandle(process)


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

        @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def visit(handle, _):
            try:
                window = _window(handle)
                if window and window.path == path:
                    matches.append(window)
                return True
            except Exception:
                # A ctypes callback must signal failure explicitly to EnumWindows.
                return False

        if not ct.windll.user32.EnumWindows(visit, 0):
            raise OSError("incomplete window list")
        return tuple(matches)

    def launch(self, path):
        if path.resolve(strict=True) != path:
            raise OSError("application changed")
        subprocess.Popen([str(path)], cwd=path.parent, close_fds=True)

    def close(self, window):
        if self.windows(window.path) != (window,) or _window(window.handle) != window:
            raise OSError("window changed")
        if not ct.windll.user32.PostMessageW(wt.HWND(window.handle), 0x0010, 0, 0):  # WM_CLOSE
            raise OSError("close request failed")
