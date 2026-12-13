import unittest
import sys
from types import SimpleNamespace
from unittest.mock import patch
from voice_probe import words, edits, percentile, summarize, kulak_padding, measure_seda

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

    def _replay(self, endpoints, *, speech_end=.2, processing=.0, tail=''):
        class Clock:
            now = 0.0
            def sleep(self, seconds): self.now += seconds
            def read(self): return self.now
        clock = Clock()
        class Stream:
            blocks = 0
            def accept(self, samples, sample_rate):
                self.blocks += 1
                clock.now += processing
            @property
            def is_endpoint(self): return self.blocks in endpoints
            def end_utterance(self): return endpoints[self.blocks]
            def finish(self): return tail
        module = SimpleNamespace(read_wav=lambda path: ([0]*8000,16000))
        with patch.dict(sys.modules, {'sedalib':module}), patch('voice_probe.time.perf_counter', clock.read), patch('voice_probe.time.sleep', clock.sleep):
            return measure_seda(SimpleNamespace(stream=Stream),'test.wav',speech_end)

    def test_early_endpoint_with_slow_processing_not_latency_success(self):
        text, latency, count, forced = self._replay({1:'sesi aç'}, processing=.3)
        self.assertEqual(text,'sesi aç')
        self.assertIsNone(latency)
        self.assertEqual(count,1)
        self.assertFalse(forced)

    def test_empty_early_endpoint_then_late_final_not_success(self):
        text, latency, count, forced = self._replay({1:'',6:'sesi aç'})
        self.assertEqual(text,'sesi aç')
        self.assertIsNone(latency)
        self.assertEqual(count,2)

    def test_single_valid_endpoint_measures_wall_clock(self):
        text, latency, count, forced = self._replay({6:'sesi aç'})
        self.assertAlmostEqual(latency,100)
        self.assertEqual((text,count,forced),('sesi aç',1,False))
        self.assertIsNone(self._replay({6:'sesi aç'},tail='ek')[1])

if __name__=='__main__': unittest.main()
