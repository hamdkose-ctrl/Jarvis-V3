"""One typed Windows Worker. Only observed postconditions can become receipts."""

import asyncio
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic

from .capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from .catalog import Catalog, CatalogEntry
from .core import Authorization
from .windows_device import APPLICATIONS, Level, Window, WindowsDevice, installation_paths
from .worker import WorkerResult

WINDOW_WAIT = 5.0
_ZONE = ArgumentSpec("zone", ValueKind.TEXT)
_LEVEL = ArgumentSpec("level", ValueKind.INTEGER, requires_request_percent=True)
_APP = ArgumentSpec("app", ValueKind.TEXT, literal_ids=tuple(APPLICATIONS))


def _capability(key, summary, argument, result, effect, *, level_labels=(), level_subject=None):
    return Capability(key, "pc", "pc", summary, Support.SUPPORTED, (argument,), result, effect,
                      requires_trusted_control=effect is EffectKind.LOCAL_CHANGE,
                      allow_direct_local_text=(argument.requires_request_percent or key == "pc.open_app"),
                      local_level_labels=level_labels, local_level_subject=level_subject)


_CAPABILITIES = (
    _capability("clock.read", "Yerel saat (zone=local)", _ZONE, ValueKind.TEXT, EffectKind.READ_ONLY),
    _capability("date.read", "Yerel tarih (zone=local)", _ZONE, ValueKind.TEXT, EffectKind.READ_ONLY),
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


class WindowsWorker:
    catalog = Catalog(CapabilityHub(_CAPABILITIES), tuple(
        CatalogEntry(c.capability_id, c.capability_id, c.summary) for c in _CAPABILITIES))

    def __init__(self, device: WindowsDevice):
        self.device = device
        self.registry = {c.capability_id: self for c in self.catalog.hub.capabilities}

    async def run(self, authorization: Authorization) -> WorkerResult:
        cancelled = Event()
        try:
            return await asyncio.to_thread(self._perform, authorization, cancelled)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def _perform(self, authorization, cancelled):
        action = authorization.proposal
        key = action.capability_id
        value = action.arguments[0].value

        def result(observed=None, detail=""):
            return WorkerResult(key, authorization.request.request_id, action.arguments,
                                observed, detail)

        attempted = False
        try:
            if key in ("clock.read", "date.read"):
                if value != "local":
                    return result(detail="Yalnız yerel saat ve tarih destekleniyor.")
                now = datetime.now()
                return result(now.strftime("%H:%M:%S") if key == "clock.read" else now.date().isoformat())
            if key in ("pc.set_volume", "pc.set_brightness"):
                if type(value) is not int or not 0 <= value <= 100:
                    return result(detail="Seviye 0–100 arası tam sayı olmalı.")
                before = self.device.read_level(key)
                if not _valid_level(before):
                    return result(detail="Desteklenen tek cihaz doğrulanamadı.")
                if cancelled.is_set():
                    return result(detail="İşlem iptal edildi.")
                if before.value != value:
                    attempted = True
                    self.device.write_level(key, before.target, value)
                after = self.device.read_level(key)
                if not _valid_level(after) or after.target != before.target:
                    return result(detail="Etki belirsiz. Aynı cihaz tekrar okunamadı.")
                if after.value != value:
                    return result(detail=f"İstenen seviye doğrulanmadı. Okunan değer {after.value}.")
                return result(after.value)
            if key not in ("pc.open_app", "pc.close_app") or value not in APPLICATIONS:
                return result(detail="Uygulama desteklenmiyor.")
            path = self.device.application(value)
            if not isinstance(path, Path) or path not in installation_paths(value):
                return result(detail="Tek bir uygulama kurulumu doğrulanamadı.")
            windows = self.device.windows(path)
            opening = key == "pc.open_app"
            if not _valid_windows(windows, path) or (not opening and len(windows) != 1):
                return result(detail="Hedef pencere doğrulanamadı veya birden fazla pencere var.")
            if cancelled.is_set():
                return result(detail="İşlem iptal edildi.")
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
                    return result(bool(observed))
                if monotonic() >= deadline or cancelled.wait(0.1):
                    break
            return result(detail="Etki belirsiz. Hedef pencere durumu doğrulanamadı.")
        except (OSError, ValueError):
            if not attempted:
                return result(detail="Windows hedefi okunamadı. İşlem uygulanmadı.")
            return result(detail="Windows erişimi veya doğrulama başarısız. Etki belirsiz.")
