"""Sleep, reconnect and interrupted repair with synthetic Alpha and an in-memory journal."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from release_policy import key
from test_release6 import Memory, profile
from test_v13 import Fake, ROOM, NOW, event, message
import v13_local as local
import v13_resident as resident
from v13_scheduled import ScheduledDigest


class Resume(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.db = Memory()
        self.client = Fake()
        self.client.rows = []
        self.bot = local.fingerprint("return")
        self.device = profile()
        self.policy = local.policy(self.device,self.client,self.bot,[ROOM],True,NOW)

    def open(self):
        c = resident.make(self.client,self.bot,self.policy,self.device,self.db,
                          lambda:True,lambda:self.now)
        self.addCleanup(c.close)
        self.d,self.f = c.desk,c.feed
        self.d.scheduled = True
        self.f.reconnect()
        return c

    def repair(self):
        with patch.object(self.f.stop,"wait",return_value=False):
            self.f.repair()

    def test_live_socket_and_checkpoint_before_reconnect(self):
        self.open()
        self.repair()
        self.now += 20
        self.f.checkpoint(self.now)
        self.assertFalse(self.d.state["gaps"])
        self.client.rows = [message(1,sent_at_unix_ms=(NOW+100)*1000)]
        self.now += 2*3600
        self.f.checkpoint(self.now)
        self.now += 2
        self.f.reconnect()
        self.repair()
        self.assertEqual(self.client.calls[-1][1]["start"],(NOW+15)*1000)
        self.assertEqual(self.d.state["seq"],1)
        self.assertFalse(self.d.state["gaps"])

    def test_resume_without_disconnect_and_subsequent_restart(self):
        c = self.open()
        self.repair()
        self.now += 900
        self.client.rows = [message(1,sent_at_unix_ms=(NOW+200)*1000)]
        self.f.checkpoint(self.now)
        self.assertIn(key(ROOM),self.db.load()["gaps"])
        self.repair()
        self.assertEqual(self.d.state["seq"],1)
        self.assertFalse(self.d.state["gaps"])
        c.close()
        self.open()
        self.repair()
        self.assertEqual(self.d.state["seq"],1)

    def test_resume_discovers_new_room_and_keeps_grant_on_failure(self):
        self.policy.update(future=True,excluded=[local.fingerprint("skip")])
        with patch.object(resident,"room_list",return_value=[ROOM]):
            self.open()
        self.repair()
        self.now += 180
        with patch.object(resident,"room_list",side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                self.f.checkpoint(self.now)
        self.assertEqual(self.db.load()["cursor"],NOW)
        self.assertIn(key(ROOM),self.db.load()["gaps"])
        with patch.object(resident,"room_list",return_value=[ROOM,"new","skip","return","alice"]):
            self.f.checkpoint(self.now)
        self.assertEqual(set(self.d.state["gaps"]),{key(ROOM),key("new")})
        self.repair()
        self.assertEqual({p["talker"] for _,p in self.client.calls},{ROOM,"new"})
        self.assertTrue(all(p["start"]>=NOW*1000 for _,p in self.client.calls))

    def test_resume_preserves_page_and_follows_up(self):
        self.client.rows = [message(i) for i in range(501)]
        self.open()
        self.repair()
        self.assertEqual(self.d.state["pages"][key(ROOM)],[NOW,500])
        self.now += 90
        self.client.rows.append(message(502,sent_at_unix_ms=(NOW+65)*1000))
        self.f.checkpoint(self.now)
        self.repair()
        self.assertEqual(self.client.calls[-1][1]["offset"],500)
        self.assertIn(key(ROOM),self.d.state["gaps"])
        self.repair()
        # Inclusive overlap at the previous boundary re-reads the same second.
        # Ten pages must not silently drop the 501st row or count it twice.
        self.assertEqual(self.d.state["seq"],501)
        self.assertEqual(self.d.state["pages"][key(ROOM)],[self.now,500])
        self.repair()
        self.assertEqual(self.d.state["seq"],502)
        self.assertFalse(self.d.state["gaps"] or self.d.state["pages"])

    def test_never_resurrect_disconnected_stream_during_discovery(self):
        self.open()
        self.repair()
        self.now += 120
        def disconnected():
            self.f.live = False
        self.f.discover_future = disconnected
        self.f.checkpoint(self.now)
        self.assertFalse(self.f.live)
        self.assertEqual(self.db.load()["cursor"],NOW)
        self.assertIn(key(ROOM),self.db.load()["gaps"])

    def test_resume_in_middle_of_repair_does_not_query_old_page(self):
        self.open()
        def wake(delay):
            self.now += 8*3600
            return False
        with patch.object(self.f.stop,"wait",side_effect=wake):
            self.f.repair()
        self.assertFalse(self.client.calls)
        self.assertIn(key(ROOM),self.db.load()["gaps"])
        self.repair()
        self.assertEqual(self.client.calls[-1][1]["start"],(self.now-6*3600)*1000)
        self.assertFalse(self.d.state["gaps"])

    def test_discovery_failure_during_repair_waits_for_next_cycle(self):
        self.policy["rooms"].extend(["second","third"])
        self.open()
        def wake(delay):
            self.now += 160
            return False
        with patch.object(self.f.stop,"wait",side_effect=wake), \
                patch.object(self.f,"discover_future",create=True,side_effect=OSError()) as scan:
            with self.assertRaises(OSError):
                self.f.repair()
            scan.assert_called_once()
        self.assertEqual(self.db.load()["cursor"],NOW)
        self.assertEqual(len(self.d.state["gaps"]),3)

    def test_overlap_before_grant_is_not_lost_coverage(self):
        self.now += 6*3600-1
        self.open()
        self.now += 1
        self.f.reconnect()
        self.repair()
        self.assertFalse(self.d.state["trimmed"])
        self.assertEqual(self.client.calls[-1][1]["start"],NOW*1000)

    def test_normal_busy_maintenance_does_not_force_extra_scans(self):
        self.open()
        self.repair()
        self.now += 19
        self.f.checkpoint(self.now)
        self.now += 28
        self.f.checkpoint(self.now)
        self.assertFalse(self.d.state["gaps"])
        self.assertEqual(self.d.state["cursor"],self.now)

    def test_later_cancellation_reopens_old_decision_after_resume(self):
        self.open()
        self.repair()
        self.d.ingest(event())
        saved = next(iter(self.d.state["rows"].values()))
        saved.update(reviewed=True,candidate=True,through=1,delivery="ack")
        self.now += 900
        self.f.checkpoint(self.now)
        self.client.rows = [message(2,sent_at_unix_ms=(NOW+500)*1000,text="已取消")]
        self.repair()
        self.assertFalse(saved["reviewed"] or saved["candidate"])
        self.assertEqual(saved["delivery"],"waiting")
        self.assertEqual(len(self.d.select(False,self.now)[0]),2)

    def test_long_pause_discards_expired_page_before_new_results(self):
        self.open()
        self.d.state["pages"][key(ROOM)] = [NOW,500]
        self.now += 8*3600
        resumed = self.now
        self.f.reconnect()
        self.now += 37
        self.client.rows = [message(i,sent_at_unix_ms=t*1000)
                            for i,t in enumerate([NOW+20,resumed-120,resumed+10],1)]
        self.repair()
        _,p = self.client.calls[-1]
        self.assertEqual((p["start"],p["offset"]),((resumed-6*3600)*1000,0))
        self.assertEqual([x["raw"] for x in self.d.state["rows"].values()],["2"])
        self.assertFalse(self.d.state["gaps"])
        self.assertTrue(self.d.state["trimmed"])
        self.assertEqual(max(v[1] for v in self.d.state["coverage"].values()),resumed)
        self.d.ingest(event(3,timestamp=resumed+10))
        for row in self.d.state["rows"].values():
            row.update(reviewed=True,candidate=True,delivery="ack")
        self.d.save()
        view = SimpleNamespace(read=lambda:(self.policy,self.db.load()),bot=self.bot)
        digest = SimpleNamespace(view=view,now=lambda:self.now,client=self.client)
        _,_,decisions = ScheduledDigest._snapshot(digest)
        self.assertFalse(decisions[(ROOM,"2",resumed-120)][0])
        self.assertTrue(decisions[(ROOM,"3",resumed+10)][0])

    def test_no_grant_no_discovery_or_query(self):
        self.policy.update(recover=False,future=True,excluded=[])
        with patch.object(resident,"room_list") as discover:
            self.open()
            self.now += 2*3600
            self.f.checkpoint(self.now)
            self.repair()
            discover.assert_not_called()
        self.assertFalse(self.client.calls or self.d.state["water"])
