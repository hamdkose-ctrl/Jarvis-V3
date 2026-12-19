from datetime import datetime, timezone
import unittest
from xml.sax.saxutils import escape

from probe_wfp_evidence import ConnectionAttempt, matching_block_records

XML = """<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
<System><Provider Name="{provider}"/><EventID>{event_id}</EventID><Channel>{channel}</Channel>
<TimeCreated SystemTime="{time}"/><EventRecordID>{number}</EventRecordID></System>
<EventData><Data Name="ProcessID">{pid}</Data><Data Name="Application">{image}</Data>
<Data Name="Direction">{direction}</Data><Data Name="DestAddress">{address}</Data>
<Data Name="DestPort">{port}</Data><Data Name="Protocol">{protocol}</Data>{extra}</EventData></Event>"""

def event(**fields):
    values = dict(provider="Microsoft-Windows-Security-Auditing",event_id=5157,channel="Security",
                  time="2026-12-18T15:55:00.123456700Z",number=53,pid="0x60",
                  image=r"\device\harddiskvolume42\fixture\python.exe",direction="%%14593",
                  address="127.0.0.1",port=55214,protocol=6,extra="")
    values.update(fields)
    return XML.format(**values)


class WfpEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.attempt = ConnectionAttempt(96, r"\Device\HarddiskVolume42\fixture\python.exe",
                                         "127.0.0.1", 55214,
                                         datetime(2026,12,18,15,55,tzinfo=timezone.utc),
                                         datetime(2026,12,18,15,55,1,tzinfo=timezone.utc))

    def test_exact_outbound_block_by_pid_image_endpoint_and_time(self):
        self.assertEqual(matching_block_records([event(), event(pid="96"), event(number=54)], self.attempt),
                         (53, 54))

    def test_unrelated_events_and_untrusted_fields_cannot_prove_denial(self):
        variants = [
            dict(pid="95"), dict(image=r"\device\harddiskvolume99\fixture\python.exe"),
            dict(image=r"\device\harddiskvolume42\other\python.exe"), dict(port=55213),
            dict(address="127.0.0.2"), dict(protocol=17), dict(direction="%%14592"),
            dict(event_id=5156), dict(channel="Application"), dict(provider="Other"),
            dict(time="2026-12-18T15:54:59Z"), dict(time="2026-12-18T15:55:02Z"),
            dict(time="2026-12-18T15:55:00.0000000"), dict(number=0),
            dict(extra='<Data Name="ProcessID">96</Data>'),
        ]
        for values in variants:
            with self.subTest(values=values):
                self.assertEqual(matching_block_records([event(**values)], self.attempt), ())
        self.assertEqual(matching_block_records(["<broken>", " " * 33000], self.attempt), ())
