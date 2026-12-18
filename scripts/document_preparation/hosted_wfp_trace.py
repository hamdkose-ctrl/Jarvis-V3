"""Disposable-runner WFP trace reader for a single AppContainer loopback control."""
from datetime import datetime
from ipaddress import ip_address
import subprocess
from xml.etree.ElementTree import parse, ParseError


def matched_loopback_filters(root, package_sid, attempt):
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    filters = set()
    for event in root.iter():
        if event.tag not in ("netEvent", "item"):
            continue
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


def check_recent_events(system, folder, package_sid, attempt):
    """Query the live WFP event store without starting a capture or changing options."""
    report = folder / "netevents.xml"
    args = [str(system/"netsh.exe"), "wfp", "show", "netevents",
            f"file={report}", "timewindow=30"]
    try:
        subprocess.run(args, check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return {"state":"direct_query_failed","filters":[]}
    if not report.is_file():
        return {"state":"direct_report_missing","filters":[]}
    if report.stat().st_size > 32 * 1024 * 1024:
        return {"state":"direct_report_too_large","filters":[]}
    try:
        filters = matched_loopback_filters(parse(report).getroot(), package_sid, attempt)
    except (OSError, ParseError):
        return {"state":"direct_report_unreadable","filters":[]}
    return {"state":"matched_outbound_drop" if filters else "direct_report_no_exact_drop",
            "filters":filters}
