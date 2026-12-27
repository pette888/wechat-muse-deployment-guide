"""Offline analysis handoff. No SDK, device credentials, personal messages or models."""
import asyncio
import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from release_policy import key
from test_release6 import Memory
from test_v13 import ACK, NOW, ROOM, TARGET, event
import test_v14_pipeline as fixture
from v13_resident import make, recover_review, restore_review_channel, snapshot, unread_batch
from v13_review import TTL
from v14_pipeline import Pipeline
from v14_review_recovery import prepare, history_clear, inspection_code


class AnalysisHandoff(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.TestPrivacyWorker()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.route = Memory(dict(session=TARGET,**{k:f.config[k] for k in ("owner","account","bot")}))
        self.ref = f.queue()
        self.assertTrue(f.p.step())
        self.proof = key(f.d.state["salt"],f.p.cache[self.ref][1])
        self.original = f.d.destination()
        self.old = self.miss()
        f.now += TTL+1
        self.restart()
        self.plan = self.approval()

    def miss(self):
        f = self.f
        sdk = SimpleNamespace(send_chat=AsyncMock(return_value=None))
        asyncio.run(f.tools.dispatch(sdk,f.d,f.record["session"],lambda:True))
        self.assertIsNone(f.d.lease)
        sdk.send_chat.assert_awaited_once()
        message = sdk.send_chat.await_args.args[0]
        self.assertNotIn("654321",message)
        return json.loads(message[message.index("{"):])["ticket"]

    def restart(self,with_route=True):
        f = self.f
        f.conn.close()
        f.conn = make(f.client,f.bot,f.config,f.record,f.db,lambda:True,lambda:f.now)
        self.addCleanup(f.conn.close)
        f.d,f.feed,f.tools = f.conn.desk,f.conn.feed,f.conn.tools
        f.d.scheduled = True
        if with_route:
            f.tools.enable_personal(self.route,f.config)
        self.row = f.d.state["rows"][self.ref]

    def approval(self):
        f = self.f
        item = dict(row=key(self.row),source=self.proof,batch=unread_batch(f.d.state,self.row))
        return dict(binding=f.d.binding,grant=key(f.config),channel=key(f.d.destination()),
                    route=key(self.route.load()),time=f.now,items={self.ref:item})

    def activate(self):
        f = self.f
        f.feed.live = True
        f.tools.online.set()
        f.p = f.d.pipeline = Pipeline(f.feed,f.config,f.path,f.bound,factory=f.factory,timer=lambda:f.now)
        self.addCleanup(f.p.reader.media.close)

    def restore(self):
        return restore_review_channel(self.f.conn,self.plan)

    def test_recovery_is_explicit(self):
        f = self.f
        self.assertFalse(restore_review_channel(f.conn))
        recover_review(f.d)
        self.activate()
        self.assertFalse(f.p.step())
        self.assertIsNone(f.wake())
        self.assertEqual(self.row["delivery"],"unknown")
        self.assertEqual(snapshot(f.conn,f.now)["wake_pending"],1)

    def test_exact_restore_rotates_only_analysis_and_invalidates_stale_ticket(self):
        f = self.f
        old = f.db.load()
        self.assertTrue(self.restore())
        sid = f.d.destination()
        self.assertNotIn(sid,(self.original,TARGET))
        self.assertEqual(f.d.options["target"],self.original)
        self.assertEqual(f.tools.personal.sid,TARGET)
        self.assertFalse(f.d.can_change())
        self.assertFalse(self.restore())
        for k in ("binding","seq","unknown","receipts","salt","sent","cursor"):
            self.assertEqual(old[k],f.d.state[k])
        self.restart()
        self.assertFalse(self.restore())
        self.assertEqual(sid,f.d.destination())
        self.activate()
        self.assertTrue(f.p.step())
        sdk = SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(f.tools.dispatch(sdk,f.d,self.original,lambda:True))
        self.assertEqual(sdk.send_chat.await_args.kwargs["session_id"],sid)
        msg = sdk.send_chat.await_args.args[0]
        meta = json.loads(msg[msg.index("{"):])
        self.assertTrue(meta["continued"])
        self.assertNotEqual(meta["ticket"],self.old)
        f.d.lease["pairing_valid"] = lambda:True
        self.assertFalse(f.tools.invoke("alpha.review",dict(action="next",ticket=self.old))["ok"])
        f.finish(f.ask(meta["ticket"]))
        self.assertTrue(self.row["reviewed"])
        self.assertEqual(self.row["attempts"],2)
        self.assertNotIn("rechecking_wake",self.row)
        self.assertFalse(f.tray.query("alerts",{})["incomplete"])
        self.assertEqual(f.tray.query("alerts",{})["count"],0)
        self.assertEqual(f.tray.query("daily",{})["total"],1)
        self.assertFalse(f.tray.query("daily",{})["incomplete"])
        self.assertEqual(f.d.state["unknown"],1)
        self.assertEqual(snapshot(f.conn,f.now)["wake_pending"],0)
        self.assertFalse(f.tools.personal.queue)
        f.queue(2)
        self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()))
        self.assertEqual(f.tray.query("daily",{})["total"],2)

    def test_legacy_receipt_same_second_is_never_guessed(self):
        f = self.f
        self.row.pop("wake_batch")
        self.plan = self.approval()
        self.assertTrue(self.plan["items"][self.ref]["batch"])
        f.d.state["receipts"].append(dict(time=self.row["attempted"],batch="other",ack=None))
        self.assertFalse(self.restore())

    def test_new_receipt_retains_exact_batch(self):
        f = self.f
        f.d.state["receipts"].append(dict(time=self.row["attempted"],batch="other",ack=None))
        self.assertTrue(self.restore())

    def test_legacy_journal_works(self):
        self.row.pop("wake_batch")
        self.plan = self.approval()
        self.assertTrue(self.restore())

    def test_consumed_wake_does_not_follow_the_next_restart(self):
        f = self.f
        self.assertTrue(self.restore())
        new = f.d.destination()
        self.activate()
        f.p.step()
        self.miss()
        f.now += TTL+1
        self.restart()
        self.assertFalse(self.restore())
        self.assertEqual(new,f.d.destination())
        self.plan = self.approval()
        self.assertFalse(self.restore())
        recover_review(f.d)
        self.assertEqual(self.row["delivery"],"unknown")
        self.assertEqual(self.row["attempts"],2)
        self.assertTrue(f.tray.query("daily",{})["incomplete"])

    def test_acknowledged_but_unfinished_does_not_loop(self):
        f = self.f
        self.assertTrue(self.restore())
        self.activate()
        f.p.step()
        self.assertTrue(f.wake())
        f.now += TTL+1
        recover_review(f.d)
        self.assertIsNone(f.wake())
        self.assertEqual(self.row["delivery"],"ack")
        self.assertTrue(f.tray.query("daily",{})["incomplete"])

    def test_global_unknown_counter_is_not_a_permanent_daily_gap(self):
        f = self.f
        yesterday = (datetime.fromtimestamp(NOW).date()-timedelta(days=1)).isoformat()
        self.assertFalse(f.tray.query("daily",{"date":yesterday})["incomplete"])
        self.assertTrue(f.tray.query("daily",{})["incomplete"])
        self.assertTrue(f.tray.query("alerts",{})["incomplete"])
        self.assertTrue(self.restore())
        self.assertTrue(f.tray.query("daily",{})["incomplete"])
        self.assertTrue(f.tray.query("alerts",{})["incomplete"])

    def test_bad_or_expired_approval_is_inert(self):
        f = self.f
        for field,bad in (("time",f.now-TTL),("time",f.now+1),("time",True),
                          ("grant","wrong"),("channel","wrong"),("binding","wrong"),
                          ("route","wrong"),("session",TARGET),("items",{}),("items",None)):
            with self.subTest(field=field):
                self.assertFalse(restore_review_channel(f.conn,{**self.plan,field:bad}))
                self.assertEqual(f.d.destination(),self.original)
        for k,bad in (("batch",None),("batch","other"),("source","g"*64),("row","different")):
            plan = deepcopy(self.plan)
            plan["items"][self.ref][k] = bad
            self.assertFalse(restore_review_channel(f.conn,plan))
        self.assertEqual(self.row["delivery"],"unknown")

    def test_recent_row_or_changed_receipt_refused(self):
        f = self.f
        f.now -= 2
        self.plan = self.approval()
        self.assertFalse(self.restore())
        f.now += 2
        f.d.state["receipts"][-1]["ack"] = "ok"
        self.assertFalse(self.restore())

    def test_never_reopens_delivery_or_recheck(self):
        old = self.row.copy()
        for delta in (dict(notice={"state":"muse_ack"}),dict(notice={"state":"unknown"}),
                      dict(notice={"state":"claimed"}),dict(notice={"state":"fallback"}),
                      dict(candidate=True),dict(reviewed=True),dict(checked=0),dict(through=0),
                      dict(excerpt_id=1),dict(delivery="ack"),dict(op="message.revoke"),
                      dict(attempts=2),dict(raw="different"),dict(ts=0)):
            with self.subTest(delta=delta):
                self.row.clear()
                self.row.update(old,**delta)
                self.plan = self.approval()
                self.assertFalse(self.restore())

    def test_recall_stops_whole_request(self):
        f = self.f
        self.assertTrue(f.d.ingest(event(1,event="message.revoke")))
        self.assertFalse(self.restore())
        self.assertEqual(f.d.destination(),self.original)
        self.assertEqual(f.d.state["rows"][self.ref]["op"],"message.revoke")

    def test_missing_or_changed_route(self):
        self.restart(with_route=False)
        self.assertFalse(self.restore())
        self.restart()
        self.route.value["owner"] = "different"
        self.assertFalse(self.restore())

    def test_reject_receiver_collision_and_busy_source(self):
        f = self.f
        with patch("v13_resident.uuid.uuid4",return_value=TARGET):
            with self.assertRaises(ValueError):
                self.restore()
        self.assertEqual(self.row["delivery"],"unknown")
        f.feed.live = True
        with self.assertRaises(ValueError):
            self.restore()

    def test_pending_gap_and_revoked_permission(self):
        f = self.f
        f.d.state["gaps"].append(key(ROOM))
        self.assertFalse(self.restore())
        f.d.state["gaps"].clear()
        f.feed.verify = Mock(return_value=False)
        from alpha_client import AlphaError
        with self.assertRaises(AlphaError):
            self.restore()
        self.assertEqual(self.row["delivery"],"unknown")

    def test_mismatched_original_never_reaches_the_model(self):
        f = self.f
        self.assertTrue(self.restore())
        self.activate()
        f.model.reset_mock()
        f.client.rows[0]["text"] = "changed"
        self.assertTrue(f.p.step())
        self.assertEqual(f.p.errors,1)
        f.model.assert_not_called()
        self.assertIsNone(f.wake())
        self.assertFalse(f.tray.query("daily",{})["count"])

    def test_late_withdrawal_cancels_recovery(self):
        f = self.f
        self.assertTrue(self.restore())
        self.activate()
        self.assertTrue(f.p.step())
        self.assertTrue(f.d.ingest(event(1,event="message.revoke")))
        page = f.ask(f.wake())
        self.assertEqual(page["items"][0]["event"],"message.revoke")
        f.finish(page)
        self.assertFalse(f.tray.query("daily",{})["count"])

    def test_one_bad_item_is_atomic(self):
        f = self.f
        self.plan["items"]["missing"] = self.plan["items"][self.ref].copy()
        self.assertFalse(self.restore())
        self.assertEqual(f.d.destination(),self.original)
        self.assertEqual(self.row["delivery"],"unknown")

    def test_inspection_only_reads_verified_sources(self):
        f = self.f
        before = f.db.load()
        plan = prepare(f.conn,f.path,f.ledger.load())
        self.assertEqual(plan,self.plan)
        self.assertEqual(before,f.db.load())
        self.assertNotIn(fixture.RAW,str(plan))
        self.assertNotIn(fixture.SAFE,str(plan))
        self.assertEqual(inspection_code(plan),inspection_code(dict(plan,time=0)))
        f.client.rows[0]["text"] = "modified"
        new = prepare(f.conn,f.path,f.ledger.load())
        self.assertNotEqual(inspection_code(plan),inspection_code(new))

    def test_inspection_rejects_previously_issued_or_unbound(self):
        f = self.f
        ledger = f.ledger.load()
        ledger["issued"][key(ROOM,"1",NOW)] = [1,NOW]
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,ledger)
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,dict(f.ledger.load(),account="other"))

    def test_inspection_rejects_missing_withdrawn_or_historical_note(self):
        f = self.f
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,dict(f.ledger.load(),base=1))
        with f.tray._db() as db:
            db.execute("INSERT INTO withdrawn VALUES (?,?)",("1",NOW+3600))
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,f.ledger.load())
        with f.tray._db() as db:
            db.execute("DELETE FROM withdrawn")
            db.execute("DELETE FROM notes")
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,f.ledger.load())

    def test_history_absence_requires_target_and_known_predecessor(self):
        last = self.f.d.state["receipts"][-1]
        receipts = [dict(time=NOW-1,batch="seen-before",ack=key("fixture")[:24]),last]
        content = 'alpha.review {"ticket":"fixture-ticket","batch":"seen-before"}'
        prior = dict(message_id="fixture",role="user",
                     payload=dict(message_id="fixture",role="user",session_id=self.original,content=content))
        page = {"ok":True,"status":200,"response":{"chat_events":[prior]}}
        def clear(result):
            history_clear(result,self.original,receipts,{key(last)})
        clear(page)
        for body in (dict(chat_events=[]),dict(chat_events=[{"text":"seen-before"}]),
                     dict(session_id=TARGET,**page["response"]),
                     dict(chat_events=[dict(session_id=self.original,text="unrelated")]),
                     dict(chat_events=[dict(session_id=TARGET,text="seen-before")]),
                     dict(chat_events=[dict(session_id=self.original,text="seen-before "+last["batch"])]),
                     dict(chat_events=[dict(session_id=self.original,text="seen-before",payload=dict(sessionId=TARGET))])):
            with self.assertRaises(ValueError):
                clear(dict(page,response=body))
        with self.assertRaises(ValueError):
            clear(dict(page,status=409))
        for bad in (dict(prior,role="assistant"),dict(prior,message_id="another"),
                    dict(prior,payload=dict(prior["payload"],content="seen-before"))):
            with self.assertRaises(ValueError):
                clear(dict(page,response=dict(chat_events=[bad])))
        with self.assertRaises(ValueError):
            clear(dict(page,response=dict(chat_events=[prior,dict(session_id=self.original,text=last["batch"])])))
        receipts.append(dict(time=NOW+2,batch="another",ack="received"))
        clear(page)

    def test_after_restart_recall_without_cache_suppresses_stale_original(self):
        f = self.f
        self.assertTrue(self.restore())
        self.restart()
        self.assertFalse(self.restore())
        self.activate()
        f.client.rows[0].update(source_type=10000,text='"虚构称呼" 撤回了一条消息')
        self.assertFalse(f.p.cache)
        f.feed.repair()
        self.assertEqual(f.db.load()["rows"][self.ref]["op"],"message.revoke")
        f.p.step()
        self.assertFalse(f.notes())
        self.assertEqual(f.ask(f.wake())["items"][0]["event"],"message.revoke")

    def test_replaced_record_cannot_be_approved_as_original(self):
        f = self.f
        f.client.rows[0].update(source_type=10000,text='"虚构称呼" 撤回了一条消息')
        with self.assertRaises(ValueError):
            prepare(f.conn,f.path,f.ledger.load())

    def test_rejection_diagnostics_do_not_grant_retransmission(self):
        f = self.f
        self.assertTrue(self.restore())
        self.activate()
        self.assertTrue(f.p.step())
        async def reject(*args,**kwargs):
            f.d.last_wake_http = 409
            f.d.wake_rejected = True
            return None
        sdk = SimpleNamespace(send_chat=reject)
        asyncio.run(f.tools.dispatch(sdk,f.d,self.original,lambda:True))
        receipt = f.db.load()["receipts"][-1]
        self.assertEqual(receipt["http"],409)
        self.assertIs(receipt["rejected"],True)
        self.assertIsNone(receipt["ack"])
        f.now += TTL+1
        recover_review(f.d)
        self.assertIsNone(f.wake())
