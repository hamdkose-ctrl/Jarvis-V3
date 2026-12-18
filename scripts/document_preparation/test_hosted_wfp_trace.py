from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from xml.etree.ElementTree import fromstring

from hosted_wfp_trace import matched_loopback_filters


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
