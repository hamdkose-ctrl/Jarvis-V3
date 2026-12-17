"""Local OCR for a verified foreground window; only an exact-line match leaves the helper."""

import json
import subprocess
from time import monotonic


_SETUP = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] > $null
[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime] > $null
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $p = $_.GetParameters()
    $_.Name -ceq 'AsTask' -and $_.IsGenericMethodDefinition -and $p.Length -eq 1 -and
    $p[0].ParameterType.IsGenericType -and $p[0].ParameterType.GetGenericTypeDefinition().Name -ceq 'IAsyncOperation`1'
}
if (@($asTask).Count -ne 1) { throw 'WinRT binding unavailable' }
function Await($op, [Type]$kind) {
    $task = $asTask.MakeGenericMethod($kind).Invoke($null, @($op))
    if (-not $task.Wait(4000)) { throw 'OCR operation timed out' }
    return $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('tr-TR'))
if ($null -eq $engine) { throw 'Turkish OCR is unavailable' }
function ReadLines($stream) {
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $observed = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        foreach ($line in $observed.Lines) { $line.Text }
    } finally { $bitmap.Dispose() }
}
"""


FILE_MEASUREMENT_SCRIPT = _SETUP + r"""
$path = [Console]::ReadLine() | ConvertFrom-Json
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try { foreach ($line in (ReadLines $stream)) { [Console]::WriteLine($line) } }
finally { $stream.Dispose() }
"""

_WINDOW_MATCH = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$r=[Console]::ReadLine() | ConvertFrom-Json
$ownerProcess=[Diagnostics.Process]::GetProcessById([int]$r.pid)
$rootId = $null
function InspectVisibleText {
    if ($ownerProcess.HasExited -or $ownerProcess.StartTime.ToFileTimeUtc() -ne [long]$r.started) { throw 'Wrong process lifetime' }
    $root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$r.handle)
    if ($null -eq $root -or $root.Current.ProcessId -ne $r.pid -or $root.Current.IsOffscreen) {
        throw 'Wrong window'
    }
    $identity = $root.GetRuntimeId() -join ','
    if (-not $identity -or ($null -ne $rootId -and $identity -cne $rootId)) { throw 'Changed window' }
    $walker = [Windows.Automation.TreeWalker]::RawViewWalker
    $queue = [Collections.Generic.Queue[Windows.Automation.AutomationElement]]::new()
    $queue.Enqueue($root)
    $visited = 0
    $found = $false
    while ($queue.Count -gt 0) {
        $element = $queue.Dequeue()
        $visited++
        $c = $element.Current
        if ($c.ProcessId -ne $r.pid -or $c.IsPassword) { throw 'Unsafe window contents' }
        $type = $c.ControlType.ProgrammaticName
        if (-not $found -and $visited -gt 1 -and -not $c.IsOffscreen -and $type -and
            @('ControlType.Pane','ControlType.Custom','ControlType.Edit','ControlType.Document') -cnotcontains $type) {
            $pattern = $null
            if (-not $element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)) {
                $readable = $type -ceq 'ControlType.Text'
                foreach ($kind in @([Windows.Automation.InvokePattern]::Pattern,
                                    [Windows.Automation.SelectionItemPattern]::Pattern,
                                    [Windows.Automation.ExpandCollapsePattern]::Pattern,
                                    [Windows.Automation.TogglePattern]::Pattern)) {
                    if ($readable -or $element.TryGetCurrentPattern($kind,[ref]$pattern)) { $readable = $true; break }
                }
                if ($readable) {
                    $name = ([regex]::Replace(([string]$c.Name).Normalize(), '\s+', ' ')).Trim()
                    $found = [string]::Equals($name,[string]$r.text,[StringComparison]::Ordinal)
                }
            }
        }
        $child = $walker.GetFirstChild($element)
        while ($null -ne $child) {
            if ($visited + $queue.Count -ge 256) { throw 'Incomplete window observation' }
            $queue.Enqueue($child)
            $child = $walker.GetNextSibling($child)
        }
    }
    return @{root=$identity;found=$found}
}
try {
    $initial = InspectVisibleText
    $rootId = $initial.root
    if ($initial.found) {
        @{method='uia'} | ConvertTo-Json -Compress
        return
    }
""" + _SETUP + r"""
Add-Type -AssemblyName System.Drawing
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @"
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
public static class JarvisWindowPixels {
 [StructLayout(LayoutKind.Sequential)] struct Rect { public int L,T,R,B; }
 [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr mode);
 [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr w,out uint pid);
 [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr w,out Rect r);
 [DllImport("user32.dll")] static extern bool IsIconic(IntPtr w);
 [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr w,IntPtr dc,uint flags);
 public static byte[] Read(long handle,uint pid) {
    var w=(IntPtr)handle;
    uint actual;
    var before=SetThreadDpiAwarenessContext((IntPtr)(-4));
    if(before==IntPtr.Zero) throw new InvalidOperationException("Unavailable DPI context");
    try {
     Rect r;
     if(w!=GetForegroundWindow() || GetWindowThreadProcessId(w,out actual)==0 || actual!=pid
       || IsIconic(w) || !GetWindowRect(w,out r)) throw new InvalidOperationException("Wrong window");
     int x=r.R-r.L, y=r.B-r.T;
     if(x<32 || y<32 || x>3840 || y>2400) throw new InvalidOperationException("Outside capture bounds");
     using(var b=new Bitmap(x,y,PixelFormat.Format32bppRgb))
     using(var g=Graphics.FromImage(b))
     using(var stream=new MemoryStream()) {
       var dc=g.GetHdc();
       try { if(!PrintWindow(w,dc,2)) throw new InvalidOperationException("Pixels unavailable"); }
       finally {g.ReleaseHdc(dc);}
       ushort changes=0;
       int sample=b.GetPixel(x/2,y/2).ToArgb();
       for(int j=8;j<y-8 && changes<8;j+=11)
         for(int i=8;i<x-8 && changes<8;i+=11)
           if (b.GetPixel(i,j).ToArgb()!=sample) changes++;
       if(changes<8 || w!=GetForegroundWindow() || GetWindowThreadProcessId(w,out actual)==0 || actual!=pid)
         throw new InvalidOperationException("Pixels unverified");
       b.Save(stream,ImageFormat.Png);
       return stream.ToArray();
     }
    } finally { SetThreadDpiAwarenessContext(before); }
 }
}
"@
[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] > $null
[Windows.Storage.Streams.DataWriter,Windows.Storage.Streams,ContentType=WindowsRuntime] > $null
    $current = InspectVisibleText
    if ($current.found) {
        @{method='uia'} | ConvertTo-Json -Compress
        return
    }
    $pixels = [JarvisWindowPixels]::Read([long]$r.handle,[uint32]$r.pid)
    [void](InspectVisibleText)
    $stream=[Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
    try {
        $writer=[Windows.Storage.Streams.DataWriter]::new($stream)
        try {
            $writer.WriteBytes($pixels)
            [void](Await ($writer.StoreAsync()) ([uint32]))
            [void]$writer.DetachStream()
        } finally { $writer.Dispose() }
        $stream.Seek(0)
        $found=$false
        foreach ($line in (ReadLines $stream)) {
            $name=([regex]::Replace($line.Normalize(), '\s+', ' ')).Trim()
            if ([string]::Equals($name,[string]$r.text,[StringComparison]::Ordinal)) { $found=$true; break }
        }
        [void](InspectVisibleText)
        @{method=$(if ($found) { 'ocr' } else { $null })} | ConvertTo-Json -Compress
    } finally { $stream.Dispose() }
} finally { $ownerProcess.Dispose() }
"""


def find_visible_line(window, text, *, cancelled):
    from .windows_device import _system_powershell

    deadline = monotonic() + 12
    payload = json.dumps({"handle": window.handle, "pid": window.pid,
                          "started": window.process_started, "text": text}) + "\n"
    try:
        if cancelled.is_set():
            raise OSError("cancelled")
        with subprocess.Popen(
            [str(_system_powershell()), "-NoProfile", "-NonInteractive", "-Command", _WINDOW_MATCH],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
        ) as child:
            try:
                while not cancelled.is_set():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        break
                    try:
                        output, _ = child.communicate(payload, timeout=min(remaining, 0.05))
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
                else:
                    raise OSError("cancelled")
                if remaining <= 0 or cancelled.is_set() or child.returncode != 0:
                    raise OSError("local screen read did not complete")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        result = json.loads(output.lstrip("\ufeff"))
        if type(result) is not dict or set(result) != {"method"} or result["method"] not in ("uia", "ocr", None):
            raise ValueError("invalid local proof")
        return result["method"]
    except (OSError, ValueError, subprocess.SubprocessError):
        raise OSError("Local screen read unavailable for this window") from None
