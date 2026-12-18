"""Disposable-runner WFP trace reader for a single AppContainer loopback control."""
from contextlib import contextmanager
from datetime import datetime
from ipaddress import ip_address
import subprocess
from xml.etree.ElementTree import parse, ParseError


def matched_loopback_filters(root, package_sid, attempt):
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    filters = set()
    for event in root.iter("netEvent"):
        if event.findtext("type") != "FWPM_NET_EVENT_TYPE_CLASSIFY_DROP":
            continue
        drop = event.find("classifyDrop")
        header = event.find("header")
        if drop is None or header is None:
            continue
        if (header.findtext("packageSid") != package_sid
                or header.findtext("ipProtocol") != "6"
                or drop.findtext("msFwpDirection") != "MS_FWP_DIRECTION_OUT"
                or drop.findtext("isLoopback") not in ("true", "1")):
            continue
        try:
            timestamp = datetime.fromisoformat(header.findtext("timeStamp", ""))
            address = ip_address(header.findtext("remoteAddrV4", ""))
            image = bytes.fromhex(header.findtext("appId/data", "")).decode("utf-16-le").rstrip("\0")
            port = int(header.findtext("remotePort", ""))
            filter_id = int(drop.findtext("filterId", ""))
        except (ValueError, UnicodeError):
            continue
        if (timestamp.tzinfo is not None and attempt.started <= timestamp <= attempt.finished
                and address == ip_address(attempt.address) and port == attempt.port
                and image.casefold() == attempt.native_image.casefold() and filter_id > 0):
            filters.add(filter_id)
    return sorted(filters)


@contextmanager
def capture(system, folder):
    """Only called after the enclosing runner verifies the disposable environment."""
    netsh = str(system / "netsh.exe")
    def run(*args):
        return subprocess.run([netsh, "wfp", "capture", *args], check=True,
                              timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run("start", "cab=on", "traceonly=off", f"file={folder / 'trace'}")
    try:
        yield
    finally:
        run("stop")


def check_archive(system, folder, package_sid, attempt):
    if attempt is None:
        return {"state":"no_eligible_attempt", "filters":[]}
    cabinet = folder / "trace.cab"
    if not cabinet.is_file() or cabinet.stat().st_size > 64 * 1024 * 1024:
        return {"state":"trace_archive_unavailable", "filters":[]}
    try:
        subprocess.run([str(system/"expand.exe"), str(cabinet), "-F:wfpdiag.xml", str(folder)],
                       check=True, timeout=25, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        report = folder / "wfpdiag.xml"
        if report.stat().st_size > 64 * 1024 * 1024:
            return {"state":"trace_report_too_large", "filters":[]}
        filters = matched_loopback_filters(parse(report).getroot(), package_sid, attempt)
    except (OSError, ParseError, subprocess.SubprocessError):
        return {"state":"trace_report_unavailable", "filters":[]}
    return {"state":"matched_outbound_drop" if filters else "no_exact_drop", "filters":filters}
