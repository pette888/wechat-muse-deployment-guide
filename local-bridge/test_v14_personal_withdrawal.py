"""Synthetic dual-stream ordering tests. No real SDK, credentials or network."""
import asyncio
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_v14_pipeline as pipeline
from test_release6 import Memory
from test_v13 import TARGET, event


class PersonalWithdrawal(unittest.TestCase):
    def setUp(self):
        f = self.f = pipeline.TestPrivacyWorker()
        f.setUp()
        self.addCleanup(f.doCleanups)
        route = Memory(dict(session=TARGET,**{k:f.config[k] for k in ("owner","account","bot")}))
        f.tools.enable_personal(route,f.config)
        self.transport = SimpleNamespace(
            open_side_chat=AsyncMock(return_value=SimpleNamespace(exists=True,session_id=TARGET)),
            post_notice=AsyncMock(return_value="accepted-by-muse"))

    def review(self,mixed=False):
        f = self.f
        self.ref = f.queue()
        briefs = {self.ref:"明天去1203开会"}
        if mixed:
            self.other = f.queue(2,"other",text="下午去南楼领资料")
            briefs[self.other] = "下午去南楼领资料"
            f.model.side_effect = [pipeline.SAFE,briefs[self.other]]
        for _ in briefs:
            self.assertTrue(f.p.step())
        page = f.ask(f.wake())
        result = f.ask(page["ticket"],"finish",notify=",".join(briefs),briefs=json.dumps(briefs))
        self.assertEqual(result["local_candidates"],len(briefs))
        self.assertEqual(f.tray.query("alerts",{})["count"],0)

    def withdraw(self):
        # The tray sees the withdrawal while the resident still sees a candidate.
        self.f.tray.ingest(event(1,event="message.revoke"))
        self.assertTrue(self.f.d.state["rows"][self.ref]["candidate"])

    def send(self):
        asyncio.run(self.f.tools.personal.flush(self.transport,lambda:True))

    def state(self,ref):
        return self.f.db.load()["rows"][ref]["notice"]["state"]

    def check_blocked(self):
        self.transport.post_notice.assert_not_awaited()
        self.assertEqual(self.state(self.ref),"fallback")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],0)
        self.assertEqual(self.f.tray.query("daily",{})["important"],0)

    def test_verified_notice_and_daily(self):
        self.review()
        self.send()
        self.send()
        self.transport.post_notice.assert_awaited_once()
        self.assertEqual(self.state(self.ref),"muse_ack")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],0)
        self.assertEqual(self.f.tray.query("daily",{})["important"],1)

    def test_tray_revoke_before_flush(self):
        self.review()
        self.withdraw()
        self.send()
        self.check_blocked()

    def test_tray_revoke_during_lookup(self):
        self.review()
        async def lookup(sid):
            self.withdraw()
            return SimpleNamespace(exists=True,session_id=sid)
        self.transport.open_side_chat.side_effect = lookup
        self.send()
        self.check_blocked()

    def test_tray_revoke_during_durable_write(self):
        self.review()
        d = self.f.d
        save = d.save
        def delayed():
            save()
            if self.state(self.ref)=="unknown":
                self.withdraw()
        with patch.object(d,"save",side_effect=delayed):
            self.send()
        self.check_blocked()

    def test_one_revoked_other_room_still_submitted(self):
        self.review(mixed=True)
        self.withdraw()
        self.send()
        self.transport.post_notice.assert_awaited_once()
        message = self.transport.post_notice.await_args.args[1]
        self.assertIn("南楼",message)
        self.assertNotIn("1203",message)
        self.assertEqual(self.state(self.ref),"fallback")
        self.assertEqual(self.state(self.other),"muse_ack")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],0)
        self.assertEqual(self.f.tray.query("daily",{})["important"],1)

    def test_projection_unavailable_only_timer_after_recovery(self):
        self.review()
        with patch.object(self.f.p.digest,"_review_page",side_effect=sqlite3.OperationalError("busy")):
            self.send()
        self.send()
        self.transport.post_notice.assert_not_awaited()
        self.assertEqual(self.state(self.ref),"fallback")
        page = self.f.tray.query("alerts",{})
        self.assertEqual([x["rawid"] for x in page["items"]],[self.ref])
        self.assertEqual(self.f.tray.query("alerts",dict(after=page["nextAfter"]))["count"],0)

    def test_changed_excerpt_never_submitted(self):
        self.review()
        with self.f.tray._db() as db:
            db.execute("UPDATE notes SET text='changed'")
        self.send()
        self.check_blocked()

    def test_replaced_excerpt_id_never_submitted(self):
        self.review()
        with self.f.tray._db() as db:
            db.execute("UPDATE notes SET id=id+7")
        self.send()
        self.transport.post_notice.assert_not_awaited()
        self.assertEqual(self.state(self.ref),"fallback")

    def test_cancelled_local_read_releases_to_timer(self):
        self.review()
        with patch.object(self.f.p.digest,"_review_page",side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                self.send()
        self.transport.post_notice.assert_not_awaited()
        self.assertEqual(self.state(self.ref),"fallback")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],1)

    def test_cancelled_after_handoff_stays_unknown(self):
        self.review()
        self.transport.post_notice.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            self.send()
        self.assertEqual(self.state(self.ref),"unknown")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],0)

    def test_resident_corrects_during_projection_read(self):
        self.review()
        f = self.f
        read = f.p.digest._review_page
        def change(*args):
            result = read(*args)
            f.queue(2,text="明天的组会取消")
            return result
        with patch.object(f.p.digest,"_review_page",side_effect=change):
            self.send()
        self.check_blocked()

    def test_ambiguous_send_never_returns_to_timer(self):
        self.review()
        self.transport.post_notice.side_effect = TimeoutError()
        self.send()
        self.f.now += 600
        self.send()
        self.transport.post_notice.assert_awaited_once()
        self.assertEqual(self.state(self.ref),"unknown")
        self.assertEqual(self.f.tray.query("alerts",{})["count"],0)
