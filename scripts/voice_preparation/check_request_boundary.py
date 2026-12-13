"""Run explicitly with the real Jarvis checkout's src on PYTHONPATH."""
import unittest
from copy import copy, deepcopy
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, timezone
from uuid import uuid4
from jarvis.request import Request, RequestOrigin, RequestSource
from voice_contract_candidate import CaptureGate, FinalSpeech, request_from_final


class RequestBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.session = uuid4().hex
        self.origin = RequestOrigin(self.session, 'local', 'profile', RequestSource.VOICE)

    def test_actual_common_request_and_unmodified_meaning(self):
        gate = CaptureGate()
        capture = gate.begin('profile', self.session)
        self.assertIsNone(gate.final(capture, 'Sesi 45 yap ama parlaklığı değiştirme'))
        gate.release(capture)
        final = gate.final(capture, 'Sesi 45 yap ama parlaklığı değiştirme')
        voice = request_from_final(final, self.origin)
        text = RequestOrigin(self.session,'local','profile',RequestSource.TEXT).create(
            uuid4().hex, datetime.now(timezone.utc), text=final.text)
        self.assertIs(type(voice), Request)
        self.assertIs(type(text), Request)
        self.assertIs(voice.source, RequestSource.VOICE)
        self.assertEqual((voice.text, voice.owner_id, voice.profile_id, voice.session_id, voice.context),
                         (text.text, text.owner_id, text.profile_id, text.session_id, text.context))
        self.assertNotEqual(voice.request_id, text.request_id)
        self.assertIsNone(gate.final(capture, final.text))

    def test_origin_mismatch_and_non_final_fail_closed(self):
        def issued(profile, session):
            gate = CaptureGate()
            token = gate.begin(profile, session)
            gate.release(token)
            return gate.final(token, 'Sesi aç')
        for final in (None, 'Sesi aç', issued('other', self.session),
                      issued('profile', uuid4().hex)):
            with self.assertRaises(ValueError): request_from_final(final, self.origin)
        text_origin = RequestOrigin(self.session,'local','profile',RequestSource.TEXT)
        with self.assertRaises(ValueError):
            request_from_final(issued('profile', self.session), text_origin)

    def test_empty_final_rejected_by_common_contract(self):
        gate = CaptureGate()
        token = gate.begin('profile', self.session)
        gate.release(token)
        final = gate.final(token, '  ')
        self.assertIsNone(final)
        with self.assertRaises(ValueError):
            request_from_final(final, self.origin)

    def test_final_is_claimed_only_once(self):
        gate = CaptureGate()
        token = gate.begin('profile', self.session)
        gate.release(token)
        final = gate.final(token, 'Sesi 30 yap')
        wrong = RequestOrigin(self.session, 'local', 'other', RequestSource.VOICE)
        with self.assertRaises(ValueError):
            request_from_final(final, wrong)
        request_from_final(final, self.origin)
        with self.assertRaises(ValueError):
            request_from_final(final, self.origin)

    def test_concurrent_final_claim_has_one_winner(self):
        gate = CaptureGate()
        token = gate.begin('profile', self.session)
        gate.release(token)
        final = gate.final(token, 'Sesi 30 yap')
        barrier = Barrier(2)
        def submit():
            barrier.wait(timeout=5)
            try:
                return request_from_final(final, self.origin)
            except ValueError:
                return None
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(submit) for _ in range(2)]
            values = [f.result(timeout=5) for f in results]
        self.assertEqual(sum(isinstance(v, Request) for v in values), 1)

    def test_copy_and_deepcopy_cannot_create_second_request(self):
        gate = CaptureGate()
        token = gate.begin('profile', self.session)
        gate.release(token)
        final = gate.final(token, 'Sesi 30 yap')
        aliases = (copy(final), deepcopy(final))
        request_from_final(final, self.origin)
        for alias in aliases:
            with self.assertRaises(ValueError):
                request_from_final(alias, self.origin)

    def test_replace_and_direct_construction_cannot_mint_final(self):
        gate = CaptureGate()
        token = gate.begin('profile', self.session)
        gate.release(token)
        final = gate.final(token, 'Sesi 30 yap')
        with self.assertRaises((TypeError, ValueError)):
            replace(final, text='Sesi 90 yap')
        with self.assertRaises((TypeError, ValueError)):
            FinalSpeech('profile', self.session, 'Sesi 90 yap')
        self.assertEqual(request_from_final(final, self.origin).text, 'Sesi 30 yap')


if __name__ == '__main__': unittest.main(verbosity=2)
