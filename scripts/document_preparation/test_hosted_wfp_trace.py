from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from hosted_wfp_trace import check_recent_events, matched_loopback_filters


SID = "S-1-15-2-123-456"
TIME = "2026-12-18T21:45:01Z"
IMAGE = r"\Device\HarddiskVolume2\temp\python.exe"
HEX = (IMAGE + "\0").encode("utf-16-le").hex()
ATTEMPT = SimpleNamespace(port=51234, native_image=IMAGE, address="127.0.0.1",
                          started=datetime(2026, 12, 18, 21, 45, tzinfo=timezone.utc),
                          finished=datetime(2026, 12, 18, 21, 45, 2, tzinfo=timezone.utc))


def event():
    return f"""<netEvents><netEvent><header><timeStamp>{TIME}</timeStamp>
    <packageSid>{SID}</packageSid><ipProtocol>6</ipProtocol>
    <remoteAddrV4>127.0.0.1</remoteAddrV4><remotePort>51234</remotePort>
    <appId><data>{HEX}</data></appId></header><type>FWPM_NET_EVENT_TYPE_CLASSIFY_DROP</type>
    <classifyDrop><filterId>88</filterId><msFwpDirection>MS_FWP_DIRECTION_OUT</msFwpDirection>
    <isLoopback>true</isLoopback></classifyDrop></netEvent></netEvents>"""


class TraceTests(unittest.TestCase):
    def test_matching_appcontainer_loopback_drop(self):
        self.assertEqual(matched_loopback_filters(fromstring(event()), SID, ATTEMPT), [88])

    def test_unrelated_events_are_not_proof(self):
        for old, new in [(SID, SID + "-7"), ("51234", "51235"), ("127.0.0.1", "127.0.0.2"),
                         (HEX, "0102"), (TIME, "2026-12-18T21:44:59Z"), (">6<", ">17<"),
                         ("_OUT", "_IN"), (">true<", ">false<"), ("CLASSIFY_DROP", "CLASSIFY_ALLOW")]:
            with self.subTest(old=old):
                self.assertEqual(matched_loopback_filters(
                    fromstring(event().replace(old, new)), SID, ATTEMPT), [])

    def test_reads_direct_snapshot_and_accepts_item_shape(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            def run(args, **kwargs):
                self.assertEqual(args[1:4], ["wfp", "show", "netevents"])
                self.assertEqual(args[-1], "timewindow=30")
                (folder/"netevents.xml").write_text(
                    event().replace("<netEvent>", "<item>").replace("</netEvent>", "</item>"),
                    encoding="utf-8")
            with patch("hosted_wfp_trace.subprocess.run", side_effect=run):
                self.assertEqual(check_recent_events(folder, folder, SID, ATTEMPT),
                                 {"state":"matched_outbound_drop","filters":[88]})

    def test_missing_snapshot_is_inconclusive(self):
        with TemporaryDirectory() as root, patch("hosted_wfp_trace.subprocess.run"):
            folder = Path(root)
            self.assertEqual(check_recent_events(folder, folder, SID, ATTEMPT),
                             {"state":"direct_report_missing","filters":[]})
