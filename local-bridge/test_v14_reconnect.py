"""Replay identical synthetic outages against default and opt-in limits."""
from pathlib import Path
import sys
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
import unittest
from unittest.mock import patch
import test_v13_scheduled as tests
from test_v13 import Memory,NOW
from release_policy import key
from alpha_client import AlphaError
from digest import Digest
import v14_reconnect as timing


class Reconnect(unittest.TestCase):
    def setUp(self):
        self.f=f=tests.Scheduled()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.svc=f.reconnect_reader()
        self.tick=0
        self.evidence=timing.Evidence(f.root,lambda:NOW+self.tick)
        f.digest.view.timing=self.evidence
        f.digest.view.now=lambda:NOW+self.tick
        self.evidence.profile=f.root/timing.PROFILE
        self.consent=Memory(dict(grant=key(f.config),binding=f.d.binding))
        self.events=Memory()
        stores={'reconnect-observed.dpapi':self.events,'reconnect-consent.dpapi':self.consent}
        mock=patch('v14_reconnect.Sealed',side_effect=lambda p:stores[p.name]);mock.start()
        self.addCleanup(mock.stop)

    def run_timeline(self,seconds,online=32,op='alerts'):
        self.tick=0
        f=self.f
        initial=f.cursors.load()
        self.evidence.profile.write_bytes(timing.encoded(seconds))
        f.pulse.save(f.offline)
        def wait(delay):
            self.tick+=delay
            f.pulse.save(dict(f.good if self.tick>=online else f.offline,time=NOW+int(self.tick)))
            return False
        with patch('v13_scheduled.time.monotonic',side_effect=lambda:self.tick), \
                patch.object(self.svc.stop,'wait',side_effect=wait), \
                patch.object(Digest,'query',autospec=True,side_effect=Digest.query) as query:
            try:
                result=self.svc.answer('t',dict(id='t',type=op))
            except AlphaError as exc:
                self.assertEqual(str(exc),'REVIEW_UNAVAILABLE')
                query.assert_not_called()
                self.assertEqual(f.cursors.load(),initial)
                return False
            self.assertEqual(query.call_count,1)
            self.assertFalse(result['pending'])
            return True

    def test_candidates(self):
        self.assertFalse(self.run_timeline(25))
        self.assertEqual(self.tick,25)
        self.assertIsNone(self.events.value)
        self.tick=32
        self.f.pulse.save(dict(self.f.good,time=NOW+32))
        self.f.digest.view.read()
        self.assertEqual(len(self.events.value['events']),1)
        self.assertTrue(self.run_timeline(40))
        self.assertEqual(self.tick,32)
        self.assertTrue(self.run_timeline(40,op='daily'))
        self.assertFalse(self.run_timeline(40,42))
        self.assertEqual(self.tick,40)

    def test_bad_consent(self):
        self.consent.value['binding']='something else'
        self.assertFalse(self.run_timeline(40))
        self.assertEqual(self.tick,25)

    def test_wrong_binding_or_sleep(self):
        for wrong,delay in [(True,32),(False,90)]:
            self.assertFalse(self.run_timeline(25))
            self.tick=delay
            if wrong:self.consent.value['binding']='changed'
            self.f.pulse.save(dict(self.f.good,time=NOW+delay))
            self.f.digest.view.read()
            self.assertIsNone(self.events.value)
            self.consent.value['binding']=self.f.d.binding

    def test_arbitrary_values_do_nothing(self):
        for raw in (b'',b'40',b'{"muse_reconnect_seconds":410}',b'{"muse_reconnect_seconds":40,"extra":0}'):
            self.evidence.profile.write_bytes(raw)
            self.assertEqual(timing.seconds(self.evidence.profile),25)
        with self.assertRaises(ValueError):timing.encoded(True)
        with self.assertRaises(ValueError):timing.encoded(10000)

    def test_disabled(self):
        (self.f.root/'maintenance.off').touch()
        self.assertFalse(self.run_timeline(40))
        self.assertEqual(self.tick,25)


if __name__=='__main__':
    if sys.argv[1:]==['--candidate']:
        if timing.seconds(Path(__file__).resolve().parent/'maintenance'/timing.PROFILE)!=40:
            sys.exit(2)
        sys.argv.pop()
    unittest.main()
