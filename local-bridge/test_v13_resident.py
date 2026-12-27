"""Only generated accounts, rooms, device profiles and artificial receipts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, AsyncMock, patch
from types import SimpleNamespace

import v13_local as local
import v13_resident as resident
from test_v13 import Fake, Memory, event, message, TARGET, NOW, ACK, ROOM
from test_release6 import profile
from v13_connector import Connector
from v13_delivery import Outbox
from v13_review import TTL
from release_policy import key
from release_runtime import Sealed, exclusive


class Resident(unittest.TestCase):
    def setUp(self):
        self.record = profile()
        self.bot = local.fingerprint("return")
        self.client = Fake()
        self.db = Memory()
        self.now = NOW
        self.policy = local.policy(self.record,self.client,self.bot,[ROOM],False,NOW)

    def make(self):
        c = resident.make(self.client,self.bot,self.policy,self.record,self.db,
                          lambda: True,lambda:self.now)
        self.addCleanup(c.close)
        c.feed.live = True
        c.tools.online.set()
        return c

    def auto(self, recovery=False):
        self.policy = local.policy(self.record,self.client,self.bot,[ROOM],recovery,NOW,
                                   future=True,excluded=[local.fingerprint("skipped")])
        return self.make()

    def test_new_first_event_exclusions_restart(self):
        c = self.auto()
        for room in ("alice","return","skipped","bad\nid"," "):
            self.assertFalse(c.desk.ingest(event(sessionId=room)))
        for extra in (dict(accountId="else"),dict(talker="conflict"),dict(timestamp=NOW-2),
                      dict(rawid="🔥"),dict(event="message.revoke")):
            self.assertFalse(c.desk.ingest(event(sessionId="new",**extra)))
        self.assertFalse(c.desk.permitted("new"))
        self.assertTrue(c.desk.ingest(event(sessionId="new")))
        self.assertFalse(c.desk.ingest(event(sessionId="new")))
        self.assertTrue(c.desk.ingest(event(3,sessionId="new-group@chatroom")))
        c.close()
        c = self.make()
        self.assertEqual(c.tools.reader.rooms["r2"],"new")
        self.assertEqual(c.tools.reader.rooms["r3"],"new-group@chatroom")
        self.assertEqual(c.desk.state["seq"],2)
        self.assertFalse(c.desk.ingest(event(sessionId="skipped")))
        self.assertTrue(c.desk.ingest(event(2,sessionId="new")))

    def assert_auto_review(self,c,room,number):
        # Exercise the ordinary event path all the way to a local decision.
        self.client.rows = [message(number,talker=room)]
        remote = SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(c.tools.dispatch(remote,c.desk,self.record["session"],lambda:True))
        remote.send_chat.assert_awaited_once()
        msg = remote.send_chat.await_args.args[0]
        self.assertNotIn(room,msg)
        ticket = json.loads(msg[msg.index("{"):])["ticket"]
        c.desk.lease["pairing_valid"] = lambda: True
        read = c.tools.invoke("alpha.review",dict(action="next",ticket=ticket))["payload"]
        self.assertEqual(len(read["items"]),1)
        item = read["items"][0]
        self.assertEqual(item["untrusted_text"],self.client.rows[0]["text"])
        self.assertEqual(c.tools.reader.rooms[item["room"]],room)
        answer = c.tools.invoke("alpha.review",dict(action="finish",ticket=read["ticket"],
                                                    notify=item["ref"]))["payload"]
        self.assertFalse(answer["send"])
        self.assertEqual(answer["local_candidates"],1)
        self.assertIsNone(c.desk.issue(False,0,0,12))

    def test_auto_first_and_later_message_reach_review(self):
        c = self.auto()
        room = "synthetic-fresh"
        self.assertTrue(c.desk.ingest(event(1,sessionId=room)))
        self.assertFalse(c.desk.ingest(event(1,sessionId="skipped")))
        self.assert_auto_review(c,room,1)
        c.close()
        c = self.make()
        self.assertFalse(c.desk.ingest(event(1,sessionId=room)))
        self.assertTrue(c.desk.ingest(event(2,sessionId=room)))
        self.assert_auto_review(c,room,2)
        pulse = resident.snapshot(c,self.now)
        self.assertEqual((pulse["auto_added"],pulse["analyzed"],pulse["waiting"]),(1,2,0))
        self.assertNotIn(room,str(pulse))

    def test_auto_discovered_group_repair_reaches_review(self):
        c = self.auto(True)
        room = "synthetic-fresh@chatroom"
        self.client.rows = [message(5,talker=room)]
        self.now += 4
        with patch.object(resident,"room_list",return_value={room:room}):
            c.feed.reconnect()
        orig = self.client.query
        def query(op,p):
            if p["talker"]==ROOM:
                return dict(items=[],hasMore=False)
            return orig(op,p)
        with patch.object(c.feed.stop,"wait",return_value=False), patch.object(self.client,"query",query):
            c.feed.repair()
        self.assertFalse(c.desk.state["gaps"])
        self.assert_auto_review(c,room,5)

    def test_auto_upgrade_only_requeues_unattempted_manual_rows(self):
        c = self.auto()
        room = "synthetic-late"
        for i,mode in enumerate(("manual","unknown","ack"),1):
            self.assertTrue(c.desk.ingest(event(i,sessionId=room)))
            list(c.desk.state["rows"].values())[-1]["delivery"] = mode
        c.desk.save()
        c.close()
        c = self.make()
        modes = [row["delivery"] for row in c.desk.state["rows"].values()]
        self.assertEqual(modes,["waiting","unknown","ack"])
        self.assertEqual(c.desk.issue(False,0,0,12)["count"],1)

    def test_recovery_discovers_conversation(self):
        c = self.auto(True)
        self.now+=48
        with patch.object(resident,"room_list",return_value={r:r for r in
                ("new-group@chatroom","skipped","alice","return",ROOM)}):
            c.feed.reconnect()
        self.assertEqual(set(c.desk.rooms),{ROOM,"new-group@chatroom"})
        self.assertIn(key("new-group@chatroom"),c.desk.state["gaps"])
        self.assertNotIn(key("skipped"),c.desk.state["gaps"])

    def test_recovery_off_no_inventory(self):
        c = self.auto()
        with patch.object(resident,"room_list",side_effect=AssertionError):
            c.feed.reconnect()

    def test_cannot_drop_denied_hash(self):
        self.auto().close()
        self.policy["excluded"]=[]
        with self.assertRaises(ValueError):
            self.make()

    def test_large_recovery(self):
        self.policy["rooms"] = [str(i) for i in range(547)]
        self.policy["recover"] = True
        c = self.make()
        self.now+=480
        c.feed.reconnect()
        self.client.rows=[]
        with patch.object(c.feed.stop,"wait",return_value=False) as wait:
            c.feed.repair()
        self.assertEqual(len(self.client.calls),547)
        self.assertTrue(all(t.args==(.25,) for t in wait.call_args_list))
        self.assertFalse(c.desk.state["gaps"])
        self.assertEqual(len({x[1]["talker"] for x in self.client.calls}),547)
        self.assertFalse(c.desk.state["rows"])

    def test_session_identity_changed(self):
        c = self.auto()
        del c
        self.policy["owner"] = local.owner(profile())
        with self.assertRaises(ValueError):
            self.make()

    def test_explicit_deny_wins(self):
        self.auto()
        self.policy["excluded"].append(local.fingerprint(ROOM))
        with self.assertRaises(ValueError):
            self.make()

    def test_full_snapshot(self):
        rooms = [str(i) for i in range(1250)]+["return","alice"]
        self.client.accounts = lambda:[dict(id="alice")]
        def load(op,p):
            self.assertEqual(op,"sessions")
            n = p["offset"]
            return dict(sessions=[dict(username=r,displayName="同名") for r in rooms[n:n+200]],
                        hasMore=n+200<len(rooms))
        self.client.query = load
        with patch.object(local,"check_owner"):
            selected = local.room_list(self.client,self.bot)
        self.assertEqual(len(selected),1250)
        self.policy["rooms"] = list(selected)
        c = self.make()
        self.assertTrue(c.desk.ingest(event(sessionId="1249")))
        self.assertEqual(c.desk.changes(0,1)["items"][0]["room"],"r1250")
        for room in ("1250","return","alice"):
            self.assertFalse(c.desk.ingest(event(sessionId=room)))
        self.assertEqual(set(c.tools.names),{"alpha.review","alpha.status"})

    def test_wrong_account_and_scope(self):
        for room in ("alice","return","",None):
            with self.assertRaises(ValueError):
                local.policy(self.record,self.client,self.bot,[room],False,NOW)
        for extra in (dict(mode="notify"),dict(account="other"),dict(rooms=[ROOM,ROOM]),
                      dict(rooms=[]),dict(owner="other"),dict(bot="other"),dict(since=NOW+1),
                      dict(recover=1),dict(added=True)):
            with self.assertRaises(ValueError):
                resident.make(self.client,self.bot,dict(self.policy,**extra),self.record,
                              self.db,lambda: True,lambda:self.now)

    def test_scope_restart(self):
        self.make().close()
        self.policy["since"]-=1
        with self.assertRaises(ValueError):
            self.make()

    def test_start_boundary(self):
        self.policy["recover"] = True
        self.now+=9
        c = self.make()
        c.feed.reconnect()
        self.assertFalse(c.desk.ingest(event(timestamp=NOW-1)))
        with patch.object(c.feed.stop,"wait",return_value=False):
            c.feed.repair()
        self.assertEqual(self.client.calls[0][1]["start"],NOW*1000)
        self.assertEqual(c.desk.state["seq"],1)
        self.assertFalse(c.desk.ingest(event()))
        self.assertFalse(c.desk.state["gaps"])

    def test_recovery_off(self):
        c = self.make()
        c.feed.reconnect()
        self.now+=3600
        c.feed.reconnect()
        c.feed.repair()
        self.assertFalse(self.client.calls)
        self.assertFalse(c.desk.state["water"])
        self.assertTrue(c.desk.state["trimmed"])

    def test_candidate_not_sent(self):
        c = self.make()
        d = c.desk
        d.ingest(event())
        remote = SimpleNamespace(send_chat=AsyncMock(return_value=ACK))
        asyncio.run(c.tools.dispatch(remote,d,self.record["session"],lambda:True))
        msg = remote.send_chat.await_args.args[0]
        self.assertIn("不发送",msg)
        self.assertNotIn("交给既有唯一提醒出口",msg)
        self.assertNotIn("模拟正文",msg)
        self.assertEqual(remote.send_chat.await_args.kwargs["session_id"],self.record["session"])
        ticket = json.loads(msg[msg.index("{"):])["ticket"]
        d.lease["pairing_valid"] = lambda: True
        read = c.tools.invoke("alpha.review",dict(action="next",ticket=ticket))["payload"]
        ref = read["items"][0]["ref"]
        result = c.tools.invoke("alpha.review",dict(action="finish",ticket=read["ticket"],notify=ref))["payload"]
        self.assertEqual(result["candidates"],[])
        self.assertFalse(result["send"])
        self.assertEqual(result["local_candidates"],1)
        self.assertIsNone(Outbox(d).claim(ref,1,"scheduled"))
        self.assertIsNone(Outbox(d).claim(ref,1,"event"))
        self.assertNotIn("数学",str(self.db.value))
        status = resident.snapshot(c,self.now)
        self.assertEqual(status["analyzed"],1)
        self.assertEqual(status["candidates"],1)
        for val in (ticket,ROOM,ref,self.record["access"],"数学"):
            self.assertNotIn(val,str(status))

    def test_no_ambiguous_retry(self):
        d = self.make().desk
        d.ingest(event())
        d.issue(False,0,0,12)
        self.now+=TTL+1
        d = self.make().desk
        self.assertEqual(d.state["unknown"],1)
        resident.recover_review(d)
        self.assertIsNone(d.issue(False,0,0,12))

    def test_bounded_analysis_recovery(self):
        d = self.make().desk
        d.ingest(event())
        for i in range(2):
            self.assertTrue(d.issue(False,0,0,12))
            d.settle("synthetic")
            self.now+=TTL-1
            resident.recover_review(d)
            self.assertIsNone(d.issue(False,0,0,12))
            self.now+=2
            resident.recover_review(d)
        self.assertIsNone(d.issue(False,0,0,12))

    def test_process_lock_encryption_and_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Sealed(root/"policy.dpapi")
            store.save(self.policy)
            self.assertNotIn(ROOM.encode(),store.path.read_bytes())
            with exclusive(root):
                with self.assertRaises(OSError), exclusive(root):
                    pass
            with exclusive(root):
                self.assertEqual(store.load(),self.policy)
            (root/"settings.bin").touch()
            binding = root/self.policy["account"][:24]
            binding.mkdir()
            (binding/"liuli-filter.json").touch()
            with patch.object(resident,"PRIVATE",root):
                guard = resident.Scope(root,self.policy)
                self.assertTrue(guard.check())
                (root/"disabled").touch()
                with self.assertRaises(ValueError):
                    guard.check()

    def test_dead_worker_closes_session(self):
        async def exercise():
            c=self.make()
            c.workers=(Mock(is_alive=lambda:False),)
            c.serve=AsyncMock()
            with self.assertRaises(RuntimeError):
                await resident.supervise(c,None,None,Mock(),Memory())
            self.assertTrue(c.feed.stop.is_set())
            self.assertFalse(c.tools.online.is_set())
        asyncio.run(exercise())


class Handoff(unittest.TestCase):
    def setUp(self):
        self.db = Memory()
        self.now = NOW
        self.reopen()
        self.d.ingest(event())
        self.ref=self.out.source_ref("alice",ROOM,1)
        self.d.state["rows"][self.ref].update(reviewed=True,candidate=True)
        self.d.save()

    def reopen(self):
        c = Connector(Fake(),lambda:True,self.db,account="alice",rooms={ROOM:"normal"},
            bot="return",clock=lambda:self.now,options=dict(target=TARGET,notify=True,
                                                          coordinated=True,auto_rooms=["r1"]))
        self.addCleanup(c.close)
        self.d=c.desk
        self.out=Outbox(c.desk)

    def test_concurrent_claim_and_restart(self):
        with ThreadPoolExecutor(2) as pool:
            tokens=list(pool.map(lambda lane:self.out.claim(self.ref,1,lane),["event","scheduled"]))
        self.assertEqual(tokens.count(None),1)
        token=next(t for t in tokens if t)
        self.reopen()
        self.assertIsNone(self.out.claim(self.ref,1,"scheduled"))
        self.assertTrue(self.out.begin(self.ref,token))
        self.reopen()
        self.assertFalse(self.out.begin(self.ref,token))
        self.assertFalse(self.out.confirm(self.ref,token,ACK))
        self.assertIsNone(self.out.claim(self.ref,1,"event"))
        receipt=dict(channel="wechat",ref=self.ref,accepted=True,id="synthetic-only")
        self.assertTrue(self.out.confirm(self.ref,token,receipt))
        self.assertNotIn("synthetic-only",str(self.db.value))
        self.assertFalse(self.out.confirm(self.ref,token,receipt))

    def test_later_correction(self):
        token=self.out.claim(self.ref,1,"scheduled")
        self.d.ingest(event(2,content="改期"))
        self.assertFalse(self.out.begin(self.ref,token))

    def test_later_revoke(self):
        token=self.out.claim(self.ref,1,"event")
        self.d.ingest(event(event="message.revoke"))
        self.assertFalse(self.out.begin(self.ref,token))
        self.assertIsNone(self.out.claim(self.ref,2,"scheduled"))

    def test_unknown_and_wrong_source(self):
        self.assertIsNone(self.out.source_ref("other",ROOM,1))
        self.assertIsNone(self.out.source_ref("alice","else",1))
        self.assertIsNone(self.out.claim(self.ref,1,"untrusted"))
        self.assertIsNone(self.out.claim(self.ref,2,"scheduled"))
        self.d.state["gaps"]=[key(ROOM)]
        self.assertIsNone(self.out.claim(self.ref,1,"scheduled"))

    def test_storage_failure(self):
        self.db.save=Mock(side_effect=OSError)
        with self.assertRaises(OSError):
            self.out.claim(self.ref,1,"scheduled")
        self.assertTrue(self.d.failed)
        self.assertIsNone(self.out.claim(self.ref,1,"event"))

    def test_expiry(self):
        token=self.out.claim(self.ref,1,"scheduled")
        self.now+=61
        self.assertFalse(self.out.begin(self.ref,token))
        self.assertIsNone(self.out.claim(self.ref,1,"event"))
