"""Production read model, synthetic messages and mock Muse only."""
import asyncio
import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from alpha_client import AlphaError
from digest import Digest
from echo_filter import fingerprint
from live import Service
from release_policy import key
from test_release6 import Memory,profile
from test_v13 import Fake, event, message, ROOM, NOW, ACK
from v13_local import policy
from v13_resident import make, snapshot
from v13_scheduled import ScheduledDigest, View


class ScopedFake(Fake):
    def query(self,op,p):
        out = super().query(op,p)
        out["items"] = [x for x in out["items"] if x["talker"]==p["talker"]]
        return out


class Scheduled(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        timer = patch("time.time",return_value=NOW)
        timer.start()
        self.addCleanup(timer.stop)
        self.client = ScopedFake()
        self.rec = profile()
        self.bot = fingerprint("return")
        self.config = policy(self.rec,self.client,self.bot,[ROOM],True,NOW,
                             future=True,excluded=[fingerprint("excluded")])
        self.db,self.cursors = Memory(),Memory()
        self.c = make(self.client,self.bot,self.config,self.rec,self.db,lambda:True,lambda:NOW)
        self.addCleanup(self.c.close)
        self.d = self.c.desk
        self.d.scheduled = True
        self.c.feed.live = True
        self.c.tools.online.set()
        self.path = self.root/"test.db"
        self.view = SimpleNamespace(read=lambda:(self.config,self.db.load()),
                                    config=lambda:self.config,bot=self.bot)
        self.d.save()
        self.restart()

    def restart(self):
        self.digest = ScheduledDigest(self.path,None,self.client,lambda:True,self.view,self.cursors,lambda:NOW)

    def queue(self,i,room=ROOM,text="明晚我在南门等你",store=True):
        e = event(i,sessionId=room,content=text)
        self.assertTrue(self.d.ingest(e))
        if store:
            self.assertFalse(self.digest.ingest(e))
        if i==1:
            self.client.rows = []
        self.client.rows.append(message(i,talker=room,text=text))

    def finish(self,chosen=()):
        transport = SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(self.c.tools.dispatch(transport,self.d,self.rec["session"],lambda:True))
        transport.send_chat.assert_awaited_once()
        arg = transport.send_chat.await_args.args[0]
        ticket = json.loads(arg[arg.index("{"):])["ticket"]
        self.d.lease["pairing_valid"] = lambda:True
        refs = []
        while True:
            page = self.c.tools.invoke("alpha.review",dict(action="next",ticket=ticket))["payload"]
            ticket = page["ticket"]
            refs.extend(x["ref"] for x in page["items"] if x["seq"] in chosen)
            if not page["more"]:
                break
        out = self.c.tools.invoke("alpha.review",dict(ticket=ticket,action="finish",
                                   notify=",".join(refs) or "none"))["payload"]
        self.assertFalse(out["send"])
        self.assertEqual(out["wechat_receipt"],"unverified")
        return out

    def alerts(self,after=0,limit=20):
        return self.digest.query("alerts",dict(after=after,limit=limit))

    def test_nonkeyword_and_silent_urgent(self):
        self.queue(1)
        self.queue(2,text="紧急会议已经取消，不用提交")
        self.assertEqual(self.alerts()["items"],[])
        self.finish([1])
        page = self.alerts()
        self.assertEqual([x["rawid"] for x in page["items"]],["1"])
        self.assertEqual(page["items"][0]["category"],"琉璃确认")
        self.assertEqual(self.alerts(page["nextAfter"])["count"],0)
        self.assertEqual(self.digest.query("daily",{})["important"],1)
        self.assertEqual(self.digest.query("daily",{})["total"],2)
        self.assertEqual(self.digest.query("memory",dict(keyword="南门"))["count"],1)
        self.assertEqual(self.digest.query("recent",{})["count"],2)
        self.assertNotIn("南门",str(self.cursors.value))

    def test_old_cursor_and_late_decision(self):
        old = Digest(self.path)
        old.ingest(event(77,content="紧急提交"))
        last = old.query("alerts",{})["nextAfter"]
        self.cursors = Memory()
        self.restart()
        self.queue(1)
        self.queue(2,room="new")
        self.finish([1,2])
        ref = key(self.d.state["salt"],ROOM,"1")[:32]
        self.d.state["rows"][ref]["reviewed"]=False
        self.d.save()
        first = self.alerts(last)
        self.assertEqual(first["items"][0]["rawid"],"2")
        self.d.state["rows"][ref]["reviewed"]=True
        self.d.save()
        self.restart()
        other = self.alerts(first["nextAfter"])
        self.assertEqual([x["rawid"] for x in other["items"]],["1"])
        self.assertGreater(other["nextAfter"],first["nextAfter"])
        self.assertEqual(self.alerts(last,1)["nextAfter"],first["nextAfter"])
        self.assertTrue(self.alerts(last,1)["hasMore"])
        self.assertEqual(self.alerts(other["nextAfter"])["count"],0)

    def test_cross_batch_cancel_and_reschedule(self):
        self.queue(1)
        self.finish([1])
        self.assertEqual(self.alerts()["count"],1)
        self.queue(2,text="取消，别来")
        self.assertEqual(self.alerts()["count"],0)
        self.finish()
        self.assertEqual(self.alerts()["count"],0)
        self.queue(3,text="明天碰面")
        self.finish([3])
        self.queue(4,text="改周三")
        self.finish([4])
        self.assertEqual([x["rawid"] for x in self.alerts()["items"]],["4"])

    def test_reaffirm_and_revoke(self):
        self.queue(1)
        self.finish([1])
        after = self.alerts()["nextAfter"]
        self.queue(2)
        self.finish([1])
        self.assertEqual(self.alerts(after)["count"],0)
        self.assertEqual(self.alerts()["count"],1)
        self.d.ingest(event(1,event="message.revoke"))
        self.assertEqual(self.alerts()["count"],0)

    def test_denied_future_and_credentials(self):
        for i,room in enumerate(("excluded","return","alice")):
            self.digest.ingest(event(80+i,sessionId=room))
        self.queue(1,room="new",text="验证码 123456")
        self.finish([1])
        self.assertFalse(self.alerts()["items"])
        with self.digest._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0],0)

    def test_lost_tray_message_repair(self):
        self.queue(1,store=False)
        self.digest.reader.rows=self.client.rows
        self.finish([1])
        self.assertTrue(self.alerts()["incomplete"])
        self.digest.poll()
        self.assertTrue(self.digest.ready)
        self.assertEqual(self.alerts()["count"],1)

    def test_wrong_account_repair(self):
        self.queue(1,store=False)
        self.finish([1])
        self.digest.reader.bad["accountId"] = "someone"
        self.assertFalse(self.digest.poll())
        self.assertFalse(self.digest.ready)
        self.assertFalse(self.alerts()["items"])

    def test_new_decision_after_long_disconnect(self):
        self.d.state["cursor"] = NOW-7*3600
        with patch.object(self.c.feed,"discover_future",return_value=None):
            self.c.feed.reconnect()
        self.assertIn("offline",self.d.state["coverage"])
        self.d.state["coverage"]["offline"][1] -= 90
        self.queue(1,room="other")
        self.finish([1])
        page = self.alerts()
        self.assertTrue(page["incomplete"])
        self.assertEqual(page["count"],1)
        self.assertEqual(self.digest.query("daily",{})["important"],1)
        self.d.state["gaps"] = []
        self.d.state["water"] = {}
        self.d.save()
        self.assertEqual(self.alerts(page["nextAfter"])["count"],0)
        self.assertEqual(self.alerts()["count"],1)
        self.assertTrue(self.alerts()["incomplete"])

    def test_capacity_does_not_silence_new_decisions(self):
        self.d.CAP = 1
        self.queue(1)
        self.finish([])
        self.queue(2)
        self.finish([2])
        self.assertIn("capacity",self.d.state["coverage"])
        self.assertTrue(self.alerts()["incomplete"])
        self.assertEqual([x["rawid"] for x in self.alerts()["items"]],["2"])

    def test_uncertain_older_candidate_and_changed_coverage(self):
        self.queue(1)
        self.finish([1])
        self.d.warn("offline")
        self.d.save()
        self.assertEqual(self.alerts()["count"],0)
        before = self.db.load()
        before["coverage"]["offline"][1] -= 5
        with patch.object(self.view,"read",side_effect=[(self.config,before),(self.config,self.db.load())]):
            with self.assertRaises(AlphaError):
                self.alerts()
        self.d.state["coverage"] = {}
        self.d.save()
        self.assertEqual(self.alerts()["count"],0)

    def test_ordinary_repair_after_important_and_no_duplicate(self):
        self.queue(1,store=False)
        self.queue(2,store=False,room="other")
        self.digest.reader.rows = self.client.rows
        self.finish([2])
        self.digest.poll()
        self.assertEqual([x["rawid"] for x in self.alerts()["items"]],["2"])
        self.assertFalse(self.alerts()["incomplete"])
        daily = self.digest.query("daily",{})
        self.assertEqual(daily["total"],1)
        self.assertTrue(daily["incomplete"])
        self.assertTrue(self.digest.query("recent",{})["incomplete"])
        self.digest.poll()
        self.digest.poll()
        daily = self.digest.query("daily",{})
        self.assertEqual((daily["total"],daily["important"]),(2,1))
        self.assertFalse(daily["incomplete"])
        self.assertEqual(self.alerts()["count"],1)

    def test_withdrawn_ordinary_never_recovered(self):
        self.queue(1,store=False)
        self.digest.reader.rows = self.client.rows
        self.finish([])
        self.digest.ingest(event(1,event="message.revoke"))
        self.client.calls.clear()
        self.digest.poll()
        self.assertFalse(self.client.calls)
        self.assertEqual(self.digest.query("daily",{})["total"],0)

    def test_coverage_gap_stale_after_read(self):
        self.queue(1)
        self.finish([1])
        self.d.state["gaps"]=[key(ROOM)]
        self.d.save()
        self.assertTrue(self.alerts()["incomplete"])
        self.assertEqual(self.alerts()["count"],0)
        self.d.state["gaps"]=[]
        self.d.save()
        with patch.object(self.view,"read",side_effect=[(self.config,self.db.load()),
                  (self.config,dict(self.db.load(),seq=999))]):
            with self.assertRaises(AlphaError):
                self.alerts()
        self.assertEqual(self.alerts()["count"],1)

    def test_live_protocol_in_isolation(self):
        self.queue(1)
        self.finish([1])
        svc = Service(self.client,self.digest,self.root,verify=lambda:True,send=lambda *x,**y:None)
        self.addCleanup(svc.media.close)
        for i,op in enumerate(("alerts","daily")):
            rid="fixture-"+str(i)
            (self.root/("request-"+rid+".json")).write_text(json.dumps(dict(id=rid,type=op)))
            marker=self.root/("request-"+rid+".ready")
            marker.write_text("1")
            os.utime(marker,(NOW,NOW))
            os.utime(self.root/("request-"+rid+".json"),(NOW,NOW))
            self.assertTrue(svc.handle(marker))
            result = json.loads((self.root/("result-"+rid+".json")).read_text())
            self.assertTrue(result["ok"])
            self.assertEqual(result["run"],svc.run_id)
            self.assertEqual(result["data"]["items"][0]["rawid"],"1")
            self.assertFalse(svc.handle(marker))

    def test_heartbeat_and_binding(self):
        stores={"policy.dpapi":Memory(self.config),"health.dpapi":Memory(snapshot(self.c,NOW)),
                "journal-"+key(self.config)[:24]+".dpapi":self.db}
        with patch("v13_scheduled.Sealed",side_effect=lambda p:stores[p.name]):
            view=View(self.root,"alice",self.bot,lambda:NOW)
            self.assertEqual(view.read()[0],self.config)
            for field,value in (("scheduled_ready",False),("time",NOW-45),("binding","wrong"),
                                ("grant","wrong"),("muse",False),("stage","stopped")):
                stores["health.dpapi"].save(dict(snapshot(self.c,NOW),**{field:value}))
                with self.assertRaises(AlphaError):
                    view.read()
            stores["health.dpapi"].save(snapshot(self.c,NOW))
            (self.root/"disabled").touch()
            with self.assertRaises(AlphaError):
                view.read()
