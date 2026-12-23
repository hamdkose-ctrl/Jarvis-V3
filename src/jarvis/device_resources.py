"""Windows resource observations for the canonical scheduler.

No GPU, driver or optional model is required for basic work. Unknown observations
are not zero and never interpreted as infinite capacity. NVIDIA telemetry is
optional and only used for an unambiguous single NVIDIA device.
"""

from dataclasses import dataclass
import ctypes
import os
from threading import Lock
from pathlib import Path

from .scheduler import CapacityDemand


@dataclass(frozen=True, slots=True)
class ResourceSnapshot:
    ram_available_bytes: int | None
    cpu_available_millicores: int | None
    vram_available_bytes: int | None = None
    gpu_available_millicores: int | None = None

    def __post_init__(self):
        for value in (self.ram_available_bytes, self.cpu_available_millicores,
                      self.vram_available_bytes, self.gpu_available_millicores):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("invalid resource observation")

    def admission_budget(self) -> tuple[CapacityDemand, ...]:
        """Conservative live available capacity, before pending reservations.

        Zero and unknown do not grant any capacity. Reservations are subtracted
        by the single ReservationBook, even if a running process has already
        consumed part of the memory; this errs toward waiting, not overbooking.
        """
        return tuple(CapacityDemand(key, amount) for key, amount in (
            ("ram_bytes", self.ram_available_bytes),
            ("cpu_millicores", self.cpu_available_millicores),
            ("vram_bytes", self.vram_available_bytes),
            ("gpu_millicores", self.gpu_available_millicores),
        ) if amount is not None and amount > 0)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("memory_load", ctypes.c_uint32)] + [
        (key, ctypes.c_uint64) for key in ("total_phys", "available_phys",
            "total_page_file", "available_page_file", "total_virtual",
            "available_virtual", "available_extended_virtual")]


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    def ticks(self):
        return (self.high << 32) | self.low


def _available_cpu(previous, current, logical_cpus):
    """GetSystemTimes kernel includes idle; use measured deltas, no fixed cap."""
    if previous is None or current is None or not 1 <= logical_cpus <= 64:
        return None
    idle, kernel, user = (b - a for a, b in zip(previous, current))
    total = kernel + user
    if min(idle, kernel, user) < 0 or not total or idle > kernel:
        return None
    return logical_cpus * 1000 * idle // total


class _NvmlMemory(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("total", "free", "used")]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


def _gpu_observation(memory, utilization):
    free = (int(memory.free) if memory is not None and
            memory.total > 0 and memory.free <= memory.total else None)
    available = (1000 - int(utilization.gpu) * 10 if utilization is not None
                 and utilization.gpu <= 100 else None)
    return free, available


class NvidiaResourceProbe:
    """Optional NVML read-only telemetry, not a CUDA allocation guarantee.

    NVIDIA NVML API: https://docs.nvidia.com/deploy/nvml-api/latest/
    Only an unambiguous single NVIDIA GPU is admitted under generic VRAM/GPU
    resource keys. Multi-device scheduling needs explicit device identities.
    Load only the Windows driver DLL from System32; never PATH or the cwd.
    """

    def __init__(self, *, _library=None):
        if _library is None:
            if os.name != "nt":
                raise OSError("Windows NVML unavailable")
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            system_dir = kernel.GetSystemDirectoryW
            system_dir.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
            system_dir.restype = ctypes.c_uint
            buffer = ctypes.create_unicode_buffer(32768)
            size = system_dir(buffer, len(buffer))
            if not 0 < size < len(buffer):
                raise OSError("Windows system directory unavailable")
            _library = ctypes.CDLL(str(Path(buffer.value) / "nvml.dll"),
                                   winmode=0x00000800)
        self._lib = _library
        self._lock = Lock()
        signatures = {
            "nvmlInit_v2": [],
            "nvmlShutdown": [],
            "nvmlDeviceGetCount_v2": [ctypes.POINTER(ctypes.c_uint)],
            "nvmlDeviceGetHandleByIndex_v2": [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
            "nvmlDeviceGetMemoryInfo": [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)],
            "nvmlDeviceGetUtilizationRates": [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)],
        }
        for name, arguments in signatures.items():
            method = getattr(self._lib, name)
            method.argtypes = arguments
            method.restype = ctypes.c_int

    def sample(self):
        with self._lock:
            lib = self._lib
            if lib.nvmlInit_v2() != 0:
                return None, None
            try:
                count, handle = ctypes.c_uint(), ctypes.c_void_p()
                if (lib.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or count.value != 1
                        or lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0
                        or not handle.value):
                    return None, None
                memory, utilization = _NvmlMemory(), _NvmlUtilization()
                mem_ok = lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory)) == 0
                util_ok = lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(utilization)) == 0
                return _gpu_observation(memory if mem_ok else None,
                                        utilization if util_ok else None)
            finally:
                lib.nvmlShutdown()


class WindowsResourceProbe:
    """Sample on admission events; no polling thread or model calls."""

    def __init__(self, *, gpu_probe=None):
        if os.name != "nt":
            raise OSError("Windows resource probe unavailable")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._memory = kernel.GlobalMemoryStatusEx
        self._memory.argtypes = [ctypes.POINTER(_MemoryStatus)]
        self._memory.restype = ctypes.c_int
        self._times = kernel.GetSystemTimes
        self._times.argtypes = [ctypes.POINTER(_FileTime)] * 3
        self._times.restype = ctypes.c_int
        self._previous = None
        self._lock = Lock()
        if gpu_probe is None:
            try:
                gpu_probe = NvidiaResourceProbe()
            except (OSError, AttributeError):
                pass
        self._gpu_probe = gpu_probe

    def sample(self) -> ResourceSnapshot:
        with self._lock:
            memory = _MemoryStatus()
            memory.length = ctypes.sizeof(memory)
            ram = (int(memory.available_phys) if self._memory(ctypes.byref(memory))
                   and memory.available_phys <= memory.total_phys and memory.total_phys > 0 else None)
            times = [_FileTime() for _ in range(3)]
            current = (tuple(t.ticks() for t in times)
                       if self._times(*(ctypes.byref(t) for t in times)) else None)
            cpu = _available_cpu(self._previous, current, os.cpu_count() or 0)
            if current is not None:
                self._previous = current
        # GPU driver calls are independent of CPU accounting lock.
        vram, gpu = (None, None) if self._gpu_probe is None else self._gpu_probe.sample()
        return ResourceSnapshot(ram, cpu, vram, gpu)
