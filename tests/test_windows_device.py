"""Run the real panel script with only the Windows display provider replaced."""

import sys
import unittest
from unittest.mock import patch

from jarvis import windows_device


_CIM_FIXTURE = r"""
function Get-CimInstance {
    param($Namespace, $ClassName)
    if ($Namespace -ne 'root/wmi') { throw 'wrong namespace' }
    switch ($ClassName) {
        'WmiMonitorBrightness' {
            [pscustomobject]@{Active=$true; InstanceName='test-panel'; Level=@(99,100); CurrentBrightness=100}
        }
        'WmiMonitorBrightnessMethods' {
            [pscustomobject]@{Active=$true; InstanceName='test-panel'}
        }
        default { throw 'wrong class' }
    }
}
function Invoke-CimMethod {
    param($InputObject, $MethodName, $Arguments)
    if ($MethodName -ne 'WmiSetBrightness' -or $Arguments.Timeout -ne 0) { throw 'wrong invocation' }
    __PROVIDER_RESULT__
}
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell only")
class PanelAdapterTests(unittest.TestCase):
    def write(self, result, *, target="test-panel", level=99):
        fixture_script = _CIM_FIXTURE.replace("__PROVIDER_RESULT__", result)
        with patch.object(windows_device, "_PANEL", fixture_script + windows_device._PANEL):
            windows_device.WindowsDevice().write_level("pc.set_brightness", target, level)

    def test_numeric_success_and_provider_result_without_numeric_status(self):
        # CIM completing a call is not a receipt. WindowsWorker separately
        # requires the same panel and requested level on the next real read.
        for result in ("[pscustomobject]@{ReturnValue=[uint32]0}",
                       "[pscustomobject]@{ReturnValue=$true}",
                       "[pscustomobject]@{ReturnValue=$false}",
                       "[pscustomobject]@{}"):
            with self.subTest(result=result):
                self.assertIsNone(self.write(result))

    def test_cim_exception_nonzero_status_or_unexpected_type_fails(self):
        for result in ("throw 'provider rejected the write'",
                       "[pscustomobject]@{ReturnValue=[uint32]2}",
                       "[pscustomobject]@{ReturnValue='0'}"):
            with self.subTest(result=result):
                with self.assertRaises(OSError):
                    self.write(result)

    def test_wrong_panel_and_unsupported_level_cannot_write(self):
        for target, level in (("unknown-panel", 99), ("test-panel", 98)):
            with self.subTest(target=target, level=level):
                with self.assertRaises(OSError):
                    self.write("[pscustomobject]@{ReturnValue=[uint32]0}", target=target, level=level)
