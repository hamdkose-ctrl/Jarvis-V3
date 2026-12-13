import unittest
from voice_probe import words, edits, percentile, summarize, kulak_padding

class ProbeMetrics(unittest.TestCase):
    def test_turkish(self):
        self.assertEqual(words("İSTANBUL'da IŞIK"),['istanbulda','ışık'])
    def test_negation_not_erased(self):
        self.assertNotEqual(words('sesi aç'),words('sesi açma'))
    def test_numbers_not_erased(self):
        self.assertEqual(edits(words('sesi 20 yap'),words('sesi 70 yap')),1)
    def test_kulak_ctc_padding(self):
        for length in (160, 1000, 16000, 16001):
            pad=kulak_padding(length)
            self.assertGreaterEqual(pad,0)
            self.assertEqual(((length+pad+80)//160)%8,0)
    def test_percentile(self):
        self.assertEqual(percentile(list(range(1,21)),.95),19)
        self.assertIsNone(percentile([],.95))
    def test_missing_endpoints_and_silence(self):
        rows=[dict(reference_words=3,edits=0,exact=True,critical=True,endpoint_ms=250),
              dict(reference_words=3,edits=1,exact=False,critical=True,endpoint_ms=None),
              dict(reference_words=0,edits=1,exact=False,critical=False,endpoint_ms=None)]
        s=summarize(rows)
        self.assertEqual(s['critical_exact_transcript'],1)
        self.assertEqual(s['endpoint_unmeasured'],1)
        self.assertEqual(s['silent_false_transcripts'],1)
        self.assertAlmostEqual(s['wer_percent'],100/6)

if __name__=='__main__': unittest.main()
