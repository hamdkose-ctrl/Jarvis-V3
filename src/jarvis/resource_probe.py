"""Windows resource observations for the canonical scheduler.

No GPU, driver or optional model is required for basic work. Unknown observations
are not zero, and never interpreted as infinite capacity. GPU adapters can later
supply actual device-specific observations from a measured supported backend.
"""

from dataclasses import dataclass
import ctypes
import os
from threading import Lock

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


class WindowsResourceProbe:
    """Sample on admission events; no polling thread or model calls."""

    def __init__(self):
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
            return ResourceSnapshot(ram, cpu)
