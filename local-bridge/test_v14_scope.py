"""Pure V13 -> V14 expansion checks. No SDK, network or persisted account data."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from digest import Digest
from echo_filter import fingerprint
from release_policy import key
from test_release6 import Memory, profile
from test_v13 import Fake, ROOM, NOW, event, message
from test_v13_scheduled import ReviewFixture, ScopedFake
from v13_local import edited_policy, policy, verify
from v13_resident import make, snapshot
from v13_scheduled import ScheduledDigest, View
from v14_scope import attach_boundaries, base_policy, migrate_all, room_start


class ScopeExpansion(unittest.TestCase):
    def setUp(self):
        self.client = Fake()
        self.record = profile()
        self.bot = fingerprint("return")
        self.old = policy(self.record,self.client,self.bot,[ROOM,"old"],True,NOW-3600,
                          future=True,excluded=[fingerprint("skip"),fingerprint("hidden")])
        db = Memory()
        conn = make(self.client,self.bot,self.old,self.record,db,lambda:True,lambda:NOW)
        self.addCleanup(conn.close)
        d = conn.desk
        d.ingest(event(42,timestamp=NOW-100))
        d.ingest(event(43,timestamp=NOW-99,sessionId="auto"))
        d.ingest(event(44,timestamp=NOW-98,sessionId="old"))
        first,second,_ = d.state["rows"].values()
        first.update(reviewed=True,candidate=True,delivery="ack",
                     notice=dict(state="muse_ack",receipt=key("ack")))
        second.update(delivery="unknown")
        d.state.update(cursor=NOW-120,unknown=1,
                       receipts=[dict(batch="x",ack=key("ack"),time=NOW-1)],
                       review_floors={"r3":1},sent={key("done")[:32]:NOW+86400},
                       water={key(ROOM):NOW-600},pages={key(ROOM):[NOW-150,50]},
                       gaps=[key(ROOM)])
        d.save()
        self.state = db.load()
        self.rooms = ["return","skip","new","old","auto",ROOM,"alice","skip"]
        self.cutover = NOW+10

    def migrate(self,conf=None,state=None,inventory=None,**kwargs):
        args = dict(client=self.client,record=self.record,bot=self.bot)
        args.update(kwargs)
        return migrate_all(self.old if conf is None else conf,
                           self.state if state is None else state,
                           self.rooms if inventory is None else inventory,
                           self.cutover,**args)

    def test_old_indices_and_new_room_order(self):
        before = deepcopy((self.old,self.state))
        p,s = self.migrate()
        self.assertEqual((self.old,self.state),before)
        self.assertEqual(p["rooms"],self.old["rooms"])
        self.assertEqual(p["since"],self.old["since"])
        self.assertTrue(p["future"] and p["recover"])
        self.assertEqual(p["excluded"],[])
        self.assertEqual(s["new_rooms"],["auto","skip","new"])
        self.assertEqual(s["gaps"],[key(ROOM),key("skip")])
        self.assertEqual(s["water"],{key(ROOM):NOW-600,key("skip"):self.cutover})
        self.assertNotEqual(s["binding"],self.state["binding"])
        for k,v in self.state.items():
            if k not in ("binding","new_rooms","gaps","water"):
                self.assertEqual(s[k],v,k)
        first = next(iter(s["rows"].values()))
        first["notice"]["state"] = "changed"
        self.assertEqual((self.old,self.state),before)
        self.assertFalse(self.client.calls)

    def test_changed_grant_preserves_existing_aliases_and_release_times(self):
        p,s = self.migrate()
        verify(base_policy(p),self.record,self.client,self.bot)
        self.assertNotEqual(key(p),key(self.old))
        self.assertNotEqual(key(p)[:24],key(self.old)[:24])
        for room in ("skip","hidden"):
            self.assertEqual(room_start(p,room),self.cutover)
            self.assertEqual(room_start(p,room,context=True),self.cutover)
        for room in ("old",ROOM,"auto","new"):
            self.assertEqual(room_start(p,room),self.old["since"])
            self.assertEqual(room_start(p,room,context=True),0)
        self.assertFalse(set(("skip","hidden")) & set(p["room_since"]))
        self.cutover += 900
        self.assertEqual(self.migrate(p,s),(p,s))

    def test_real_binding_and_round_trip(self):
        p,s = self.migrate()
        p,s = json.loads(json.dumps([p,s]))
        # Reuse the actual V13 journal constructor with the full grant digest.
        from v13_review import ReviewJournal
        d = ReviewJournal(self.client.account,dict.fromkeys(p["rooms"],"normal"),
            "excluded:"+self.bot,Memory(s),lambda:self.cutover,
            options=dict(analysis_only=True,since=p["since"],notify=True,
                         target=self.record["session"],auto_rooms=["r1","r2"],
                         review_trust="muse",recover=p["recover"],grant=key(p)))
        self.assertEqual(d.binding,s["binding"])
        attach_boundaries(d,p)
        self.assertEqual(room_start(d.options,"skip"),self.cutover)
        changed = deepcopy(p)
        changed["room_since"][fingerprint("skip")] -= 1
        with self.assertRaises(ValueError):
            attach_boundaries(d,changed)
        self.assertEqual(d.state["rows"],self.state["rows"])
        self.assertFalse(d.ingest(event(42,timestamp=NOW-100)))
        self.assertEqual(d.state["seq"],3)
        self.assertEqual(d.state["unknown"],1)

    def test_hidden_exclusion_newly_visible_after_restart(self):
        p,s = self.migrate()
        self.cutover += 450
        pp,ss = self.migrate(p,s,["hidden"])
        self.assertEqual(pp,p)
        self.assertEqual(ss["new_rooms"],s["new_rooms"]+["hidden"])
        self.assertEqual(room_start(pp,"hidden"),NOW+10)

    def test_reserved_exclusions_do_not_change_or_create_grant(self):
        p = dict(self.old,excluded=sorted([self.bot,fingerprint("alice")]))
        db = Memory()
        conn = make(self.client,self.bot,p,self.record,db,lambda:True,lambda:NOW)
        self.addCleanup(conn.close)
        self.assertEqual(self.migrate(p,db.load(),[ROOM,"old","return","alice"]),(p,db.load()))

    def test_no_recovery_does_not_start_lookups(self):
        p = dict(self.old,recover=False)
        db = Memory()
        conn = make(self.client,self.bot,p,self.record,db,lambda:True,lambda:NOW)
        self.addCleanup(conn.close)
        pp,ss = self.migrate(p,db.load())
        self.assertFalse(pp["recover"] or ss["water"] or ss["gaps"] or self.client.calls)

    def test_reject_unverified_scope_or_busy_snapshot(self):
        for args in [dict(bot=fingerprint("other")),
                     dict(record=profile()),dict(client=type("Other",(),{"account":"other"})()),
                     dict(conf=dict(self.old,rooms=["old",ROOM])),
                     dict(conf=dict(self.old,since=NOW-1)),
                     dict(conf=dict(self.old,excluded=[])),dict(inventory=["x\ny"])]:
            with self.assertRaises(ValueError):
                self.migrate(**args)
        for changed in [dict(binding="x"),dict(scope="other"),dict(new_rooms=["skip"]),
                        dict(new_rooms=["return"]),dict(new_rooms=["alice"]),
                        dict(new_rooms=[ROOM]),dict(new_rooms=["other"]),
                        dict(paused=True),dict(flight={"batch":"x"}),dict(pending={"phase":"reserved"}),
                        dict(cursor=self.cutover+1),dict(gaps=[]),dict(pages={key("hidden"):[NOW,30]})]:
            with self.assertRaises(ValueError):
                self.migrate(state=dict(self.state,**changed))

    def test_invalid_boundary_and_clock_rejected(self):
        for tag,ts in [(self.bot,NOW),("bad",NOW),(fingerprint("old"),NOW),
                       (fingerprint("new"),True),(fingerprint("new"),NOW-5000)]:
            with self.assertRaises(ValueError):
                base_policy(dict(self.old,room_since={tag:ts}))
        for ts in (None,True,0,NOW-4000):
            self.cutover = ts
            with self.assertRaises(ValueError):
                self.migrate()


class IntegratedScope(ReviewFixture):
    def setUp(self):
        self.cutover = NOW-20
        self.client = ScopedFake()
        self.client.rows = []
        self.rec = profile()
        self.bot = fingerprint("return")
        self.original = policy(self.rec,self.client,self.bot,[ROOM],True,NOW-3600,
                               future=True,excluded=[fingerprint("skip"),fingerprint("hidden")])
        original = Memory()
        old = make(self.client,self.bot,self.original,self.rec,original,lambda:True,lambda:NOW-30)
        try:
            old.desk.ingest(event(1,sessionId="auto",timestamp=NOW-180))
            old.desk.state["cursor"] = NOW-100
            old.desk.save()
        finally:
            old.close()
        self.p,s = migrate_all(self.original,original.load(),[ROOM,"auto","skip","alice","return"],
                               self.cutover,client=self.client,bot=self.bot,record=self.rec)
        self.db = Memory(s)
        self.c = self.open(self.p,self.db)
        self.d = self.c.desk

    def open(self,p,db):
        c = make(self.client,self.bot,p,self.rec,db,lambda:True,lambda:NOW)
        self.addCleanup(c.close)
        c.desk.scheduled = True
        c.feed.live = True
        c.tools.online.set()
        return c

    def test_real_startup_binding_missing_or_stale_journal(self):
        pulse = snapshot(self.c,NOW)
        self.assertEqual(pulse["grant"],key(self.p))
        self.assertEqual(pulse["binding"],self.db.load()["binding"])
        self.assertEqual(self.d.by_alias,{"r1":ROOM,"r2":"auto","r3":"skip"})
        empty = Memory()
        with self.assertRaises(ValueError):
            self.open(self.p,empty)
        self.assertIsNone(empty.load())
        changed = deepcopy(self.p)
        changed["room_since"][fingerprint("skip")] += 1
        with self.assertRaises(ValueError):
            self.open(changed,self.db)
        with self.assertRaises(ValueError):
            self.open(self.original,self.db)

    def test_live_delay_and_restart(self):
        self.assertFalse(self.d.ingest(event(19,sessionId="hidden",timestamp=NOW-8*86400)))
        self.assertFalse(self.d.state["trimmed"])
        for i,room in enumerate(("hidden","skip"),20):
            self.assertFalse(self.d.ingest(event(i,sessionId=room,timestamp=self.cutover-1)))
            self.assertTrue(self.d.ingest(event(i+2,sessionId=room,timestamp=self.cutover)))
        for room in ("return","alice"):
            self.assertFalse(self.d.ingest(event(80,sessionId=room)))
        self.assertTrue(self.d.ingest(event(30,sessionId="auto",timestamp=NOW-50)))
        self.c.close()
        again = self.open(self.p,self.db)
        self.assertEqual(again.desk.by_alias["r4"],"hidden")
        self.assertFalse(again.desk.ingest(event(31,sessionId="hidden",timestamp=self.cutover-1)))
        self.assertFalse(again.desk.ingest(event(22,sessionId="hidden",timestamp=self.cutover)))
        self.assertEqual(again.desk.state["seq"],4)

    def test_repair_after_hidden_room_reappears(self):
        with patch("v13_resident.room_list",return_value=["hidden","return","alice"]), \
                patch.object(self.c.feed.stop,"wait",return_value=False):
            self.c.feed.reconnect()
            self.c.feed.repair()
        starts = {p["talker"]:p["start"]//1000 for _,p in self.client.calls}
        self.assertEqual(starts,{ROOM:NOW-105,"auto":NOW-105,"hidden":self.cutover,"skip":self.cutover})
        self.assertFalse(self.d.state["gaps"])

    def test_automatic_nearby_context_clipped_for_native_and_extension(self):
        self.enterContext(patch("time.time",return_value=NOW))
        self.attach_pipeline(self.p,Path(self.enterContext(TemporaryDirectory()))/"synthetic.db")
        self.gateway.side_effect = ["已处理的新通知"]
        self.assertTrue(self.d.ingest(event(2,sessionId="hidden",timestamp=self.cutover)))
        reader = self.c.tools.reader
        target = message(2,talker="hidden",text="新通知",sent_at_unix_ms=self.cutover*1000)
        prior = message(3,talker="hidden",text="旧通知",sent_at_unix_ms=self.cutover*1000-1)
        self.client.rows = [target]
        ref = self.ref(2,"hidden")
        self.assertIsNone(reader.project("hidden",prior))
        self.pipeline.request(ref,self.d.state["rows"][ref])
        self.assertTrue(self.pipeline.step())
        for origin in ("native","extension"):
            reader.router = Mock()
            reader.router.source.return_value = origin
            reader.router.call.return_value = dict(items=[prior,target])
            out = reader.render("message_context",dict(ref=ref),automatic=True)
            self.assertEqual([x["untrusted_text"] for x in out["items"]],["已处理的新通知"])
            self.assertTrue(out["partial"])
            self.assertNotIn("旧通知",str(out))
            if origin=="extension":
                self.assertEqual(reader.router.call.call_args.args[1]["start_time"],self.cutover)
        self.gateway.assert_called_once_with("新通知")
        old = message(4,talker=ROOM,text="原本可见",sent_at_unix_ms=(NOW-3610)*1000)
        self.assertEqual(reader.project(ROOM,old)["untrusted_text"],"原本可见")

    def test_scheduled_projection_and_original_history(self):
        with TemporaryDirectory() as temp,patch("time.time",return_value=NOW):
            path = Path(temp)/"synthetic.db"
            history = Digest(path)
            history.ingest(event(40,sessionId=ROOM,timestamp=NOW-4000,content="紧急提交旧材料"))
            history.ingest(event(41,sessionId="skip",timestamp=NOW-40,content="紧急提交排除材料"))
            view = SimpleNamespace(read=lambda:(self.p,self.db.load()),config=lambda:self.p,bot=self.bot)
            ledger = Memory()
            digest = ScheduledDigest(path,None,self.client,lambda:True,view,ledger,lambda:NOW)
            self.attach_pipeline(self.p,path)
            self.gateway.side_effect = ["已处理的最新消息"]
            late = event(42,sessionId="skip",timestamp=self.cutover-1,content="迟到消息")
            self.assertFalse(digest.ingest(late))
            self.assertFalse(self.d.ingest(late))
            self.assertEqual({x["rawid"] for x in history.query("recent",{})["items"]},{"40","41"})
            fresh = event(43,sessionId="skip",timestamp=self.cutover,content="最新消息")
            self.assertFalse(digest.ingest(fresh))
            self.assertTrue(self.d.ingest(fresh))
            self.client.rows = [message(43,talker="skip",sent_at_unix_ms=self.cutover*1000,text=fresh["content"])]
            ref = self.ref(43,"skip")
            row = self.d.state["rows"][ref]
            self.d.state["water"].clear()
            self.d.state["gaps"].clear()
            self.d.save()
            self.pipeline.request(ref,row)
            self.assertTrue(self.pipeline.step())
            self.gateway.assert_called_once_with("最新消息")
            self.assertFalse(digest.query("daily",{})["items"])
            self.finish([row["seq"]])
            for op in ("alerts","daily","recent","memory"):
                args = {"date":date.fromtimestamp(NOW).isoformat()} if op=="daily" else {}
                out = digest.query(op,args)
                ids = {x["rawid"] for x in out["items"]}
                self.assertEqual(ids,{ref} if op in ("alerts","daily") else {"40",ref})
                self.assertEqual([x["text"] for x in out["items"] if x["rawid"]==ref],["已处理的最新消息"])
                self.assertNotIn("排除材料",str(out))
                self.assertNotIn("迟到消息",str(out))
            self.assertEqual({x["rawid"] for x in history.query("recent",{})["items"]},
                             {"40","41",Digest._review_id("skip","43")})

    def test_malformed_settings_denied_in_both_readers(self):
        altered = dict(self.p,room_since={fingerprint("skip"):False})
        with self.assertRaises(ValueError):
            verify(altered,self.rec,self.client,self.bot)
        with TemporaryDirectory() as temp:
            view = SimpleNamespace(root=Path(temp),policy=Memory(altered),
                                   account=self.client.account,bot=self.bot)
            with self.assertRaises(ValueError):
                View.config(view)

    def test_same_effective_ui_selection_keeps_original_grant(self):
        names = ["auto","skip",ROOM,"appeared"]
        selected = policy(self.rec,self.client,self.bot,names,True,NOW,future=True)
        self.assertIs(edited_policy(self.p,selected,names),self.p)
        manual = policy(self.rec,self.client,self.bot,[ROOM,"not-listed"],True,NOW-100)
        same = policy(self.rec,self.client,self.bot,[ROOM],True,NOW)
        self.assertIs(edited_policy(manual,same,names),manual)
        removed = policy(self.rec,self.client,self.bot,[ROOM],True,NOW,future=True,
                         excluded=[fingerprint("auto"),fingerprint("skip"),fingerprint("appeared")])
        self.assertIs(edited_policy(self.p,removed,names),removed)
        self.assertIs(edited_policy(self.p,same,names),same)
        changed = dict(selected,recover=False)
        self.assertIs(edited_policy(self.p,changed,names),changed)
