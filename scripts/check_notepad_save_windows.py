"""Opt-in Windows acceptance of Notepad saving a disposable Jarvis fixture.

Run from the repo with PYTHONPATH=src. --prepare creates and opens a synthetic
file and prints its opaque ID. --save ID requires that exact test tab in the
foreground. No personal paths, user text, key injection or automatic retries.
The disposable file remains on disk for evidence; this is not a product command.
"""

import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
import stat
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from uuid import uuid4

from jarvis import windows_device as device


def fixture(id_):
    if re.fullmatch(r"[a-f0-9]{32}", id_) is None:
        raise ValueError("invalid fixture id")
    stem = "JarvisNotepad13-" + id_
    return Path(tempfile.gettempdir()) / stem / (stem + ".txt")


def run_native(script, request):
    result = subprocess.run(
        [str(device._system_powershell()), "-NoProfile", "-NonInteractive", "-Command", script],
        input=json.dumps(request) + "\n", encoding="utf-8", capture_output=True,
        timeout=16, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise OSError("native operation failed or became uncertain; verify before retrying")
    return json.loads(result.stdout.lstrip("\ufeff"))


def prepare():
    id_ = uuid4().hex
    path = fixture(id_)
    path.parent.mkdir()
    device.WindowsDevice().save_new_text(str(path), "Jarvis stage 13 fixture " + id_, admit=lambda _: True)
    # Print the owned fixture ID even if the host will not permit application activation.
    print(json.dumps({"fixture": id_}), flush=True)
    return run_native(_OPEN, {"path": str(path)}).get("opened") is True


def check_save(id_):
    path = fixture(id_)
    before = "Jarvis stage 13 fixture " + id_
    after = "Jarvis stage 13 saved " + id_
    with device.WindowsDevice._pinned_text_path(str(path)):
        start = path.lstat()
        if (not stat.S_ISREG(start.st_mode) or start.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or start.st_nlink != 1 or start.st_size != len(before)):
            raise OSError("not an unmodified owned fixture")
        app = device.WindowsDevice()
        app.verify_text_file(str(path), before)
        if not os.path.samestat(start, path.lstat()):
            raise OSError("fixture has changed")
        binding = app._packaged_foreground("notepad")
        window = binding[0].identity
        title = device._signature(ct.windll.user32, "GetWindowTextW", ct.c_int,
                                  wt.HWND, wt.LPWSTR, ct.c_int)
        label = ct.create_unicode_buffer(1024)
        if title(window.handle, label, len(label)) <= 0 or path.stem not in label.value:
            raise OSError("exact owned fixture is not selected")
        receipts = run_native(_SAVE, {"pid": window.pid, "started": window.process_started,
                                      "hwnd": window.handle, "stem": path.stem, "file": path.name,
                                      "fullpath": str(path), "expected": before, "changed": after})
        try:
            app.verify_text_file(str(path), after)
        except OSError:
            receipts["verifiedDiskReadback"] = False
        else:
            receipts["verifiedDiskReadback"] = True
        print(json.dumps(receipts))
        return all(receipts.get(key) is True for key in (
            "liveWriteVerified", "saveInvoked", "exactDiskSaveVerified", "verifiedDiskReadback"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--save", metavar="FIXTURE_ID")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("requires Windows")
    try:
        return 0 if (prepare() if args.prepare else check_save(args.save)) else 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


_OPEN = r"""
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
if ($file.Path -ine $q.path) { throw 'wrong file' }
$options=[Windows.System.LauncherOptions]::new()
$options.TargetApplicationPackageFamilyName='Microsoft.WindowsNotepad_8wekyb3d8bbwe'
$options.DisplayApplicationPicker=$false
@{opened=(Await ([Windows.System.Launcher]::LaunchFileAsync($file,$options)) ([bool]))} | ConvertTo-Json -Compress
"""

_SAVE = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.Encoding]::UTF8
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Name Focus -Namespace JarvisFixture -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow(); [System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr GetAncestor(System.IntPtr hwnd, uint flags);'
$q=[Console]::ReadLine() | ConvertFrom-Json
$p=[Diagnostics.Process]::GetProcessById([int]$q.pid)
if($p.HasExited -or $p.StartTime.ToFileTimeUtc() -ne [long]$q.started){throw 'stale process'}
$root=[Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$q.hwnd)
if($null -eq $root -or $root.Current.ProcessId -ne $q.pid){throw 'wrong root'}
$walker=[Windows.Automation.TreeWalker]::ControlViewWalker
$queue=[Collections.Generic.Queue[Windows.Automation.AutomationElement]]::new()
$queue.Enqueue($root)
$tabs=[Collections.Generic.List[Windows.Automation.AutomationElement]]::new()
$docs=[Collections.Generic.List[Windows.Automation.AutomationElement]]::new()
$seen=0; $complete=$true
while($queue.Count -gt 0){
    if($seen -ge 384){$complete=$false;break}
    $n=$queue.Dequeue();$seen++
    $c=$n.Current
    if($c.ProcessId -ne $q.pid){continue}
    if($c.ControlType.ProgrammaticName -ceq 'ControlType.TabItem'){
        if($c.Name.StartsWith($q.stem,[StringComparison]::Ordinal)){$tabs.Add($n)}
    } elseif(@('ControlType.Document','ControlType.Edit') -ccontains $c.ControlType.ProgrammaticName -and
           -not $c.IsOffscreen -and -not $c.IsPassword){
        $pattern=$null
        if($n.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern,[ref]$pattern)){$docs.Add($n)}
    }
    $kid=$walker.GetFirstChild($n)
    while($null -ne $kid){
        if($seen + $queue.Count -ge 384){$complete=$false;break}
        $queue.Enqueue($kid)
        $kid=$walker.GetNextSibling($kid)
    }
}
function IsFixtureSelected {
    if($tabs.Count -ne 1){return $false}
    $t=$tabs[0]
    $i=$t.Current
    $s=$null
    return ($i.ProcessId -eq $q.pid -and $i.Name.StartsWith($q.stem,[StringComparison]::Ordinal) -and
        $t.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern,[ref]$s) -and $s.Current.IsSelected)
}
$rootId=($root.GetRuntimeId() -join ',')
$selected=IsFixtureSelected
$equal=$false; $valueSetSupported=$false; $writable=$false; $storedPathProof=$false; $leafEdit=$false
if($complete -and $selected -and $docs.Count -eq 1 -and -not $p.HasExited){
    $doc=$docs[0]
    $i=$doc.Current
    $vp=$null
    $valueSetSupported=$doc.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$vp)
    $writable=$valueSetSupported -and -not $vp.Current.IsReadOnly
    $leafEdit=$i.ControlType.ProgrammaticName -ceq 'ControlType.Edit'
    $ti=$tabs[0].Current
    $storedPathProof=@($ti.HelpText,$ti.ItemStatus,$i.HelpText,$i.ItemStatus) -icontains $q.fullpath
    $pattern=$null
    if($i.ProcessId -eq $q.pid -and -not $i.IsPassword -and -not $i.IsOffscreen -and
        $doc.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern,[ref]$pattern) -and
        (IsFixtureSelected)){
        $max=$q.expected.Length + 3
        $v=$pattern.DocumentRange.GetText($max)
        $equal=($v.Length -lt $max -and
          [string]::Equals($v.TrimEnd([char]13,[char]10),[string]$q.expected,[StringComparison]::Ordinal) -and
          (IsFixtureSelected) -and -not $p.HasExited)
    }
}
function ExactFixtureStillCurrent {
    if ($p.HasExited -or [JarvisFixture.Focus]::GetForegroundWindow().ToInt64() -ne [long]$q.hwnd -or
        -not (IsFixtureSelected)) { return $false }
    $live=[Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$q.hwnd)
    $current=$doc.Current
    return ($null -ne $live -and $live.Current.ProcessId -eq $q.pid -and
        ($live.GetRuntimeId() -join ',') -ceq $rootId -and
        ($tabs[0].GetRuntimeId() -join ',') -ceq $tabId -and
        ($doc.GetRuntimeId() -join ',') -ceq $docId -and $current.ProcessId -eq $q.pid -and
        -not $current.IsPassword -and -not $current.IsOffscreen -and
        $current.ControlType.ProgrammaticName -ceq 'ControlType.Document' -and
        [JarvisFixture.Focus]::GetForegroundWindow().ToInt64() -eq [long]$q.hwnd)
}
function ExactSaveMenu($buffer) {
    if (-not (ExactFixtureStillCurrent) -or
        -not [string]::Equals([string]$vp.Current.Value,$buffer,[StringComparison]::Ordinal)) {return $false}
    $filter=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty,'File')
    $menu=$root.FindAll([Windows.Automation.TreeScope]::Descendants,$filter)
    $gate=$null
    if($menu.Count -ne 1 -or $menu[0].Current.ProcessId -ne $q.pid -or
       -not $menu[0].TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$gate) -or
       $gate.Current.ExpandCollapseState -ne [Windows.Automation.ExpandCollapseState]::Collapsed){ return $false }
    if(-not (ExactFixtureStillCurrent)){return $false}
    $gate.Expand()
    try {
        $owner=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ProcessIdProperty,[int]$q.pid)
        $menuType=[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,
            [Windows.Automation.ControlType]::MenuItem)
        $elapsed=[Diagnostics.Stopwatch]::StartNew()
        while($elapsed.ElapsedMilliseconds -lt 1000) {
            if(-not (ExactFixtureStillCurrent)){return $false}
            $surfaces=@($root)
            foreach($surface in [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children,$owner)) {
                $h=$surface.Current.NativeWindowHandle
                if($h -gt 0 -and $h -ne $q.hwnd -and
                   [JarvisFixture.Focus]::GetAncestor([IntPtr][long]$h,3).ToInt64() -eq [long]$q.hwnd){
                    $surfaces+=@($surface)
                }
            }
            $save=@()
            foreach($surface in $surfaces) {
                foreach($item in $surface.FindAll([Windows.Automation.TreeScope]::Descendants,$menuType)){
                    $current=$item.Current
                    if($current.ProcessId -eq $q.pid -and -not $current.IsOffscreen -and
                       $current.Name -cmatch '^(Kaydet|Save)(\s+Ctrl\+S)?$'){$save+=@($item)}
                }
            }
            if($save.Count -gt 1){return $false}
            if($save.Count -eq 1){
                $selectedSave=$save[0]
                $runtime=($selectedSave.GetRuntimeId() -join ',')
                $invoke=$null
                if(-not $selectedSave.Current.IsEnabled -or
                   -not $selectedSave.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke) -or
                   -not [string]::Equals([string]$vp.Current.Value,$buffer,[StringComparison]::Ordinal) -or
                   -not (ExactFixtureStillCurrent) -or ($selectedSave.GetRuntimeId() -join ',') -cne $runtime){return $false}
                $now=$selectedSave.Current
                if($now.ProcessId -ne $q.pid -or $now.IsOffscreen -or -not $now.IsEnabled -or
                   $now.Name -cnotmatch '^(Kaydet|Save)(\s+Ctrl\+S)?$' -or
                   [JarvisFixture.Focus]::GetForegroundWindow().ToInt64() -ne [long]$q.hwnd){return $false}
                $invoke.Invoke()
                return $true
            }
            Start-Sleep -Milliseconds 35
        }
        return $false
    } finally {
        if(-not $p.HasExited -and [JarvisFixture.Focus]::GetForegroundWindow().ToInt64() -eq [long]$q.hwnd -and
           $gate.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::Expanded){
            $gate.Collapse()
        }
    }
}
function DiskEquals($text) {
    try { return [string]::Equals([IO.File]::ReadAllText($q.fullpath).TrimEnd([char]13,[char]10),[string]$text,
                                  [StringComparison]::Ordinal) } catch { return $false }
}
function WaitForDisk($text) {
    for($i=0;$i -lt 35;$i++){
        if(DiskEquals $text){return $true}
        Start-Sleep -Milliseconds 40
    }
    return $false
}
$wrote=$false; $saveInvoked=$false; $saved=$false
if ($equal -and $writable -and -not $leafEdit) {
    $tabId=($tabs[0].GetRuntimeId() -join ',')
    $docId=($doc.GetRuntimeId() -join ',')
    if (ExactFixtureStillCurrent) {
        $prior=[string]$vp.Current.Value
        if ([string]::Equals($prior.TrimEnd([char]13,[char]10),[string]$q.expected,[StringComparison]::Ordinal) -and
            (DiskEquals $q.expected) -and (ExactFixtureStillCurrent) -and -not $vp.Current.IsReadOnly) {
            $changed=[string]$q.changed+$prior.Substring($q.expected.Length)
            $vp.SetValue($changed)
            if (ExactFixtureStillCurrent) {
                $wrote=[string]::Equals([string]$vp.Current.Value,$changed,[StringComparison]::Ordinal)
                if ($wrote) { $saveInvoked=ExactSaveMenu $changed }
            }
            if ($saveInvoked) { $saved=WaitForDisk $q.changed }
            # If Save did not start, undo only our exact test value on the same live tab.
            if (-not $saveInvoked -and (ExactFixtureStillCurrent) -and
                [string]::Equals([string]$vp.Current.Value,$changed,[StringComparison]::Ordinal)) {
                $vp.SetValue($prior)
            }
        }
    }
}
[pscustomobject]@{liveWriteVerified=$wrote; saveInvoked=$saveInvoked; exactDiskSaveVerified=$saved} |
    ConvertTo-Json -Compress
"""


if __name__ == "__main__":
    raise SystemExit(main())
