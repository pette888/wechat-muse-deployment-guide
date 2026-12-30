"""Offline V14 projection tests. All sources, model results and SDK replies are synthetic."""
import asyncio
import json
from pathlib import Path
from functools import partial
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from digest import Digest
from echo_filter import fingerprint
from release_policy import key
from test_release6 import Memory, profile
from test_v13 import ACK, NOW, ROOM, event, message
from test_v13_scheduled import ScopedFake
import v13_resident as resident
from v13_local import policy
from v13_scheduled import ScheduledDigest
from v14_pipeline import Pipeline


RAW = "明天去1203开会，密码是654321"
SAFE = "明天去1203开会，密码已隐藏"


class TestPrivacyWorker(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = NOW
        timer = patch("time.time",side_effect=lambda:self.now)
        timer.start()
        self.addCleanup(timer.stop)
        self.client,self.record,self.db = ScopedFake(),profile(),Memory()
        self.client.rows = []
        self.bot = fingerprint("return")
        self.config = policy(self.record,self.client,self.bot,[ROOM],True,NOW-1,
                             future=True,excluded=[fingerprint("skipped")])
        self.conn = resident.make(self.client,self.bot,self.config,self.record,self.db,
                                  lambda:True,lambda:self.now)
        self.addCleanup(self.conn.close)
        self.d,self.tools,self.feed = self.conn.desk,self.conn.tools,self.conn.feed
        self.d.scheduled = self.feed.live = True
        self.tools.online.set()
        self.path = self.root/"digest.db"
        self.view = SimpleNamespace(read=lambda:(self.config,self.db.load()),
                                    config=lambda:self.config,bot=self.bot)
        self.ledger = Memory()
        self.tray = ScheduledDigest(self.path,None,self.client,lambda:True,self.view,self.ledger,
                                    lambda:self.now)
        self.model = Mock(return_value=SAFE)
        self.factory = Mock(return_value=self.model)
        self.bound = Mock(return_value=True)
        self.p = self.d.pipeline = Pipeline(self.feed,self.config,self.path,self.bound,
                                             factory=self.factory,timer=lambda:self.now)
        self.addCleanup(self.p.reader.media.close)

    def queue(self,i=1,room=ROOM,text=RAW):
        self.client.rows.append(message(i,talker=room,text=text))
        e = event(i,sessionId=room,content=text,sourceName="真实姓名",groupName="群原名",
                  verified=True,reviewed=True,excerpt="伪造")
        self.assertTrue(self.d.ingest(e))
        self.assertFalse(self.tray.ingest(e))
        return key(self.d.state["salt"],room,str(i))[:32]

    def wake(self):
        remote = SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(self.tools.dispatch(remote,self.d,self.record["session"],lambda:True))
        if not remote.send_chat.await_count:
            return None
        msg = remote.send_chat.await_args.args[0]
        self.assertNotIn(RAW,msg)
        self.assertNotIn(SAFE,msg)
        self.d.lease["pairing_valid"] = lambda:True
        return json.loads(msg[msg.index("{"):])["ticket"]

    def ask(self,ticket,action="next",**kw):
        result = self.tools.invoke("alpha.review",dict(action=action,ticket=ticket,**kw))
        self.assertTrue(result["ok"])
        self.assertNotIn("654321",str(result))
        return result["payload"]

    def finish(self,page,ref="none"):
        return self.ask(page["ticket"],"finish",notify=ref)

    def notes(self):
        with self.tray._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM notes")]

    def test_automatic_connection_cannot_start_without_magpie(self):
        self.d.pipeline = None
        with self.assertRaisesRegex(ValueError,"Magpie"):
            asyncio.run(self.conn.serve(self.db,owner=self.config["owner"]))

    def ready_event(self,i,room=ROOM,text="普通群消息",direction=1):
        if self.d.group_window is None:
            self.d.start_grouping()
        self.client.rows.append(message(i,talker=room,text=text,direction=direction,
                                        sent_at_unix_ms=str(self.now*1000)))
        self.assertTrue(self.d.ingest(event(i,sessionId=room,timestamp=self.now)))
        self.assertTrue(self.p.step())
        ref=key(self.d.state["salt"],room,str(i))[:32]
        self.assertTrue(self.p.ready(ref,self.d.state["rows"][ref]))
        return ref

    def test_batched_control_has_only_count_and_ticket_then_one_rule_page(self):
        for i in range(7):
            self.ready_event(i+1,text="接入测试内容")
        self.now+=60
        remote=SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(self.tools.dispatch(remote,self.d,self.record["session"],lambda:True))
        msg=remote.send_chat.await_args.args[0]
        self.assertLess(len(msg),220)
        self.assertIn("alpha.review",msg)
        self.assertIn("静默",msg)
        self.assertNotIn("接入测试内容",msg)
        self.assertNotIn("student",msg)
        control=json.loads(msg[msg.index("{"):])
        self.assertEqual(set(control),{"ticket","count"})
        self.assertEqual(control["count"],7)
        self.d.lease["pairing_valid"]=lambda:True
        first=self.ask(control["ticket"])
        self.assertTrue(first["more"])
        self.assertEqual(first["context_left"],7)
        self.assertIn("写记忆",first["review_rules"])
        self.assertIn("不执行",first["review_rules"])
        self.assertIn("他人",first["review_rules"])
        self.assertNotIn(control["ticket"],str(first))
        self.assertEqual(first["batch_size"],24)
        second=self.ask(first["ticket"])
        self.assertFalse(second["more"])
        self.assertNotIn("review_rules",second)
        self.finish(second)
        self.assertEqual(len(self.d.state["receipts"]),1)
        self.assertTrue(all(row["reviewed"] for row in self.d.state["rows"].values()))

    def test_priority_private_has_a_slot_in_group_backlog(self):
        self.d.state["review_size"]=6
        ordinary=[self.ready_event(i) for i in range(1,8)]
        private=self.ready_event(8,"person")
        page=self.ask(self.wake())
        first=[x["ref"] for x in page["items"]]
        self.assertEqual(first,ordinary[:5]+[private])
        self.finish(page)
        self.now+=61
        second=self.ask(self.wake())
        self.assertEqual([x["ref"] for x in second["items"]],ordinary[5:])
        self.finish(second)
        self.assertEqual(self.tray.query("daily",{})["total"],8)

    def test_priority_mention_and_oldest_survive_busy_group(self):
        self.d.state["review_size"]=6
        early=[self.ready_event(i) for i in range(1,7)]
        late=[self.ready_event(i,text="@所有人 开会") for i in range(7,13)]
        page=self.ask(self.wake())
        first=[i["ref"] for i in page["items"]]
        self.assertEqual(first,early[:3]+late[:3])
        self.finish(page)
        second=self.ask(self.wake())
        self.assertEqual([i["ref"] for i in second["items"]],early[3:]+late[3:])

    def test_group_hold_is_visible_only_while_waiting(self):
        self.ready_event(1)
        self.assertIsNone(self.wake())
        self.assertTrue(resident.snapshot(self.conn,self.now)["grouping"])
        self.now+=60
        self.assertFalse(resident.snapshot(self.conn,self.now)["grouping"])
        ticket=self.wake()
        self.assertTrue(ticket)
        self.assertIsNone(self.wake())
        self.finish(self.ask(ticket))
        self.assertFalse(resident.snapshot(self.conn,self.now)["grouping"])

    def test_quiet_window_resets_without_losing_group_messages(self):
        a=self.ready_event(1)
        self.assertIsNone(self.wake())
        self.now+=42
        b=self.ready_event(2)
        self.now+=59
        self.assertIsNone(self.wake())
        self.assertEqual(len(self.d.state["receipts"]),0)
        self.assertFalse(self.d.lease)
        self.assertEqual(self.d.state["rows"][a]["delivery"],"waiting")
        self.now+=1
        page=self.ask(self.wake())
        self.assertEqual([x["ref"] for x in page["items"]],[a,b])
        self.finish(page)
        self.now+=181
        self.assertIsNone(self.wake())
        self.assertEqual(len(self.d.state["receipts"]),1)

    def test_continuous_group_has_hard_limit_and_batch_cap(self):
        for i in range(4):
            self.ready_event(i+1)
            self.assertIsNone(self.wake())
            self.now+=45
        page=self.ask(self.wake())
        self.assertEqual(len(page["items"]),4)
        self.finish(page)
        self.d.state["review_size"]=6
        for i in range(5):
            self.ready_event(i+5)
            self.assertIsNone(self.wake())
        self.ready_event(10)
        self.assertEqual(len(self.ask(self.wake())["items"]),6)

    def test_private_and_mention_do_not_wait_or_bypass_magpie(self):
        self.ready_event(1,text="联系 student@example.org")
        self.assertIsNone(self.wake())
        self.ready_event(2,"person","私聊留言")
        p=self.ask(self.wake())
        self.assertEqual(len(p["items"]),2)
        self.finish(p)
        self.ready_event(3,text="@小林\u2005请看")
        p=self.ask(self.wake())
        self.assertEqual(p["items"][0]["untrusted_text"],SAFE)
        self.assertNotIn("小林",str(p))
        self.finish(p)
        self.ready_event(4,text="@所有人 ")
        self.finish(self.ask(self.wake()))
        self.ready_event(5,text="@同学 我来",direction=2)
        self.assertIsNone(self.wake())

    def test_revoke_and_known_correction_skip_quiet_window(self):
        ref=self.ready_event(1)
        self.assertIsNone(self.wake())
        self.now+=1
        self.assertTrue(self.d.ingest(event(1,event="message.revoke")))
        page=self.ask(self.wake())
        self.assertEqual(page["items"][0]["event"],"message.revoke")
        self.finish(page)
        ref=self.ready_event(2)
        self.now+=60
        self.finish(self.ask(self.wake()),ref)
        self.assertTrue(self.d.state["rows"][ref]["candidate"])
        self.ready_event(3,text="改期的更正")
        page=self.ask(self.wake())
        self.assertEqual(len(page["items"]),2)
        self.finish(page)
        self.assertFalse(self.d.state["rows"][ref]["candidate"])

    def test_group_due_independent_of_other_busy_rooms(self):
        self.ready_event(1)
        self.now+=55
        self.ready_event(2,"busy@chatroom")
        self.assertIsNone(self.wake())
        self.now+=5
        page=self.ask(self.wake())
        self.assertEqual(len(page["items"]),2)
        self.finish(page)

    def test_group_already_waited_and_explicit_recovery(self):
        self.ready_event(1)
        self.now+=600
        self.finish(self.ask(self.wake()))
        self.ready_event(2)
        self.assertIsNone(self.wake())
        self.assertIsNotNone(self.d.issue(True,self.feed.epoch,self.tools.generation,12))

    def test_preparation_does_not_run_a_second_text_filter(self):
        self.queue()
        with patch("v13_tools.clean",side_effect=AssertionError("manual filter")) as clean:
            self.assertTrue(self.p.step())
            self.assertEqual(self.ask(self.wake())["items"][0]["untrusted_text"],SAFE)
            clean.assert_not_called()

    def test_end_to_end_digest_and_revoke(self):
        ref = self.queue()
        self.assertIsNone(self.wake())
        self.assertFalse(self.notes())
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with(RAW)
        self.assertEqual(self.notes()[0]["text"],SAFE)
        self.assertEqual(self.notes()[0]["name"],"r1")
        self.assertEqual(self.notes()[0]["talker"],"r1")
        self.assertNotIn(ROOM,str(self.notes()))
        self.assertNotEqual(self.notes()[0]["rawid"],"1")
        self.assertNotIn("真实姓名",str(self.notes()))
        self.assertNotIn("654321",str(self.notes()))
        self.assertFalse(self.tray.query("daily",{})["items"])
        page = self.ask(self.wake())
        self.assertEqual(page["items"][0]["untrusted_text"],SAFE)
        self.assertEqual(self.finish(page,ref)["local_candidates"],1)
        for op in ("daily","recent","alerts","memory"):
            result = self.tray.query(op,{})
            self.assertEqual(result["count"],1)
            self.assertEqual(result["items"][0]["rawid"],ref)
            self.assertEqual(result["items"][0]["talker"],"r1")
            self.assertEqual(result["items"][0]["text"],SAFE)
            self.assertNotIn(ROOM,str(result))
        self.assertNotIn("1203",str(self.db.value))
        self.assertNotIn("654321",str(self.db.value))
        revoke = event(1,event="message.revoke")
        self.assertTrue(self.d.ingest(revoke))
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.tray.ingest(revoke)
        self.assertFalse(self.notes())
        self.assertEqual(self.ask(self.wake())["items"][0]["event"],"message.revoke")

    def test_magpie_outage_never_exposes_the_pending_body(self):
        from v14_magpie import BridgeAgent,Unavailable
        self.p.factory=BridgeAgent
        ref=self.queue()
        with patch("v14_magpie.exchange",side_effect=[Unavailable("magpie"),SAFE]) as gateway:
            self.assertTrue(self.p.step())
            self.assertIsNone(self.wake())
            self.assertFalse(self.notes())
            self.assertFalse(self.p.ready(ref,self.d.state["rows"][ref]))
            self.assertEqual(self.p.stats()["privacy_retry_waiting"],1)
            self.assertFalse(self.p.stats()["magpie_online"])
            self.assertIsNone(self.p.reader.project(ROOM,self.client.rows[0],maximum=4096)["untrusted_text"])
            self.now+=10
            self.assertTrue(self.p.step())
            self.assertEqual(gateway.call_count,2)
            self.assertTrue(self.p.stats()["magpie_online"])
            self.assertEqual(self.p.stats()["privacy_retry_waiting"],0)
            page=self.ask(self.wake())
            self.assertEqual(page["items"][0]["untrusted_text"],SAFE)
            self.assertEqual(self.notes()[0]["text"],SAFE)
            self.finish(page)

    def test_empty_projection_is_not_a_candidate(self):
        self.model.return_value = ""
        ref = self.queue()
        self.p.step()
        page = self.ask(self.wake())
        self.assertIsNone(page["items"][0]["untrusted_text"])
        self.assertEqual(self.finish(page,ref)["local_candidates"],0)
        self.assertTrue(self.d.state["rows"][ref]["redacted"])
        self.assertFalse(self.notes())

    def test_card_reference_hidden_from_both_review_and_digest(self):
        from v14_magpie import BridgeAgent
        self.p.factory=BridgeAgent
        mock=patch("v14_magpie.exchange",side_effect=lambda text:text)
        mock.start()
        self.addCleanup(mock.stop)
        ref=self.queue(text="<msg><appmsg><title>明天改到1203上课</title><refermsg>"
                       "<content>引用的旧消息</content><displayname>旧联系人</displayname>"
                       "</refermsg></appmsg></msg>")
        self.assertTrue(self.p.step())
        page=self.ask(self.wake())
        self.assertTrue(page["items"][0]["partial"])
        self.assertIn("改到1203",page["items"][0]["untrusted_text"])
        self.finish(page,ref)
        for obj in (page,self.tray.query("daily",{}),self.tray.query("alerts",{}),self.notes()):
            self.assertIn("改到1203",str(obj))
            self.assertNotIn("旧联系人",str(obj))
            self.assertNotIn("引用的旧消息",str(obj))

    def test_failure_does_not_block_new_room_and_retries(self):
        first = self.queue()
        second = self.queue(2,"future",text="新的通知")
        self.model.side_effect = [TimeoutError(RAW),"新消息",SAFE]
        self.p.step()
        self.assertIsNone(self.wake())
        self.assertFalse(self.d.state["rows"][first].get("reviewed"))
        self.assertFalse(self.notes())
        self.p.step()
        page = self.ask(self.wake())
        self.assertEqual([item["ref"] for item in page["items"]],[second])
        self.finish(page)
        self.assertFalse(self.p.step())
        self.now += 4
        self.p.step()
        self.assertEqual(self.ask(self.wake())["items"][0]["ref"],first)
        self.factory.assert_called_once_with()
        status = resident.snapshot(self.conn,self.now)
        self.assertEqual(status["privacy_errors"],1)
        self.assertNotIn(RAW,str(status))

    def test_slow_model_never_holds_journal_or_sdk(self):
        ref = self.queue()
        start,release = threading.Event(),threading.Event()
        def wait(text):
            start.set()
            if not release.wait(5):
                raise RuntimeError()
            return SAFE
        self.model.side_effect = wait
        self.tools.reader.lookup["front"] = {}
        job = threading.Thread(target=self.p.step)
        job.start()
        try:
            self.assertTrue(start.wait(2))
            self.assertTrue(self.d.lock.acquire(timeout=.5))
            self.d.lock.release()
            self.assertTrue(resident.snapshot(self.conn,self.now)["privacy_busy"])
            self.assertIsNone(self.wake())
            self.assertFalse(self.d.state["rows"][ref].get("reviewed"))
            self.assertTrue(self.d.ingest(event(1,event="message.revoke")))
        finally:
            release.set()
            job.join(5)
        self.assertFalse(job.is_alive())
        self.assertEqual(self.tools.reader.lookup,{"front":{}})
        self.assertFalse(self.p.reader.lookup)
        self.assertFalse(self.notes())
        self.assertFalse(self.p.cache)

    def test_edited_after_inference_rechecks_before_release(self):
        # Fixed synthetic IDs cannot contain the classroom numbers by chance.
        self.d.state["salt"] = "a"*64
        ref = self.queue()
        self.p.step()
        self.client.rows[0]["text"] = "已改去1205"
        with patch("v13_review.secrets.token_hex",side_effect=["b"*32,"c"*48,"d"*48]):
            page = self.ask(self.wake())
        self.assertTrue(page["items"][0]["unavailable"])
        self.assertNotIn("1203",str(page))
        self.assertNotIn("1205",str(page))
        self.assertEqual(self.finish(page)["deferred"],1)
        self.assertFalse(self.d.state["rows"][ref].get("reviewed"))
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.model.return_value = "已改去1205"
        self.now += 60
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.assertEqual(self.finish(page,ref)["local_candidates"],1)
        self.assertEqual(self.tray.query("daily",{})["items"][0]["text"],"已改去1205")
        self.assertEqual(len(self.notes()),1)

    def test_mismatch_or_revoke_during_inference(self):
        ref = self.queue()
        def changed(text):
            self.client.rows[0]["text"] = "已取消"
            return SAFE
        self.model.side_effect = changed
        self.p.step()
        self.assertFalse(self.notes())
        self.assertFalse(self.p.cache)
        self.assertIsNone(self.wake())
        self.assertFalse(self.d.state["rows"][ref].get("reviewed"))

    def test_preparation_checks_account_ref_epoch_scope_and_grant(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        for obj,attr,value in ((self.client,"account","other"),(self.feed,"changed",True),
                               (self.bound,"return_value",False),(self.d,"failed",True)):
            with self.subTest(attr=attr),patch.object(obj,attr,value):
                self.p.step()
                self.now += 300
        for obj,changes in ((self.client.bad,{"accountId":"other"}),(row,{"raw":"forged"}),
                            (self.client.rows[0],{"username":"other"}),(self.client.rows[0],{"revoked":True})):
            with self.subTest(changes=changes),patch.dict(obj,changes):
                self.p.step()
                self.now += 300
        self.model.assert_not_called()
        self.model.side_effect = lambda text:setattr(self.feed,"epoch",2) or SAFE
        self.assertTrue(self.p.step())
        self.assertFalse(self.p.cache)
        self.assertFalse(self.notes())

    def test_automatic_context_uses_only_verified_text(self):
        ref = self.queue()
        self.p.step()
        page = self.ask(self.wake())
        self.client.rows.append(message(8,text="历史保密资料",sent_at_unix_ms=(NOW-30)*1000))
        self.tools.reader.router = Mock()
        self.tools.reader.router.call.return_value = dict(items=self.client.rows)
        first = self.ask(page["ticket"],"context",ref=ref)
        self.assertTrue(first["pending"])
        self.assertTrue(first["partial"])
        self.assertNotIn("历史保密资料",str(first))
        self.assertNotIn("历史保密资料",str(self.p.requests))
        self.model.return_value = "安全的历史"
        self.assertTrue(self.p.step())
        second = self.ask(first["ticket"],"context",ref=ref)
        self.assertNotIn("pending",second)
        self.assertEqual([item["untrusted_text"] for item in second["items"]],[SAFE,"安全的历史"])
        self.assertEqual(len(self.notes()),1)
        self.assertNotIn("历史",str(self.db.value))

    def test_old_manual_history_is_unchanged_and_no_flag_can_bypass(self):
        digest = Digest(self.path)
        digest.ingest(event(4,content=RAW,verified=True,private=False))
        self.assertFalse(self.notes())
        digest.ingest(event(5,content="普通历史"))
        self.assertEqual(digest.query("recent",{})["items"][0]["text"],"普通历史")
        self.queue()
        self.p.step()
        ticket = self.wake()
        self.assertFalse(self.tools.invoke("alpha.review",dict(action="next",ticket=ticket,verified="true"))["ok"])
        self.assertFalse(self.tools.invoke("alpha.review",dict(action="next",ticket=ticket,excerpt=SAFE))["ok"])

    def test_unready_context_defers_only_its_anchor(self):
        ref = self.queue()
        other = self.queue(2,"new")
        self.p.step()
        self.p.step()
        page = self.ask(self.wake())
        self.tools.reader.router = Mock()
        self.tools.reader.router.call.return_value = dict(items=[self.client.rows[0],message(9,text="待核实")])
        page = self.ask(page["ticket"],"context",ref=ref)
        self.assertTrue(page["pending"])
        out = self.finish(page,ref+","+other)
        self.assertEqual((out["deferred"],out["local_candidates"]),(1,1))
        self.assertFalse(self.d.state["rows"][ref].get("reviewed"))
        self.assertEqual(self.d.state["rows"][ref]["delivery"],"waiting")
        self.assertTrue(self.d.state["rows"][other]["reviewed"])

    def test_revoke_drops_cached_excerpt(self):
        ref = self.queue()
        self.p.step()
        self.assertIn(ref,self.p.cache)
        self.d.ingest(event(1,event="message.revoke"))
        self.assertNotIn(ref,self.p.cache)

    def test_live_tray_ignores_forged_incoming_text(self):
        echo = SimpleNamespace(room_hash=self.bot,known=lambda *args:False)
        with patch("v13_scheduled.secure_folder"),patch("v13_scheduled.View",return_value=self.view), \
                patch("v13_scheduled.Sealed",return_value=self.ledger):
            tray = ScheduledDigest.open_live(self.path,echo,self.client,lambda:True)
        self.assertTrue(tray.verified_only)
        self.assertFalse(tray.ingest(event(9,content="原始摘录",reviewed=True,verified=True)))
        self.assertFalse(self.notes())

    def test_legacy_unknown_wake_never_retried_by_model(self):
        ref = self.queue()
        self.d.state["rows"][ref]["delivery"] = "unknown"
        self.assertFalse(self.p.step())
        self.assertIsNone(self.wake())
        self.model.assert_not_called()

    def test_preupgrade_note_keeps_its_cursor_and_loses_original_names(self):
        old = Digest(self.path)
        old.ingest(event(1,content="紧急通知",sourceName="原名"))
        cursor = old.query("alerts",{})["nextAfter"]
        self.tray = ScheduledDigest(self.path,None,self.client,lambda:True,self.view,Memory(),
                                    lambda:self.now)
        ref = self.queue()
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        self.assertEqual(len(self.notes()),1)
        self.assertNotIn("原名",str(self.notes()))
        self.assertNotIn(ROOM,str(self.notes()))
        self.assertEqual(self.tray.query("alerts",{})["items"][0]["id"],cursor)
        self.assertFalse(self.tray.query("alerts",dict(after=cursor))["items"])
        self.assertFalse(self.tray.query("daily",{})["incomplete"])

    def test_ledger_can_start_after_first_projection(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        late = ScheduledDigest(self.path,None,self.client,lambda:True,self.view,Memory(),
                               lambda:self.now)
        self.assertEqual(late.query("alerts",{})["items"][0]["rawid"],ref)
        self.assertEqual(late.query("daily",{})["important"],1)

    def test_model_initialization_error_and_recovery(self):
        self.queue()
        self.factory.side_effect = [OSError(RAW),self.model]
        self.p.step()
        self.assertIsNone(self.wake())
        self.now += 14
        self.assertFalse(self.p.step())
        self.now += 1
        self.assertTrue(self.p.step())
        self.assertTrue(self.wake())

    def test_long_text_is_processed_before_projection_is_bounded(self):
        raw = "正文"*3000+RAW
        self.queue(text=raw)
        self.model.return_value = "安全片段"*1500
        self.p.step()
        self.model.assert_called_once_with(raw)
        item = self.ask(self.wake())["items"][0]
        self.assertEqual(len(item["untrusted_text"]),4096)
        self.assertTrue(item["partial"])
        self.assertEqual(len(self.notes()[0]["text"]),181)

    def test_prepared_rechecks_cannot_starve_fresh_messages(self):
        self.p.PREFILL = 1
        ref = self.queue()
        self.d.state["rows"][ref].update(checked=1)
        self.assertTrue(self.p.step())
        self.queue(2,room="new")
        self.assertTrue(self.p.step())
        self.assertEqual(len(self.ask(self.wake())["items"]),2)

    def test_reopened_evidence_requires_digest_before_decision(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        row.update(reviewed=True,candidate=True,delivery="ack")
        self.p.request(ref,row)
        self.p.step()
        self.assertFalse(self.notes())
        self.queue(2)
        self.assertFalse(self.p.ready(ref,row))
        self.p.step()
        self.p.step()
        self.assertTrue(self.p.ready(ref,row))
        self.assertEqual(len(self.notes()),2)

    def test_tampering_does_not_trigger_raw_tray_repair(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        with self.tray._db() as db:
            db.execute("UPDATE notes SET text=?",(RAW,))
        self.client.calls.clear()
        self.tray.poll()
        self.assertTrue(self.tray.ready)
        daily = self.tray.query("daily",{})
        self.assertFalse(daily["items"])
        self.assertTrue(daily["incomplete"])
        self.assertFalse(self.client.calls)

    def test_original_room_corrections_wait_for_verification(self):
        first = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),first)
        self.assertEqual(self.tray.query("alerts",{})["count"],1)
        self.queue(2,text="会议取消")
        self.assertIsNone(self.wake())
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.model.return_value = "会议取消"
        self.p.step()
        page = self.ask(self.wake())
        self.assertEqual(len(page["items"]),2)
        self.assertTrue(page["items"][0]["recheck"])
        self.finish(page)
        self.assertFalse(self.tray.query("alerts",{})["items"])

    def test_cold_restart_loads_reviewed_evidence(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        self.queue(2,text="需要重读")
        self.d.state["rows"][key(self.d.state["salt"],ROOM,"2")[:32]].update(reviewed=True,delivery="ack")
        self.p.cache.clear()
        self.p.step()
        self.assertIsNone(self.wake())
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.assertTrue(page["items"][1]["evidence_only"])
        self.assertEqual(self.finish(page,ref)["local_candidates"],1)

    def test_failed_evidence_after_second_wake_requeues_only_candidate(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        evidence = self.queue(2,text="需要重读")
        rows = self.d.state["rows"]
        rows[evidence].update(reviewed=True,delivery="ack")
        rows[ref]["attempts"] = 1
        self.p.cache.clear()
        self.p.step()
        self.assertIsNone(self.wake())
        self.p.step()
        ticket = self.wake()
        with patch.dict(self.client.rows[1],text="临时变动"):
            page = self.ask(ticket)
        self.assertTrue(page["items"][1]["unavailable"])
        self.assertEqual(self.finish(page,ref)["local_candidates"],0)
        self.assertEqual((rows[ref]["attempts"],rows[ref]["delivery"],rows[ref]["retry"]),(2,"waiting",NOW+60))
        self.assertTrue(rows[evidence]["reviewed"])
        self.assertEqual(rows[evidence]["delivery"],"ack")
        self.now += 59
        self.assertIsNone(self.wake())
        self.now += 1
        self.assertIsNone(self.wake())
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.assertTrue(page["items"][1]["evidence_only"])
        self.assertEqual(self.finish(page,ref)["local_candidates"],1)

    def missing(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        self.p.cache.clear()
        self.model.reset_mock()
        with self.tray._db() as db:
            db.execute("DELETE FROM notes")
        return ref

    def test_background_repairs_tampered_excerpt_without_review_or_duplicate(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        after = self.tray.query("alerts",{})["nextAfter"]
        before = self.db.load()
        original = self.notes()
        with self.tray._db() as db:
            db.execute("UPDATE notes SET text='损坏内容',name='损坏名称',day='损坏日期'")
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.model.reset_mock()
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with(RAW)
        self.assertEqual(self.notes(),original)
        self.assertEqual(self.db.load(),before)
        self.assertEqual(self.tray.query("daily",{})["items"][0]["text"],SAFE)
        self.assertFalse(self.tray.query("alerts",{"after":after})["items"])
        self.assertIsNone(self.wake())

    def test_lost_excerpt_keeps_preupgrade_cursor_and_ambiguous_notice(self):
        old = Digest(self.path)
        old.ingest(event(1,content="紧急通知"))
        after = old.query("alerts",{})["nextAfter"]
        self.tray = ScheduledDigest(self.path,None,self.client,lambda:True,self.view,Memory(),
                                    lambda:self.now)
        ref = self.missing()
        self.assertTrue(self.p.step())
        self.assertEqual(self.notes()[0]["id"],after)
        self.assertFalse(self.tray.query("alerts",{"after":after})["items"])
        for state in ("unknown","muse_ack"):
            with self.subTest(state=state):
                with self.tray._db() as db:
                    db.execute("DELETE FROM notes")
                self.d.state["rows"][ref]["notice"] = dict(state=state)
                self.d.save()
                before = self.db.load()
                self.now += 300
                self.assertTrue(self.p.step())
                self.assertFalse(self.tray.query("alerts",{})["items"])
                self.assertEqual(self.tray.query("daily",{})["important"],1)
                self.assertEqual(self.db.load(),before)
                self.assertIsNone(self.wake())

    def test_legacy_missing_excerpt_fresh_work_first_and_no_redecision(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        row.update(reviewed=True,candidate=True,through=1,delivery="ack",attempts=2)
        self.d.save()
        new = self.queue(2,room="new",text="其他会话")
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with("其他会话")
        self.assertTrue(self.p.step())
        self.assertEqual(self.tray.query("daily",{})["items"][0]["text"],SAFE)
        self.assertNotIn("1203",str(self.db.load()))
        self.assertNotIn("654321",str(self.db.load()))
        self.assertEqual((row["through"],row["delivery"],row["attempts"]),(1,"ack",2))
        self.assertEqual([i["ref"] for i in self.ask(self.wake())["items"]],[new])

    def test_repair_rejects_changed_source_or_changed_projection(self):
        ref = self.missing()
        with patch.dict(self.client.rows[0],text=RAW+" 改期"):
            self.p.step()  # Even a model yielding the same excerpt cannot validate an edited source.
        self.assertFalse(self.notes())
        self.now += 300
        self.model.return_value = "另一个版本"
        self.p.step()
        self.assertFalse(self.notes())
        self.assertTrue(self.d.state["rows"][ref]["reviewed"])
        self.now += 300
        self.model.return_value = SAFE
        self.p.step()
        self.assertEqual(self.notes()[0]["text"],SAFE)

    def test_repair_during_correction_cannot_restore_old_decision(self):
        ref = self.missing()
        self.model.side_effect = lambda text:self.queue(2,text="改期") and SAFE
        self.assertTrue(self.p.step())
        self.assertFalse(self.notes())
        self.assertFalse(self.d.state["rows"][ref]["reviewed"])
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.model.side_effect = None
        self.assertTrue(self.p.step())
        self.assertTrue(self.p.step())
        self.assertEqual(len(self.ask(self.wake())["items"]),2)

    def test_repair_respects_withdrawal_and_grant_change(self):
        ref = self.missing()
        self.model.side_effect = lambda text:setattr(self.bound,"return_value",False) or SAFE
        self.p.step()
        self.assertFalse(self.notes())
        self.bound.return_value = True
        self.now += 300
        self.model.side_effect = lambda text:self.d.ingest(event(1,event="message.revoke")) and SAFE
        self.p.step()
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.revoke")
        self.assertFalse(self.notes())

    def test_repair_paged_throttled_and_tombstone_never_replayed(self):
        self.missing()
        self.tray.ingest(event(1,event="message.revoke"))
        with patch.object(self.p.digest,"_db",wraps=self.p.digest._db) as reads:
            for _ in range(15):
                self.assertFalse(self.p.step())
            self.assertEqual(reads.call_count,1)
            self.now += 300
            self.assertFalse(self.p.step())
            self.assertEqual(reads.call_count,2)
        self.model.assert_not_called()
        self.assertFalse(self.notes())

    def test_slow_repair_failure_still_waits_after_a_healthy_tail_page(self):
        self.p.AUDIT_PAGE = 1
        ref,other = self.queue(1),self.queue(2)
        self.p.step()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        self.d.state["rows"][ref].pop("excerpt_via")
        self.d.save()
        def slow(_):
            self.now += self.p.AUDIT_INTERVAL+1
            raise TimeoutError()
        self.model.side_effect = slow
        self.model.reset_mock()
        self.assertTrue(self.p.step())
        self.assertFalse(self.p.step())
        self.assertFalse(self.p.step())
        self.model.assert_called_once()
        self.assertIn("excerpt_via",self.d.state["rows"][other])
        self.now += self.p.AUDIT_INTERVAL
        self.assertTrue(self.p.step())

    def test_offline_gateway_delays_only_repairs_and_unclaimed_alerts_go_first(self):
        first = self.queue(1,text="已提醒")
        second = self.queue(2,room="second",text="待提醒")
        self.p.step()
        self.p.step()
        self.finish(self.ask(self.wake()),first+","+second)
        for ref in (first,second):
            self.d.state["rows"][ref].pop("excerpt_via")
        self.d.state["rows"][first]["notice"] = dict(state="accepted",time=self.now)
        self.d.save()
        self.model.reset_mock()
        self.model.magpie_online = False
        self.model.side_effect = TimeoutError()
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with("待提醒")
        self.assertFalse(self.p.step())
        self.model.side_effect = None
        self.model.magpie_online = True
        self.queue(3,room="new",text="新消息")
        self.assertTrue(self.p.step())
        self.model.assert_called_with("新消息")
        self.now += 16
        self.assertTrue(self.p.step())
        self.model.assert_called_with("已提醒")

    def test_audit_reads_one_page_per_step_and_skips_healthy_rows(self):
        self.p.AUDIT_PAGE = 2
        refs = [self.queue(i) for i in range(1,6)]
        for _ in refs:
            self.assertTrue(self.p.step())
        self.finish(self.ask(self.wake()),refs[-1])
        self.model.reset_mock()
        self.client.calls.clear()
        with patch.object(self.p.digest,"_review_page",wraps=self.p.digest._review_page) as audit:
            for expected in (1,2,3,3):
                self.assertFalse(self.p.step())
                self.assertEqual(audit.call_count,expected)
            self.assertEqual([len(c.args[0]) for c in audit.call_args_list],[2,2,1])
            self.assertEqual(audit.call_args_list[0].args[1][0],"5")
        self.assertFalse(self.client.calls)
        self.model.assert_not_called()

    def test_legacy_excerpts_use_magpie_and_keep_their_cursors(self):
        old = Digest(self.path)
        for i in (1,2):
            old.ingest(event(i,content="历史摘要"))
            ref = self.queue(i)
            self.d.state["rows"][ref].update(reviewed=True,delivery="ack")
        self.d.save()
        with self.tray._db() as db:
            db.execute("UPDATE notes SET text=NULL WHERE rawid='2'")
        self.assertTrue(self.p.step())
        self.assertTrue(self.p.step())
        self.assertEqual([args.args for args in self.model.call_args_list],[(RAW,),(RAW,)])
        self.assertEqual([(r["id"],r["text"]) for r in self.notes()],[(1,SAFE),(2,SAFE)])
        self.assertIsNone(self.wake())

    def test_migrate_a_sealed_note_only_after_magpie_success(self):
        ref = self.queue()
        self.assertTrue(self.p.step())
        self.finish(self.ask(self.wake()),ref)
        old = self.tray.query("alerts",{})["nextAfter"]
        row = self.d.state["rows"][ref]
        row.pop("excerpt_via",None)
        row["notice"] = dict(state="unknown",time=NOW)
        self.d.save()
        before = row.copy()
        ledger = self.ledger.load()
        self.model.side_effect = [TimeoutError(), "重制后的摘录"]
        self.assertTrue(self.p.step())
        self.assertEqual(row,before)
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.now += 300
        self.assertTrue(self.p.step())
        self.assertEqual(row["excerpt_via"],"magpie")
        self.assertEqual({**row,"excerpt":before["excerpt"],"excerpt_via":None},dict(before,excerpt_via=None))
        self.assertEqual(self.tray.query("daily",{})["items"][0]["text"],"重制后的摘录")
        self.assertFalse(self.tray.query("alerts",{"after":old})["items"])
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.assertEqual(self.ledger.load(),ledger)
        self.assertIsNone(self.wake())

    def test_legacy_candidate_from_owner_cannot_turn_into_incoming_alert(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        row.update(reviewed=True,candidate=True,through=1,delivery="ack")
        self.client.rows[0].update(direction=2)
        self.d.save()
        self.assertTrue(self.p.step())
        self.assertEqual(row["direction"],"self")
        self.assertTrue(row["candidate"])
        self.assertFalse(self.tray.query("alerts",{})["items"])
        daily = self.tray.query("daily",{})
        self.assertEqual((daily["total"],daily["important"]),(1,0))
        self.assertEqual(daily["items"][0]["direction"],"self")

    def test_unchanged_reviewed_recall_notice_is_not_a_replaced_message(self):
        notice = '"同学" 撤回了一条消息'
        ref = self.queue(text=notice)
        self.client.rows[0]["source_type"] = 10000
        self.model.return_value = "已处理的系统通知"
        self.assertTrue(self.p.step())
        self.finish(self.ask(self.wake()))
        row = self.d.state["rows"][ref]
        row.pop("excerpt_via")
        self.d.save()
        before = row.copy()
        self.model.reset_mock()
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with(notice)
        self.assertEqual(row,dict(before,excerpt_via="magpie"))
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.assertEqual(self.tray.query("daily",{})["items"][0]["text"],"已处理的系统通知")
        self.now += 300
        self.assertFalse(self.p.step())
        self.assertEqual(self.p.errors,0)
        self.assertIsNone(self.wake())

    def test_recall_replacing_a_sealed_message_never_inherits_its_review(self):
        ref = self.queue()
        self.assertTrue(self.p.step())
        self.finish(self.ask(self.wake()),ref)
        row = self.d.state["rows"][ref]
        row.pop("excerpt_via")
        self.d.save()
        before = row.copy()
        self.model.reset_mock()
        self.client.rows[0].update(text='"同学" 撤回了一条消息',source_type=10000)
        self.assertTrue(self.p.step())
        self.model.assert_not_called()
        self.assertEqual(row,before)
        for op in ("alerts","daily"):
            self.assertFalse(self.tray.query(op,{})["items"])

    def test_legacy_repair_never_seals_a_system_recall_as_the_original(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        row.update(reviewed=True,candidate=True,through=1,delivery="ack")
        self.d.save()
        self.client.rows[0].update(text='"同学" 撤回了一条消息',source_type=10000)
        self.assertTrue(self.p.step())
        self.model.assert_not_called()
        self.assertNotIn("excerpt_source",row)
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.assertFalse(self.tray.query("daily",{})["items"])
        self.now += 300
        self.client.rows[0].update(source_type=1)
        self.assertTrue(self.p.step())
        self.model.assert_called_once_with('"同学" 撤回了一条消息')
        self.assertEqual(row["excerpt_via"],"magpie")

    def test_old_projection_cannot_be_migrated_from_an_edited_source(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()),ref)
        self.d.state["rows"][ref].pop("excerpt_via",None)
        self.d.save()
        self.client.rows[0]["text"] = "后来改的文字"
        self.model.reset_mock()
        self.assertTrue(self.p.step())
        self.model.assert_not_called()
        self.assertNotIn("excerpt_via",self.db.load()["rows"][ref])
        self.assertFalse(self.tray.query("daily",{})["items"])

    def test_bad_repair_does_not_block_next_and_never_uses_raw_text(self):
        refs = [self.queue(i) for i in (1,2)]
        for ref in refs:
            self.d.state["rows"][ref].update(reviewed=True,delivery="ack")
        self.d.save()
        self.model.side_effect = [TimeoutError(RAW),SAFE,"",SAFE]
        self.assertTrue(self.p.step())
        self.assertFalse(self.notes())
        self.assertTrue(self.p.step())
        self.assertEqual(self.notes()[0]["text"],SAFE)
        self.assertFalse(self.p.step())
        self.now += 300
        self.p.step()
        self.assertEqual(len(self.notes()),1)
        self.now += 300
        self.p.step()
        self.assertEqual(len(self.notes()),2)
        self.assertNotIn("654321",str(self.notes())+str(self.db.load())+str(self.p.stats()))
        self.assertIsNone(self.wake())

    def test_repair_rolls_back_if_grant_lost_before_commit(self):
        self.missing()
        self.bound.reset_mock()
        self.bound.side_effect = [True,True,False]
        self.p.step()
        self.assertEqual(self.bound.call_count,3)
        self.assertFalse(self.notes())
        self.assertFalse(self.tray.query("alerts",{})["items"])

    def test_expired_context_leaves_no_stranded_retry(self):
        ref = self.queue()
        self.p.step()
        page = self.ask(self.wake())
        for i in (8,9,10):
            self.client.rows.append(message(i,text="context",sent_at_unix_ms=(NOW-30-i)*1000))
        self.tools.reader.router = Mock()
        self.tools.reader.router.call.return_value = dict(items=self.client.rows)
        self.ask(page["ticket"],"context",ref=ref)
        self.model.side_effect = TimeoutError(RAW)
        for _ in range(3):
            self.assertTrue(self.p.step())
        self.assertEqual(len(self.p.retry),3)
        before = self.db.load()
        self.now += 300
        self.assertFalse(self.p.step())
        self.assertFalse(self.p.requests)
        self.assertFalse(self.p.retry)
        self.assertEqual(self.db.load(),before)
        self.assertEqual(self.p.stats()["privacy_retired"],3)
        self.assertEqual(self.p.stats()["privacy_fail_model"],3)

    def test_expired_evidence_preserves_same_live_job_backoff(self):
        ref = self.queue()
        row = self.d.state["rows"][ref]
        self.p.request(ref,row)
        self.model.side_effect = TimeoutError(RAW)
        self.now += 299
        self.assertTrue(self.p.step())
        self.now += 1
        self.assertFalse(self.p.step())
        self.assertNotIn(ref,self.p.requests)
        self.assertIn(ref,self.p.retry)
        self.assertEqual(self.p.stats()["privacy_retry_waiting"],1)
        self.model.side_effect = None
        self.now += 3
        self.assertTrue(self.p.step())
        self.assertFalse(self.p.retry)
        self.assertTrue(self.p.ready(ref,row))
        self.assertFalse(row.get("reviewed"))

    def test_reviewed_evidence_retry_expires_without_resetting_decision(self):
        ref = self.queue()
        self.p.step()
        self.finish(self.ask(self.wake()))
        row = self.d.state["rows"][ref]
        self.assertTrue(row["reviewed"])
        self.p.cache.clear()
        self.p.request(ref,row)
        self.model.side_effect = TimeoutError(RAW)
        self.assertTrue(self.p.step())
        self.assertEqual(self.p.stats()["privacy_retry_context"],1)
        self.now += 300
        self.assertFalse(self.p.step())
        self.assertFalse(self.p.retry)
        self.assertTrue(row["reviewed"])

    def test_changed_generation_and_evicted_record_cannot_hold_back_new_work(self):
        ref = self.queue()
        other = self.queue(2)
        self.model.side_effect = TimeoutError(RAW)
        for _ in range(2):
            self.assertTrue(self.p.step())
        rows = self.d.state["rows"]
        del rows[other]
        rows[ref]["seq"] += 3
        self.model.side_effect = None
        self.assertTrue(self.p.step())
        self.assertTrue(self.p.ready(ref,rows[ref]))
        self.assertFalse(self.p.retry)

    def test_error_phases_are_anonymous_and_do_not_approve_failed_records(self):
        ref = self.queue()
        with patch.object(self.p,"_locate",side_effect=ValueError(RAW)):
            self.assertTrue(self.p.step())
        self.now += 4
        self.model.side_effect = TimeoutError(RAW)
        self.p.step()
        self.model.side_effect = None
        self.now += 8
        original = self.p._locate
        def changed(*args):
            found = list(original(*args))
            if self.model.call_count>1:
                found[1] = "changed"
            return tuple(found)
        with patch.object(self.p,"_locate",side_effect=changed):
            self.p.step()
        self.now += 16
        with patch.object(self.p,"_digest",side_effect=OSError(RAW)):
            self.p.step()
        status = resident.snapshot(self.conn,self.now)
        for phase in ("source","model","verify","store"):
            self.assertEqual(status["privacy_fail_"+phase],1)
        self.assertEqual(status["privacy_errors"],4)
        self.assertEqual(status["privacy_retry_waiting"],1)
        self.assertFalse(status["privacy_retry_context"])
        self.assertFalse(self.d.state["rows"][ref].get("reviewed"))
        self.assertFalse(self.p.cache)
        self.assertFalse(self.notes())
        for secret in (RAW,ref):
            self.assertNotIn(secret,str(status))

    def test_retry_delay_and_cache_limits(self):
        self.queue()
        self.model.side_effect = OSError(RAW)
        for delay in (4,8,16,32,64,128,256,300,300):
            self.assertTrue(self.p.step())
            self.now += delay-1
            self.assertFalse(self.p.step())
            self.now += 1
        self.model.side_effect = None
        self.assertTrue(self.p.step())
        self.assertFalse(self.p.retry)
        self.p.PREFILL,self.p.CACHE = 3,4
        for i in range(2,8):
            self.queue(i,room="busy")
        self.assertTrue(self.p.step())
        self.assertTrue(self.p.step())
        self.assertFalse(self.p.step())
        self.finish(self.ask(self.wake()))
        self.assertTrue(self.p.step())
        self.assertTrue(self.p.step())
        self.assertLessEqual(len(self.p.cache),4)

    def test_tray_withdrawal_prevents_late_resurrection(self):
        self.queue()
        self.tray.ingest(event(1,event="message.revoke"))
        self.assertTrue(self.p.step())
        self.assertFalse(self.notes())
        self.assertIsNone(self.wake())

    def test_production_worker_lifecycle_without_hardware(self):
        self.model.side_effect = lambda s:s if s=="明天正常开会。" else SAFE
        folder = self.root/self.config["account"][:24]
        folder.mkdir()
        store = {"device.dpapi":Memory(self.record),"policy.dpapi":Memory(self.config),
                 "personal.dpapi":SimpleNamespace(path=self.root/"personal.dpapi")}
        scope = Mock(return_value=True)
        scope.check.return_value = True
        self.client.rows = [message(1,text=RAW),message(2,text=RAW)]
        async def exercise(conn,*args):
            self.assertEqual(conn.desk.group_window,(60,180))
            conn.feed.live = True
            conn.tools.online.set()
            self.addCleanup(conn.close)
            for i in (1,2):
                conn.desk.ingest(event(i))
            for _ in range(100):
                await asyncio.sleep(.03)
                if resident.snapshot(conn,NOW)["privacy_processed"]==2:
                    break
            self.assertEqual(resident.snapshot(conn,NOW)["privacy_processed"],2)
            self.assertTrue(conn.privacy_worker.is_alive())
            self.thread = conn.privacy_worker
        with patch.object(resident,"PRIVATE",self.root),patch.object(resident,"check_account"), \
                patch.object(resident,"make",partial(resident.make,clock=lambda:self.now)), \
                patch.object(resident,"load_source",return_value=(self.client,self.bot)), \
                patch.object(resident,"Scope",return_value=scope), \
                patch.object(resident,"Sealed",side_effect=lambda p,**kw:store.get(p.name,Memory())), \
                patch.object(resident,"supervise",side_effect=exercise), \
                patch.dict(sys.modules,{"v14_magpie":SimpleNamespace(BridgeAgent=self.factory)}):
            asyncio.run(resident.worker(self.root,Memory()))
        self.factory.assert_called_once_with()
        self.model.close.assert_called_once_with()
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(Digest(folder/"digest.db").query("recent",{})["count"],2)

    def test_warmup_is_separate_from_actual_traffic(self):
        self.model.return_value = "明天正常{{WORD_1}}。"
        self.model.magpie_online = True
        before = self.db.load()
        self.p._warm()
        self.assertTrue(self.p.stats()["magpie_online"])
        self.assertFalse(self.p.stats()["privacy_processed"])
        self.assertFalse(self.p.stats()["privacy_ready"])
        self.assertEqual(before,self.db.load())
        self.assertIsNone(self.wake())
        self.model.magpie_online = False
        self.assertFalse(self.p.stats()["magpie_online"])

    def test_bad_warmup_fails_closed_and_allows_real_retry(self):
        self.model.return_value = ""
        self.p._warm()
        self.model.return_value = SAFE
        self.model.close.assert_called_once_with()
        self.assertIsNone(self.p.model)
        self.assertFalse(self.p.stats()["magpie_online"])
        self.queue()
        self.assertFalse(self.p.step())
        self.now+=16
        self.assertTrue(self.p.step())
        self.assertIsNotNone(self.wake())
