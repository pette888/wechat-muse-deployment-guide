"""Exercise the real verified-only projection using synthetic messages and an offline model."""
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from alpha_client import AlphaError
from test_release6 import Memory
from test_v13 import ROOM, event
import test_v14_pipeline as lab
from v13_review import TTL
from v13_scheduled import ScheduledDigest


class AlertPages(unittest.TestCase):
    def setUp(self):
        self.f = f = lab.TestPrivacyWorker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.a,self.b,self.c = (f.queue(i,room=room) for i,room in enumerate((ROOM,"second","third"),1))
        for _ in range(3):
            self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()),",".join((self.a,self.b,self.c)))
        self.day = datetime.fromtimestamp(f.now).date()

    def page(self,after=0,limit=20):
        return self.f.tray.query("alerts",dict(after=after,limit=limit))

    def ids(self,page):
        self.assertEqual(len(page["items"]),page["count"])
        return [i["rawid"] for i in page["items"]]

    def recheck(self,room="second"):
        self.f.queue(4,room=room)

    def resolve(self,chosen):
        f = self.f
        self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()),chosen)

    def restart(self):
        f = self.f
        f.tray = ScheduledDigest(f.path,None,f.client,lambda:True,f.view,f.ledger,
                                 lambda:f.now)

    def test_off_page_recheck_keeps_unread_alert_without_holding_another_room(self):
        first = self.page(limit=1)
        self.assertEqual(self.ids(first),[self.a])
        self.assertTrue(first["hasMore"])
        self.assertEqual(len(self.f.ledger.load()["issued"]),1)
        self.recheck()
        self.restart()
        second = self.page(first["nextAfter"])
        self.assertEqual(self.ids(second),[self.c])
        self.resolve(self.b)
        third = self.page(second["nextAfter"])
        self.assertEqual(self.ids(third),[self.b])
        self.assertFalse(self.ids(self.page(third["nextAfter"])))
        self.assertEqual(self.ids(self.page()),[self.a,self.c,self.b])

    def test_lost_reply_cannot_skip_prior_cursor_while_rechecking(self):
        initial = self.page()
        self.recheck()
        self.restart()
        partial = self.page()
        self.assertEqual(self.ids(partial),[self.a])
        self.assertTrue(partial["incomplete"])
        self.assertFalse(partial["hasMore"])
        parked = self.page(partial["nextAfter"])
        self.assertEqual(self.ids(parked),[])
        self.assertEqual(parked["nextAfter"],partial["nextAfter"])
        self.assertTrue(parked["incomplete"])
        self.resolve(self.b)
        rest = self.page(parked["nextAfter"])
        self.assertEqual(rest["items"],initial["items"][1:])
        self.assertFalse(rest["incomplete"])

    def test_confirmed_cursor_never_blocks_or_repeats(self):
        first = self.page(limit=1)
        self.recheck(ROOM)
        tail = self.page(first["nextAfter"])
        self.assertEqual(self.ids(tail),[self.b,self.c])
        self.assertFalse(tail["incomplete"])
        self.resolve(self.a)
        self.assertEqual(self.ids(self.page(tail["nextAfter"])),[])

    def test_cancel_releases_later_page_and_never_revives_cancelled_item(self):
        self.page()
        self.recheck()
        before = self.page()
        self.assertTrue(before["incomplete"])
        self.resolve("none")
        after = self.page(before["nextAfter"])
        self.assertEqual(self.ids(after),[self.c])
        self.assertFalse(after["incomplete"])
        self.assertEqual(self.ids(self.page()),[self.a,self.c])

    def test_unconsumed_legacy_cursor_survives_magpie_migration(self):
        f = self.f
        initial = self.page()
        f.d.state["rows"][self.b].pop("excerpt_via",None)
        f.d.save()
        self.restart()
        head = self.page()
        self.assertEqual(self.ids(head),[self.a])
        self.assertTrue(head["incomplete"])
        self.assertEqual(self.page(head["nextAfter"])["nextAfter"],head["nextAfter"])
        self.assertEqual(self.ids(self.page(initial["items"][1]["id"])),[self.c])
        self.assertTrue(f.p.step())
        self.assertEqual(self.page(head["nextAfter"])["items"],initial["items"][1:])

    def test_early_tray_revoke_releases_unread_migration_cursor(self):
        f = self.f
        self.page()
        f.d.state["rows"][self.b].pop("excerpt_via")
        f.d.save()
        self.assertFalse(self.ids(self.page(1)))
        f.tray.ingest(event(2,sessionId="second",event="message.revoke"))
        page = self.page(1)
        self.assertEqual(self.ids(page),[self.c])
        self.assertTrue(page["incomplete"])
        self.assertFalse(f.p.step())
        f.d.ingest(event(2,sessionId="second",event="message.revoke"))
        confirmed = self.page(1)
        self.assertEqual(self.ids(confirmed),[self.c])
        self.assertFalse(confirmed["incomplete"])

    def test_reserved_legacy_projection_is_not_missing_from_alerts(self):
        f = self.f
        self.page()
        row = f.d.state["rows"][self.b]
        row.pop("excerpt_via")
        for kind in ("unknown","muse_ack","accepted","claimed"):
            with self.subTest(kind=kind):
                row["notice"] = dict(state=kind,time=f.now)
                f.d.save()
                page = self.page(1)
                self.assertEqual(self.ids(page),[self.c])
                self.assertFalse(page["incomplete"])
                self.assertTrue(f.tray.query("daily",dict(date=self.day.isoformat()))["incomplete"])

    def test_missing_verified_projection_preserves_cursor_and_only_marks_its_day(self):
        f = self.f
        initial = self.page()
        with f.tray._db() as db:
            db.execute("DELETE FROM notes WHERE id=?",(f.d.state["rows"][self.b]["excerpt_id"],))
        page = self.page(1)
        self.assertEqual((self.ids(page),page["nextAfter"],page["incomplete"]),([],1,True))
        self.assertTrue(f.tray.query("daily",dict(date=self.day.isoformat()))["incomplete"])
        other = (self.day-timedelta(days=1)).isoformat()
        self.assertFalse(f.tray.query("daily",dict(date=other))["incomplete"])
        self.assertTrue(f.p.step())
        self.assertEqual(self.page(1)["items"],initial["items"][1:])

    def test_legacy_base_does_not_replay_expired_alerts(self):
        self.f.ledger = Memory()
        self.restart()
        self.assertEqual(self.f.ledger.load()["base"],3)
        self.f.now += 86401
        self.assertFalse(self.ids(self.page()))
        daily = self.f.tray.query("daily",dict(date=self.day.isoformat()))
        self.assertEqual((daily["total"],daily["important"]),(3,3))

    def test_reopened_unsealed_legacy_anchor_keeps_its_id_until_finish(self):
        f = self.f
        f.ledger = Memory()
        self.restart()
        row = f.d.state["rows"][self.b]
        f.p.discard(self.b)
        for field in ("excerpt","excerpt_id","excerpt_source","excerpt_via"):
            row.pop(field)
        with f.tray._db() as db:
            db.execute("UPDATE notes SET rawid='2',talker='second',name='second' WHERE id=2")
        f.d.save()
        self.assertFalse(self.ids(self.page(1)))
        self.recheck()
        self.assertFalse(self.ids(self.page(1)))
        for _ in range(2):
            self.assertTrue(f.p.step())
        review = f.ask(f.wake())
        self.assertTrue(next(n for n in f.notes() if n["id"]==2)["rawid"].startswith("~"))
        self.assertEqual(self.page(1)["nextAfter"],1)
        f.finish(review,self.b)
        self.assertEqual(self.ids(self.page(1)),[self.b,self.c])

    def test_existing_excerpts_keep_original_ids_across_retry(self):
        self.f.ledger = Memory()
        self.restart()
        self.assertEqual(self.f.ledger.load()["base"],3)
        first = self.page(limit=1)
        self.assertEqual(self.ids(first),[self.a])
        self.recheck()
        wait = self.page(first["nextAfter"])
        self.assertFalse(self.ids(wait))
        self.assertTrue(wait["incomplete"])
        self.assertEqual(wait["nextAfter"],1)
        self.resolve(self.b)
        resumed = self.page(wait["nextAfter"])
        self.assertEqual(self.ids(resumed),[self.b,self.c])
        self.assertEqual([r["id"] for r in resumed["items"]],[2,3])

    def test_ambiguous_or_exhausted_review_does_not_hold_unrelated_alerts(self):
        self.page()
        self.recheck()
        f = self.f
        row = f.d.state["rows"][self.b]
        for attrs in (dict(delivery="unknown"),dict(unresolved=True),
                      dict(delivery="ack",attempts=2,attempted=f.now-TTL)):
            with self.subTest(attrs=attrs),patch.dict(row,attrs):
                f.d.save()
                page = self.page(1)
                self.assertEqual(self.ids(page),[self.c])
                self.assertEqual(page["nextAfter"],3)
                self.assertTrue(page["incomplete"])
        row.update(delivery="ack",attempts=2,attempted=f.now-TTL+1)
        f.d.save()
        self.assertFalse(self.ids(self.page(1)))

    def test_initial_ack_can_still_recover_after_lease(self):
        self.page()
        self.recheck()
        f = self.f
        f.d.state["rows"][self.b].update(delivery="ack",attempts=1,attempted=f.now-TTL)
        f.d.save()
        self.assertFalse(self.ids(self.page(1)))
        self.assertTrue(self.page(1)["incomplete"])

    def test_daily_marks_only_affected_day_and_recovers_after_recheck(self):
        self.recheck()
        daily = self.f.tray.query("daily",dict(date=self.day.isoformat(),limit=1))
        self.assertTrue(daily["incomplete"])
        self.assertEqual(daily["important"],2)
        self.assertGreater(daily["pending"],0)
        other = self.f.tray.query("daily",dict(date=(self.day-timedelta(days=1)).isoformat()))
        self.assertFalse(other["incomplete"])
        self.resolve(self.b)
        fresh = self.f.tray.query("daily",dict(date=self.day.isoformat(),limit=1))
        self.assertFalse(fresh["incomplete"])
        self.assertEqual((fresh["important"],fresh["total"]),(3,4))
        self.assertFalse(self.f.ledger.load()["issued"])

    def test_empty_probe_does_not_reserve_any_ids(self):
        self.assertEqual(self.ids(self.page(2**60)),[])
        self.assertEqual(self.f.ledger.load()["high"],0)
        self.assertFalse(self.f.ledger.load()["issued"])
        self.recheck(ROOM)
        self.assertEqual(self.ids(self.page()),[self.b,self.c])
        self.resolve(self.a)
        self.assertEqual(self.ids(self.page(2)),[self.a])

    def test_failed_validation_then_recheck_does_not_lose_item(self):
        with patch.object(self.f.tray,"_confirm_page",side_effect=AlphaError("REVIEW_UNAVAILABLE")):
            with self.assertRaises(AlphaError):
                self.page()
        self.recheck(ROOM)
        self.restart()
        resumed = self.page()
        self.assertNotIn(self.a,self.ids(resumed))
        self.resolve(self.a)
        collected = self.ids(resumed)+self.ids(self.page(resumed["nextAfter"]))
        self.assertCountEqual(collected,[self.a,self.b,self.c])

    def test_concurrent_ledger_change_never_overwritten(self):
        changed = dict(self.f.ledger.load(),high=81)
        self.f.ledger.save(changed)
        with self.assertRaises(AlphaError):
            self.page(limit=1)
        self.assertEqual(self.f.ledger.load(),changed)
        self.restart()
        self.assertEqual(self.page(limit=1)["nextAfter"],82)

    def test_committed_muse_ack_and_unknown_stay_out_of_retry_page(self):
        first = self.page(limit=1)
        for ref,kind in ((self.b,"muse_ack"),(self.c,"unknown")):
            self.f.d.state["rows"][ref]["notice"] = dict(state=kind,time=self.f.now)
        self.f.d.save()
        self.assertFalse(self.ids(self.page(first["nextAfter"])))
        self.assertEqual(len(self.f.ledger.load()["issued"]),1)
        self.assertEqual(self.f.tray.query("daily",dict(date=self.day.isoformat()))["important"],3)
