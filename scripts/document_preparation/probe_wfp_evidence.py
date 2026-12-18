"""Developer-only correlation of a disposable TCP probe and Security events 5157/5152."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
import ctypes as C
from ctypes import wintypes as W
import subprocess
from xml.etree import ElementTree as ET

_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
_PROVIDER = "Microsoft-Windows-Security-Auditing"


@dataclass(frozen=True)
class ConnectionAttempt:
    pid: int
    native_image: str
    address: str
    port: int
    started: datetime
    finished: datetime

    def __post_init__(self):
        if (type(self.pid) is not int or self.pid < 1
                or not self.native_image.casefold().startswith("\\device\\")
                or type(self.port) is not int or not 1 <= self.port <= 65535
                or not ip_address(self.address).is_loopback
                or any(value.tzinfo is None or value.utcoffset() != timedelta(0)
                       for value in (self.started, self.finished))
                or not timedelta(0) <= self.finished - self.started <= timedelta(minutes=1)):
            raise ValueError("invalid_fixture_connection_attempt")


def _number(value):
    if value is None:
        raise ValueError("missing_number")
    return int(value, 16 if value.casefold().startswith("0x") else 10)


def matching_block_records(events, attempt, *, event_id="5157"):
    if event_id not in ("5157", "5152"):
        raise ValueError("unrecognized_filtering_platform_event")
    process_field = "ProcessID" if event_id == "5157" else "ProcessId"
    target_address = ip_address(attempt.address)
    matches = set()
    for raw in events:
        if not isinstance(raw, str) or len(raw) > 32768 or "<!DOCTYPE" in raw.upper():
            continue
        try:
            element = ET.fromstring(raw)
            if element.tag != _NS + "Event":
                continue
            system = element.find(_NS + "System")
            if (system is None or system.findtext(_NS + "EventID") != event_id
                    or system.findtext(_NS + "Channel") != "Security"):
                continue
            provider = system.find(_NS + "Provider")
            stamp = system.find(_NS + "TimeCreated")
            if provider is None or provider.get("Name") != _PROVIDER or stamp is None:
                continue
            at = datetime.fromisoformat(stamp.get("SystemTime", ""))
            if at.tzinfo is None or not attempt.started <= at <= attempt.finished:
                continue
            fields = {}
            for row in element.findall(f"{_NS}EventData/{_NS}Data"):
                name = row.get("Name")
                if name in fields:
                    raise ValueError("duplicate_event_field")
                fields[name] = row.text
            if (_number(fields.get(process_field)) != attempt.pid
                    or (fields.get("Application") or "").casefold() != attempt.native_image.casefold()
                    or fields.get("Direction") != "%%14593"
                    or ip_address(fields.get("DestAddress")) != target_address
                    or _number(fields.get("DestPort")) != attempt.port or fields.get("Protocol") != "6"):
                continue
            record = _number(system.findtext(_NS + "EventRecordID"))
            if record > 0:
                matches.add(record)
        except (ET.ParseError, ValueError, TypeError):
            continue
    return tuple(sorted(matches))


def native_image_path(executable):
    path = Path(executable).resolve(strict=True)
    if not path.is_absolute() or len(path.drive) != 2 or path.drive[1] != ":":
        raise ValueError("local_executable_required")
    query = C.WinDLL("kernel32", use_last_error=True).QueryDosDeviceW
    query.argtypes = (W.LPCWSTR, W.LPWSTR, W.DWORD)
    query.restype = W.DWORD
    output = C.create_unicode_buffer(4096)
    if not query(path.drive, output, len(output)):
        raise OSError("native_image_mapping_unavailable")
    return output.value + str(path)[2:]


def read_matching_security_records(attempt):
    # This never enables auditing or requests elevation. Retrieve only the
    # named listener port and short time window. Never print event bodies.
    times = [value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
             for value in (attempt.started - timedelta(milliseconds=1), attempt.finished + timedelta(milliseconds=1))]
    xpath = ("*[System[(EventID=5157 or EventID=5152) and TimeCreated[@SystemTime >= '" + times[0]
             + "' and @SystemTime <= '" + times[1] + "']] and EventData[Data[@Name='DestPort']='"
             + str(attempt.port) + "']]")
    windows = C.create_unicode_buffer(32768)
    get_windows = C.WinDLL("kernel32", use_last_error=True).GetWindowsDirectoryW
    get_windows.argtypes, get_windows.restype = (W.LPWSTR, W.UINT), W.UINT
    size = get_windows(windows, len(windows))
    if not 0 < size < len(windows):
        raise OSError("windows_directory_unavailable")
    exe = Path(windows.value) / "System32" / "wevtutil.exe"
    result = subprocess.run(
        [str(exe), "qe", "Security", f"/q:{xpath}", "/c:32", "/f:xml", "/e:Events"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False, creationflags=0x08000000)
    if result.returncode:
        return "security_log_unavailable", ()
    raw = result.stdout
    if len(raw) > 1_048_576:
        return "event_output_limit", ()
    try:
        tree = ET.fromstring(raw)
    except ET.ParseError:
        return ("no_matching_event", ()) if not raw.strip() else ("event_output_unreadable", ())
    events = tuple(ET.tostring(node, encoding="unicode") for node in tree)
    matches = matching_block_records(events, attempt)
    if matches:
        return "matched_connection_block_5157", matches
    packets = matching_block_records(events, attempt, event_id="5152")
    return ("matched_packet_drop_5152" if packets else "no_matching_event"), packets
