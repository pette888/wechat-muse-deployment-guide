"""Synthetic rollback fixtures. No app entry point, real account or file-backed SQLite."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from digest import Digest
from echo_filter import fingerprint
from release_policy import key
from test_release6 import Memory, profile
from test_v13 import Fake, ROOM, NOW, event, message
from v13_local import policy
from v13_resident import make
from v13_scheduled import ScheduledDigest
from v14_rollback import prepare_rollback, READ_NOTES, RESTORE_ANCHOR
from v14_scope import migrate_all


def roundtrip(data):
    return json.loads(json.dumps(data))


class RollbackCases(unittest.TestCase):
    # legacy_checks.py overrides only the offline reader and constructor.
    legacy_make = staticmethod(make)
    legacy_reader = ScheduledDigest

    def setUp(self):
        timer = patch("time.time",return_value=NOW)
        timer.start()
        self.addCleanup(timer.stop)
        self.uri = "file:"+uuid.uuid4().hex+"?mode=memory&cache=shared"
        self.sql = sqlite3.connect(self.uri,uri=True)
        self.addCleanup(self.sql.close)
        uri = self.uri
        class InMemory:
            @contextmanager
            def _db(inner):
                db = sqlite3.connect(uri,uri=True)
                db.row_factory = sqlite3.Row
                try:
                    with db:
                        yield db
                finally:
                    db.close()
        self.path = Path(__file__).resolve().parent/"unused-rollback.db"
        self.history = type("History",(InMemory,Digest),{})(self.path)
        self.Reader = type("Legacy",(InMemory,self.legacy_reader),{})
        self.client,self.rec,self.bot = Fake(),profile(),fingerprint("return")
        self.scope = dict(client=self.client,record=self.rec,bot=self.bot)
        self.cutover = NOW-180
        self.assertTrue(self.history.ingest(event(1,timestamp=NOW-480,content="紧急提交旧材料")))
        self.old = policy(self.rec,self.client,self.bot,[ROOM,"another"],True,NOW-400,
                          future=True,excluded=[fingerprint("skip"),fingerprint("hidden")])
        prior = make(self.client,self.bot,self.old,self.rec,Memory(),lambda:True,lambda:NOW-240)
        self.addCleanup(prior.close)
        prior.desk.ingest(event(2,timestamp=NOW-320,sessionId="auto"))
        prior.desk.state["cursor"] = NOW-255
        self.prior = deepcopy(prior.desk.state)
        self.start = dict(account=fingerprint("alice"),base=1,high=2,start=NOW-390,
                          issued={key("previous"):[2,NOW-370]})
        self.p,self.s = migrate_all(self.old,self.prior,["auto","skip","after","alice","return"],
                                    self.cutover,**self.scope)
        worker = make(self.client,self.bot,self.p,self.rec,Memory(self.s),lambda:True,lambda:NOW)
        self.addCleanup(worker.close)
        d = worker.desk
        self.s,self.ledger = d.state,deepcopy(self.start)
        self.s.update(cursor=NOW-7,water={},gaps=[],pages={})
        self.rows,self.refs = {},{}
        for num,room,notice in [(3,"skip","unknown"),(4,"after","muse_ack"),(5,ROOM,"unknown"),
                                (6,"auto","fallback"),(7,"another","claimed"),(8,"after",None),
                                (9,ROOM,"accepted")]:
            ts = NOW-150+num
            self.assertTrue(d.ingest(event(num,sessionId=room,timestamp=ts)))
            ref = self.refs[num] = key(self.s["salt"],room,str(num))[:32]
            row = self.rows[num] = self.s["rows"][ref]
            row.update(reviewed=True,candidate=bool(notice),through=self.s["seq"],delivery="ack")
            if notice:
                row["notice"] = dict(state=notice,time=NOW-90,lane="event")
            alias,sender = row["room"],"a"*16
            text,row["excerpt_id"] = self.history._store_review(room,str(num),ts,alias,sender,"虚构摘录"+str(num),lambda:True)
            row["excerpt"] = key(self.s["salt"],ref,ts,alias,sender,text)
            row["excerpt_via"] = "magpie"
        self.before = self.old,self.prior,self.start
        self.current = self.p,self.s,self.ledger

    def plan(self,**kwargs):
        args = dict(self.scope,notes=self.sql.execute(READ_NOTES))
        args.update(kwargs)
        return prepare_rollback(roundtrip(self.before),roundtrip(self.current),self.cutover,NOW,**args)

    def legacy(self,plan):
        # Operate exclusively in the in-memory digest clone.
        with self.sql:
            for args in plan.anchors:
                if self.sql.execute(RESTORE_ANCHOR,args).rowcount!=1:
                    raise ValueError("restore conflict")
        db = Memory(roundtrip(plan.journal))
        conn = self.legacy_make(self.client,self.bot,plan.policy,self.rec,db,lambda:True,lambda:NOW)
        self.addCleanup(conn.close)
        conn.desk.scheduled = True
        self.d = conn.desk
        self.feed = conn.feed
        self.assertEqual(self.d.binding,self.prior["binding"])
        self.assertEqual(self.d.by_alias,{"r1":ROOM,"r2":"another","r3":"auto","r4":"after"})
        view = SimpleNamespace(read=lambda:(plan.policy,db.load()),config=lambda:plan.policy,bot=self.bot)
        ledger = Memory(roundtrip(plan.ledger))
        self.open_reader = lambda:self.Reader(self.path,None,self.client,lambda:True,view,ledger,lambda:NOW)
        return self.open_reader()

    def automated(self,plan):
        reader = self.legacy(plan)
        if self.legacy_reader is ScheduledDigest:
            from v14_pipeline import Pipeline
            self.assertFalse(reader.query("alerts",{})["items"])
            self.assertFalse(reader.query("daily",{})["items"])
            self.assertEqual(reader.query("recent",{})["count"],7)
            self.feed.live = True
            pipeline = self.d.pipeline = Pipeline(self.feed,plan.policy,self.path,lambda:True)
            self.addCleanup(pipeline.reader.media.close)
            rows = self.d.state["rows"]
            self.client.rows = [message(r["raw"],talker=self.d.by_alias[r["room"]],sent_at_unix_ms=r["ts"]*1000)
                                for r in rows.values()]
            with patch.object(pipeline,"_digest",return_value=self.history), \
                    patch("v14_magpie.exchange",return_value="重制摘录") as gate:
                # One pending message takes priority over the six restored reviews.
                for _ in rows:
                    self.assertTrue(pipeline.step())
                self.assertEqual(gate.call_count,7)
                self.assertEqual([r["raw"] for r in rows.values() if not r.get("reviewed")],["2"])
                self.assertEqual(pipeline.errors,0)
                self.assertEqual(sum(r.get("excerpt_via")=="magpie" for r in rows.values()),6)
            self.assertEqual(len(self.client.calls),14)
            self.client.calls.clear()
        return reader

    def ids(self,*nums):
        return [self.refs[n] if self.legacy_reader is ScheduledDigest else str(n) for n in nums]

    def test_fallback_positive_cursor_immediate_never_replayed_and_daily_intact(self):
        plan = self.plan()
        self.assertEqual((plan.held_rooms,plan.held_rows,plan.suppressed),(1,1,4))
        self.assertEqual(len(plan.anchors),6)
        self.assertEqual(plan.ledger["high"],2)
        self.assertEqual(plan.ledger["issued"][key("previous")],[2,NOW-370])
        self.assertEqual(plan.journal["rows"][self.refs[7]]["notice"]["state"],"fallback")
        reader = self.automated(plan)
        alerts = reader.query("alerts",{"after":2,"limit":1})
        self.assertEqual([(x["rawid"],x["id"]) for x in alerts["items"]],[(self.ids(6)[0],3)])
        self.assertTrue(alerts["hasMore"])
        page = reader.query("alerts",{"after":alerts["nextAfter"]})
        self.assertEqual([(x["rawid"],x["id"]) for x in page["items"]],[(self.ids(7)[0],4)])
        reader = self.open_reader()
        self.assertEqual(reader.query("alerts",{"after":4})["items"],[])
        old = [] if self.legacy_reader is ScheduledDigest else ["1"]
        self.assertEqual([x["rawid"] for x in reader.query("alerts",{})["items"]],old+self.ids(6,7))
        with self.assertRaises(ValueError):
            reader.query("alerts",{"after":-1})
        daily = reader.query("daily",dict(date=date.fromtimestamp(NOW).isoformat()))
        self.assertEqual((daily["total"],daily["important"]),(6+len(old),5+len(old)))
        self.assertEqual({x["rawid"] for x in daily["items"]},set(old+self.ids(4,5,6,7,8,9)))
        self.assertEqual(reader.query("recent",{})["count"],7)
        self.assertEqual(reader.query("memory",{})["count"],6)
        self.assertEqual(self.client.calls,[])

    def test_unconverted_ledger_exposes_duplicate_only_in_old_readers(self):
        # Prove the old-reader failure on the same fixture and same aliases.
        plan = self.plan()
        original = deepcopy(plan.ledger)
        plan.ledger.update(self.ledger)
        reader = self.automated(plan)
        replay = [x["rawid"] for x in reader.query("alerts",{"after":2})["items"]]
        if self.legacy_reader is ScheduledDigest:
            self.assertEqual(replay,self.ids(6,7))
        else:
            self.assertEqual(replay,["4","5","6","7","9"])
        reader.ledger.save(original)
        restored = self.open_reader()
        self.assertEqual([x["rawid"] for x in restored.query("alerts",{"after":2})["items"]],self.ids(6,7))

    def test_scope_ref_checkpoint_and_floor_reconciliation(self):
        self.s.update(water={key("skip"):NOW-150,key("after"):NOW-165},
                      gaps=[key("after"),key("skip")],
                      pages={key("skip"):[NOW,50],key("after"):[NOW-90,50]},
                      review_floors={"legacy":0,"r2":1,"r4":2,"r5":3},floor=3,
                      receipts=[dict(time=NOW-1,batch="fixture",ack="accepted")],unknown=1,
                      sent={key("prior")[:32]:NOW+86400})
        snapshot = deepcopy((self.before,self.current))
        plan = prepare_rollback(self.before,self.current,self.cutover,NOW,
                                notes=self.sql.execute(READ_NOTES),**self.scope)
        self.assertEqual(snapshot,(self.before,self.current))
        p,s = plan.policy,plan.journal
        self.assertEqual(p,self.old)
        self.assertEqual(key(p),key(self.old))
        self.assertNotEqual(key(p),key(self.p))
        self.assertNotIn("room_since",p)
        self.assertEqual(s["new_rooms"],["auto","after"])
        self.assertEqual(s["water"],{key("after"):NOW-165})
        self.assertEqual(s["pages"],{key("after"):[NOW-90,50]})
        self.assertEqual(s["gaps"],[key("after")])
        self.assertEqual(s["review_floors"],{"legacy":0,"r2":1,"r4":3})
        self.assertEqual(s["rows"][self.refs[4]]["room"],"r4")
        self.assertNotIn(self.refs[3],s["rows"])
        self.assertFalse(any("excerpt_via" in r for r in s["rows"].values()))
        for k in ("scope","cursor","seq","salt","receipts","unknown","sent"):
            self.assertEqual(s[k],self.s[k])
        plan.journal["rows"][self.refs[4]]["notice"]["state"] = "unknown"
        self.assertEqual(snapshot,(self.before,self.current))

    def test_stale_claim_active_claim_and_unknown(self):
        self.rows[7]["notice"]["time"] = NOW-59
        with self.assertRaisesRegex(ValueError,"active handoff"):
            self.plan()
        self.rows[7]["notice"]["time"] = NOW-60
        self.assertEqual(self.plan().suppressed,4)
        self.rows[7]["notice"]["state"] = "unrecognized"
        with self.assertRaisesRegex(ValueError,"unrecognized"):
            self.plan()

    def test_legacy_recheck_then_revoke_and_new_room_independent(self):
        plan = self.plan()
        self.legacy(plan)
        self.assertGreaterEqual(plan.journal["floor"],self.rows[3]["seq"])
        self.assertEqual(self.d.review_floor("r1"),0)
        for room in ("skip","hidden","return","alice"):
            self.assertFalse(self.d.ingest(event(20,sessionId=room)))
        self.assertTrue(self.d.ingest(event(21,sessionId="another-new")))
        self.assertTrue(self.d.ingest(event(22,sessionId="after")))
        r = self.d.state["rows"][self.refs[4]]
        self.assertFalse(r["reviewed"])
        r.update(reviewed=True,candidate=True,delivery="ack")
        self.d.save()
        reader = self.open_reader()
        self.assertNotIn("4",[x["rawid"] for x in reader.query("alerts",{})["items"]])
        self.assertIn("4",[x["rawid"] for x in reader.query("recent",{})["items"]])
        self.assertTrue(self.d.ingest(event(4,sessionId="after",event="message.revoke")))
        self.assertNotIn("4",[x["rawid"] for x in reader.query("recent",{})["items"]])

    def test_rotated_secret_same_binding_valid_unknown_identity_rejected(self):
        self.plan(record=dict(self.rec,access="new-fixture-access",refresh="new-refresh"))
        for args in [dict(record=profile()),dict(record=dict(self.rec,rotating=True)),
                     dict(bot=fingerprint("changed")),dict(client=SimpleNamespace(account="other"))]:
            with self.assertRaises(ValueError):
                self.plan(**args)

    def test_snapshot_restrictions(self):
        for change in [dict(cursor=NOW+1),dict(cursor=self.prior["cursor"]-1),
                       dict(scope=key("other")),dict(binding=key("other")),dict(salt=key("other")),
                       dict(flight={"batch":"x"}),dict(paused=True),dict(pending={"phase":"reserved"}),
                       dict(new_rooms=self.s["new_rooms"]+["return"]),
                       dict(new_rooms=self.s["new_rooms"]+["alice"]),
                       dict(review_floors={"r55":0}),dict(analysis_index=1),
                       dict(gaps=[key(ROOM)],water={key(ROOM):NOW+1})]:
            with self.subTest(change=change), patch.dict(self.s,change), self.assertRaises(ValueError):
                self.plan()
        self.cutover += 1
        with self.assertRaises(ValueError):
            self.plan()

    def test_stale_ledger_wrong_account_duplicate_and_overlap(self):
        for change in [dict(high=1),dict(account=fingerprint("other")),dict(start=NOW-60),
                       dict(base=2),dict(issued={}),dict(high=2**53),dict(high=True),
                       dict(issued={key("a"):[2,NOW],key("b"):[2,NOW]}),
                       dict(issued={key("a"):[-1,NOW]})]:
            with self.subTest(change=change),patch.dict(self.ledger,change),self.assertRaises(ValueError):
                self.plan()
        self.ledger["high"] += 1
        self.ledger["issued"][key("after","4",self.rows[4]["ts"])] = [3,self.rows[4]["ts"]]
        with self.assertRaisesRegex(ValueError,"conflicting handoff"):
            self.plan()

    def test_changed_or_missing_digest_blocked(self):
        with self.assertRaisesRegex(ValueError,"missing excerpt"):
            self.plan(notes=[])
        with self.sql:
            self.sql.execute("UPDATE notes SET text='changed' WHERE talker='r5'")
        with self.assertRaisesRegex(ValueError,"changed excerpt"):
            self.plan()

    def test_changed_id_blocked(self):
        with self.sql:
            self.sql.execute("UPDATE notes SET id=id+500 WHERE talker='r5'")
        with self.assertRaisesRegex(ValueError,"changed excerpt"):
            self.plan()

    def test_ledger_id_and_repeated_rollback_are_stable(self):
        ts = self.rows[6]["ts"]
        self.ledger.update(high=3)
        self.ledger["issued"][key("auto","6",ts)] = [3,ts]
        plan = self.plan()
        self.ledger.update(deepcopy(plan.ledger))
        rerun = self.plan()
        self.assertEqual(rerun,plan)
        reader = self.automated(plan)
        self.assertEqual([x["rawid"] for x in reader.query("alerts",{"after":3})["items"]],self.ids(7))
        self.assertEqual(reader.cursor["high"],4)
        self.assertEqual(reader.cursor["issued"][key("auto","6",ts)],[3,ts])

    def test_legacy_overlap_never_bypasses_reminder_ledger(self):
        self.start.update(base=2,high=3,issued={key("previous"):[3,NOW-370]})
        self.ledger.update(deepcopy(self.start))
        with self.assertRaisesRegex(ValueError,"legacy history"):
            self.plan()

    def test_alias_share_does_not_unmask_restored_exclusion(self):
        plan = self.plan()
        reader = self.legacy(plan)
        rows = self.sql.execute("SELECT id,talker,name FROM notes WHERE rawid LIKE '~%'").fetchall()
        self.assertEqual(rows,[(2,"r4","r4")])
        self.assertNotIn("3",[x["rawid"] for x in reader.query("daily",dict(
                         date=date.fromtimestamp(NOW).isoformat()))["items"]])
        self.assertTrue(self.d.ingest(event(30,sessionId="r4")))
        self.assertNotIn("3",[x["rawid"] for x in reader.query("recent",{})["items"]])

    def test_no_real_ledger_changes_on_malformed_projection(self):
        snapshot = deepcopy((self.before,self.current))
        with self.sql:
            self.sql.execute("UPDATE notes SET sender='new' WHERE talker='r1'")
        with self.assertRaisesRegex(ValueError,"changed excerpt"):
            prepare_rollback(self.before,self.current,self.cutover,NOW,
                             notes=self.sql.execute(READ_NOTES),**self.scope)
        self.assertEqual(snapshot,(self.before,self.current))

    def test_withdrawn_after_plan_rolls_back_entire_digest_transaction(self):
        plan = self.plan()
        with self.sql:
            self.sql.execute("INSERT INTO withdrawn VALUES (?,?)",("9",NOW+86400))
        with self.assertRaisesRegex(ValueError,"restore conflict"):
            self.legacy(plan)
        self.assertEqual(self.sql.execute("SELECT count(*) FROM notes WHERE rawid LIKE '~%'").fetchone()[0],7)

    def test_preexisting_and_new_row_same_rawid_blocked(self):
        with self.sql:
            self.sql.execute("UPDATE notes SET talker='elsewhere',rawid='5' WHERE id=1")
        with self.assertRaisesRegex(ValueError,"collision"):
            self.plan()

    def test_reported_historical_gap_retained(self):
        self.s.update(trimmed=True,coverage={"offline":[1,NOW-300]})
        plan = self.plan()
        self.assertTrue(plan.journal["trimmed"])
        self.assertEqual(plan.journal["coverage"],self.s["coverage"])

    def test_virtual_recheck_pending_requires_its_seal(self):
        self.rows[4].update(reviewed=False,candidate=False)
        with self.assertRaisesRegex(ValueError,"pending excerpt"):
            self.plan()

    def test_no_release_unchanged_empty_baseline(self):
        clean = policy(self.rec,self.client,self.bot,[ROOM],True,NOW-360,future=True)
        conn = make(self.client,self.bot,clean,self.rec,Memory(),lambda:True,lambda:NOW-200)
        self.addCleanup(conn.close)
        untouched = (clean,conn.desk.state,self.start)
        plan = prepare_rollback(untouched,untouched,self.cutover,NOW,notes=[],**self.scope)
        self.assertEqual((plan.policy,plan.journal,plan.ledger),untouched)
        self.assertFalse(plan.anchors or plan.suppressed)
