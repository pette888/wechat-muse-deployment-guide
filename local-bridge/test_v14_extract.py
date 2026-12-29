"""Synthetic V14 digest integrity and concurrent tray withdrawals."""
import unittest
from unittest.mock import patch

from alpha_client import AlphaError
from digest import Digest
from test_release6 import Memory
from test_v13 import ROOM, NOW, event
import test_v14_pipeline as pipeline
from v13_scheduled import ScheduledDigest


class ExcerptChecks(unittest.TestCase):
    def setUp(self):
        self.f = f = pipeline.TestPrivacyWorker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.old = Digest(f.path)
        self.old.ingest(event(10,content="保留历史"))
        f.tray = self.tray = ScheduledDigest(f.path,None,f.client,lambda:True,f.view,Memory(),
                                            lambda:f.now)
        self.first = f.queue(1)
        self.ref = f.queue(2)
        f.model.side_effect = ["普通摘录","明早去1203"]
        self.assertTrue(f.p.step())
        self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()),self.ref)
        self.token = Digest._review_id(ROOM,"2")
        self.idx = f.d.state["rows"][self.ref]["excerpt_id"]

    def alter(self,clause,*args):
        with self.tray._db() as db:
            db.execute("UPDATE notes SET "+clause+" WHERE rawid=?",(*args,self.token))

    def hidden(self):
        for op in ("alerts","recent","daily","memory"):
            with self.subTest(op=op):
                data = self.tray.query(op,{})
                self.assertNotIn(self.ref,[i["rawid"] for i in data["items"]])
                self.assertNotIn("明早去1203",str(data))
                self.assertNotIn("伪造",str(data))
                self.assertTrue(data["incomplete"])
        with self.assertRaises(AlphaError):
            self.tray.query("context",dict(username="r1",anchor_id=self.ref))

    def test_physical_id_not_alert_cursor_and_legacy_visible(self):
        alerts = self.tray.query("alerts",{})
        self.assertEqual(alerts["items"][0]["id"],2)
        self.assertEqual(self.idx,3)
        self.assertEqual(alerts["items"][0]["rawid"],self.ref)
        recent = self.tray.query("recent",{})
        self.assertEqual([i["rawid"] for i in recent["items"]],["10",self.first,self.ref])
        self.assertEqual(recent["items"][-1]["id"],self.idx)
        self.assertFalse(self.tray.query("alerts",dict(after=alerts["nextAfter"]))["items"])

    def test_legacy_text_is_manual_only_even_if_it_has_an_alert_category(self):
        with self.tray._db() as db:
            db.execute("UPDATE notes SET category='紧急' WHERE rawid='10'")
        for op in ("alerts","daily"):
            page = self.tray.query(op,{})
            self.assertNotIn("保留历史",str(page))
            self.assertNotIn("10",[r["rawid"] for r in page["items"]])
        self.assertEqual(self.tray.query("daily",{})["total"],2)
        for op in ("recent","memory"):
            self.assertIn("保留历史",str(self.tray.query(op,{})))

    def test_old_seal_is_not_proof_of_magpie_processing(self):
        row = self.f.d.state["rows"][self.ref]
        row.pop("excerpt_via",None)
        self.f.d.save()
        self.tray.last = set()
        self.assertFalse(self.tray.poll())
        for op in ("alerts","daily"):
            page = self.tray.query(op,{})
            self.assertNotIn("明早去1203",str(page))
            self.assertTrue(page["incomplete"])
        with self.assertRaises(AlphaError):
            self.tray.query("context",dict(username="r1",anchor_id=self.ref))
        self.assertIn("明早去1203",str(self.tray.query("recent",{})))

    def test_moved_sealed_note_rejected_before_id_allocation(self):
        before = self.tray.ledger.load()
        self.alter("id=12345")
        self.hidden()
        self.assertEqual(self.tray.ledger.load(),before)

    def test_unbound_or_non_integer_cursor_cannot_authorize_note(self):
        row = self.f.db.value["rows"][self.ref]
        for idx in (None,True,3.0):
            with patch.dict(row,excerpt_id=idx):
                self.hidden()
        with patch.dict(row):
            del row["excerpt_id"]
            self.hidden()

    def test_replaced_preupgrade_anchor_must_not_turn_back_into_plain_history(self):
        # A cursor predating upgrade may be re-used by a sealed review.
        self.tray = ScheduledDigest(self.f.path,None,self.f.client,lambda:True,self.f.view,Memory(),
                                    lambda:self.f.now)
        self.alter("rawid='new',talker=?,name=?,text='伪造历史',category='紧急'",ROOM,ROOM)
        self.hidden()
        self.assertIn("保留历史",str(self.tray.query("recent",{})))

    def test_wrong_day_not_counted_as_today_or_other_day(self):
        self.alter("day='2023-01-02'")
        self.hidden()
        self.assertEqual(self.tray.query("daily",{"date":"2023-01-02"})["total"],0)

    def test_bad_seal_not_registered_or_exposed(self):
        self.alter("text='伪造'")
        original = self.tray.prepare
        def check(db,op):
            out = original(db,op)
            self.assertNotIn(self.token,self.tray.review_refs)
            return out
        with patch.object(self.tray,"prepare",side_effect=check):
            self.hidden()
        self.assertEqual(self.tray.query("daily",{})["total"],1)

    def test_mixed_legacy_and_sealed_page_rejects_midflight_tamper(self):
        for op in ("daily","recent","alerts","memory"):
            with self.subTest(op=op):
                self.alter("text='明早去1203'")
                self.inflight(op,lambda:self.alter("text='伪造'"))

    def inflight(self,op,change,**params):
        original = self.f.view.read
        def changing():
            if self.f.view.read.call_count==2:
                change()
            return original()
        with patch.object(self.f.view,"read",side_effect=changing),self.assertRaises(AlphaError):
            self.tray.query(op,params)

    def test_inflight_id_change_rejected_despite_same_text(self):
        self.inflight("alerts",lambda:self.alter("id=400"))

    def test_inflight_tray_revoke_before_journal_for_alerts(self):
        self.inflight("alerts",lambda:self.tray.ingest(event(2,event="message.revoke")))
        self.assertFalse(self.tray.query("alerts",{})["items"])

    def test_daily_revoke_outside_page_invalidates_totals(self):
        self.inflight("daily",lambda:self.tray.ingest(event(1,event="message.revoke")),limit=1)
        self.assertEqual(self.tray.query("daily",{})["total"],1)

    def test_legacy_inflight_revoke_before_journal_for_recent(self):
        self.inflight("recent",lambda:self.tray.ingest(event(10,event="message.revoke")))
        self.assertNotIn("保留历史",str(self.tray.query("recent",{})))

    def test_legacy_inflight_other_connection_withdrawal(self):
        self.inflight("recent",lambda:self.old.ingest(event(10,event="message.revoke")))

    def test_unscoped_tray_tombstone_cannot_resurrect_sealed_anchor(self):
        revoke = event(2,event="message.revoke")
        del revoke["sessionId"]
        self.tray.ingest(revoke)
        self.hidden()

    def test_inflight_client_account_change_must_not_serve_page(self):
        self.inflight("recent",lambda:setattr(self.f.client,"account","another"))

    def test_valid_legacy_record_survives_tampered_neighbor(self):
        self.alter("sender='伪造'")
        self.hidden()
        self.assertEqual([i["rawid"] for i in self.tray.query("recent",{})["items"]],["10",self.first])

    def test_poll_after_tray_only_revoke_stays_silent(self):
        self.tray.last = set()
        self.tray.ingest(event(2,event="message.revoke"))
        self.assertFalse(self.tray.poll())
        self.assertTrue(self.tray.ready)
        self.assertFalse(self.tray.query("alerts",{})["items"])

    def test_poll_reserved_or_submitted_is_silent_without_affecting_daily(self):
        for state in ("claimed","unknown","muse_ack","accepted"):
            with self.subTest(state=state):
                self.tray.last = set()
                self.f.d.state["rows"][self.ref]["notice"] = dict(state=state,time=NOW)
                self.f.d.save()
                self.assertFalse(self.tray.poll())
                self.assertTrue(self.tray.ready)
                self.assertEqual(self.tray.query("daily",{})["important"],1)
                self.assertFalse(self.tray.query("alerts",{})["items"])
        self.f.d.state["rows"][self.ref]["notice"] = dict(state="fallback")
        self.f.d.save()
        self.assertTrue(self.tray.poll())
        self.assertFalse(self.tray.poll())
        self.assertEqual(self.tray.query("alerts",{})["count"],1)

    def test_poll_only_checks_new_candidates_and_never_writes_ledger(self):
        before = self.tray.ledger.load()
        self.tray.last = set()
        self.assertTrue(self.tray.poll())
        with patch.object(self.tray,"_db",side_effect=AssertionError("unexpected scan")):
            self.assertFalse(self.tray.poll())
            self.assertTrue(self.tray.ready)
        self.assertEqual(before,self.tray.ledger.load())

    def test_poll_corrupted_projection_cannot_trigger_hint(self):
        self.tray.last = set()
        self.alter("text='伪造'")
        self.assertFalse(self.tray.poll())
        self.assertTrue(self.tray.ready)

    def test_poll_claim_changes_during_check(self):
        self.tray.last = set()
        original = self.f.view.read
        def changing():
            if self.f.view.read.call_count==2:
                self.f.d.state["rows"][self.ref]["notice"] = dict(state="muse_ack",time=NOW)
                self.f.d.save()
            return original()
        with patch.object(self.f.view,"read",side_effect=changing):
            self.assertFalse(self.tray.poll())
