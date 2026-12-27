"""Synthetic Alpha history, local mock privacy worker and mock handoff only."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_v14_reconcile as fixture
from test_release6 import Memory
from test_v13 import NOW, ROOM, TARGET, message
from test_v14_reconcile import lab
from release_policy import key


class Stalled(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Reconcile()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def ref(self, i, room=ROOM):
        return key(self.f.d.state["salt"],room,str(i))[:32]

    def cold_worker(self):
        f = self.f
        f.p = f.d.pipeline = lab.Pipeline(f.feed,f.config,f.path,f.bound,
                                          factory=f.factory,timer=lambda:f.now)
        self.addCleanup(f.p.reader.media.close)
        self.assertFalse(f.p.cache)

    def late(self,count,*,fail=False,other=False):
        f = self.f
        f.reviewed()
        if other:
            f.queue(501,"future")
            self.assertTrue(f.p.step())
            f.finish(f.ask(f.wake()))
        f.client.rows.extend(message(i,text="defer" if i==3 else "item",
                                     sent_at_unix_ms=(NOW-1)*1000) for i in range(2,count+2))
        if other:
            f.client.rows.append(message(502,talker="future",text="separate",
                                         sent_at_unix_ms=(NOW-1)*1000))
        f.sweep()
        self.assertEqual(len(f.d.state["rows"]),1+count+2*int(other))
        if fail:
            def filter_text(text):
                if text=="defer":
                    raise ValueError("synthetic privacy deferral")
                return lab.SAFE
            f.model.side_effect = filter_text

    def cycle(self,notify=None):
        """Allow retries and ticket rotation. Read all evidence before deciding."""
        f = self.f
        # A cold evidence request lives for 300 seconds. Give the worker a turn
        # before it expires even when the first dispatch returned no ticket.
        f.now += 60
        for _ in range(130):
            if not f.p.step():
                break
        ticket = f.wake()
        if not ticket:
            return 0
        selected = set()
        while True:
            page = f.ask(ticket)
            selected.update(item["ref"] for item in page["items"] if not item.get("evidence_only"))
            ticket = page["ticket"]
            if not page["more"]:
                break
        return f.finish(page,notify if notify in selected else "none")["local_candidates"]

    def test_97_late_records_clear_after_cold_start(self):
        self.late(97)
        self.cold_worker()
        rows = self.f.d.state["rows"]
        for _ in range(16):
            self.cycle()
            if all(r.get("reviewed") for r in rows.values()):
                break
        self.assertEqual(sum(bool(r.get("reviewed")) for r in rows.values()),98)
        self.assertFalse(self.f.tray.query("alerts",{})["items"])

    def test_one_privacy_failure_does_not_stall_the_other_96(self):
        self.late(97,fail=True)
        rows = self.f.d.state["rows"]
        for _ in range(16):
            self.cycle()
            if sum(not r.get("reviewed") for r in rows.values())==1:
                break
        self.assertEqual([r["raw"] for r in rows.values() if not r.get("reviewed")],["3"])
        self.assertFalse(self.f.tray.query("alerts",{})["items"])

    def test_unrelated_late_candidate_survives_a_blocked_room(self):
        self.late(25,fail=True,other=True)
        other = self.ref(502,"future")
        for _ in range(5):
            if self.cycle(other):
                break
        self.assertFalse(self.f.d.state["rows"][self.ref(3)].get("reviewed"))
        self.assertEqual([item["rawid"] for item in self.f.tray.query("alerts",{})["items"]],[other])

    def test_incomplete_evidence_never_hands_off_then_recovers(self):
        self.late(2,fail=True)
        self.cold_worker()
        f = self.f
        target = self.ref(2)
        for _ in range(3):
            self.assertEqual(self.cycle(target),0)
            self.assertFalse(f.d.state["rows"][target].get("candidate"))
            self.assertFalse(f.tray.query("alerts",{})["items"])
        self.assertFalse(f.d.state["rows"][self.ref(3)].get("reviewed"))
        f.model.side_effect = None
        for _ in range(6):
            if self.cycle(target):
                break
        self.assertEqual([item["rawid"] for item in f.tray.query("alerts",{})["items"]],[target])

    def test_unready_fresh_message_cannot_exhaust_other_room_rechecks(self):
        f = self.f
        f.reviewed()
        f.queue(501,"future")
        self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()))

        # An SSE message has no checked cursor. The following 96 older rows do.
        unavailable = f.queue(400,text="defer")
        self.assertNotIn("checked",f.d.state["rows"][unavailable])
        f.client.rows.extend(message(i,sent_at_unix_ms=(NOW-1)*1000) for i in range(2,98))
        f.sweep()
        self.assertEqual(sum("checked" in r for r in f.d.state["rows"].values()),96)

        def synthetic_model(text):
            if text=="defer":
                raise ValueError("synthetic privacy deferral")
            return lab.SAFE

        f.model.side_effect = synthetic_model
        with patch("time.monotonic",side_effect=lambda:f.now):
            # Fill the first prefetch batch before the other room becomes active.
            self.cycle()
            # ScopedFake paginates before filtering by room. Keep the target
            # in the first lookup page to isolate the worker capacity test.
            f.client.rows.insert(0,message(502,talker="future",sent_at_unix_ms=(NOW-1)*1000))
            f.sweep(120)
            other = self.ref(502,"future")
            self.assertIn("checked",f.d.state["rows"][other])
            for _ in range(12):
                if self.cycle(other):
                    break
        self.assertFalse(f.d.state["rows"][unavailable].get("reviewed"))
        self.assertEqual([r["rawid"] for r in f.tray.query("alerts",{})["items"]],[other])

    def first_page(self):
        f = self.f
        f.replace()
        f.client.rows.extend(message(i,sent_at_unix_ms=(NOW-1)*1000) for i in range(2,102))
        f.sweep()

    def test_incomplete_window_withholds_only_the_suspect_until_recovery(self):
        f = self.f
        ref = f.reviewed(True)
        other = f.queue(501,"future")
        self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()))
        query = f.client.query
        def interrupt(op,p):
            if p.get("offset"):
                raise OSError("second page unavailable")
            return query(op,p)
        with patch.object(f.client,"query",side_effect=interrupt):
            self.first_page()
        self.assertIn(ROOM,f.feed.windows)
        self.assertEqual(f.db.load()["rows"][ref]["op"],"message.new")
        self.assertFalse(f.tray.query("alerts",{})["items"])
        day = f.tray.query("daily",{})
        self.assertTrue(day["incomplete"])
        self.assertEqual([x["rawid"] for x in day["items"]],[other])
        f.sweep()
        self.assertEqual(f.db.load()["rows"][ref]["op"],"message.revoke")

    def test_partial_recall_invalidates_a_ticket_already_read(self):
        f = self.f
        ref = f.queue()
        self.assertTrue(f.p.step())
        page = f.ask(f.wake())
        query = f.client.query
        def interrupt(op,p):
            if p.get("offset"):
                raise OSError("transient")
            return query(op,p)
        with patch.object(f.client,"query",side_effect=interrupt):
            self.first_page()
        reply=f.tools.invoke("alpha.review",dict(action="finish",ticket=page["ticket"],notify=ref))
        self.assertFalse(reply["ok"])
        self.assertFalse(f.tray.query("alerts",{})["items"])
        f.sweep()
        self.assertEqual(f.db.load()["rows"][ref]["op"],"message.revoke")

    def test_interrupted_recall_does_not_forget_or_resurrect_a_duplicate(self):
        f = self.f
        ref = f.reviewed()
        original = f.client.rows[0].copy()
        f.replace()
        f.client.rows.extend(message(i) for i in range(2,101))
        f.client.rows.append(original)
        query = f.client.query
        def interrupt(op,p):
            if p.get("offset"):
                raise OSError("transient")
            return query(op,p)
        with patch.object(f.client,"query",side_effect=interrupt):
            f.sweep()
        self.assertFalse(f.tray.query("daily",{})["items"])
        f.feed.epoch += 1
        f.sweep()
        f.sweep()
        self.assertEqual(f.db.load()["rows"][ref]["seq"],1)
        self.assertIn(ref,[x["rawid"] for x in f.tray.query("daily",{})["items"]])

    def test_first_page_recall_hides_previously_reviewed_excerpt(self):
        f = self.f
        ref = f.reviewed(True)
        self.assertEqual(f.tray.query("daily",{})["important"],1)
        self.first_page()
        for op in ("alerts","daily","recent","memory"):
            with self.subTest(op=op):
                self.assertFalse(f.tray.query(op,{})["items"])
        f.sweep()
        self.assertEqual(f.db.load()["rows"][ref]["op"],"message.revoke")
        self.assertFalse(f.tray.query("daily",{})["items"])

    def test_first_page_recall_prevents_claimed_personal_handoff(self):
        f = self.f
        route = Memory(dict(session=TARGET,**{k:f.config[k] for k in ("owner","account","bot")}))
        f.tools.enable_personal(route,f.config)
        transport = SimpleNamespace(
            open_side_chat=AsyncMock(return_value=SimpleNamespace(exists=True,session_id=TARGET)),
            post_notice=AsyncMock(return_value="synthetic-ack"))
        ref = f.queue()
        self.assertTrue(f.p.step())
        page = f.ask(f.wake())
        f.ask(page["ticket"],"finish",notify=ref,briefs=json.dumps({ref:"明早开会"}))
        self.assertEqual(f.db.load()["rows"][ref]["notice"]["state"],"claimed")
        self.first_page()
        asyncio.run(f.tools.personal.flush(transport,lambda:True))
        transport.post_notice.assert_not_awaited()
        self.assertFalse(f.tray.query("alerts",{})["items"])

    def test_duplicate_original_on_last_page_preserves_the_anchor(self):
        f = self.f
        ref = f.reviewed()
        original = f.client.rows[0].copy()
        f.replace()
        f.client.rows.extend(message(i) for i in range(2,101))
        f.client.rows.append(original)
        f.sweep()
        f.sweep()
        f.p.step()
        self.assertEqual(f.db.load()["rows"][ref]["op"],"message.new")
        self.assertEqual(f.db.load()["rows"][ref]["seq"],1)
        self.assertEqual([n["text"] for n in f.notes() if n["id"]==1],[lab.SAFE])
        self.assertIn(ref,[item["rawid"] for item in f.tray.query("daily",{})["items"]])

    def test_false_flags_do_not_drop_new_history_or_prevent_sse_review(self):
        f = self.f
        f.reviewed()
        f.client.rows.extend([message(2,revoked="false"),message(3,is_revoked="0"),
                              message(4,revoked=False)])
        f.sweep()
        f.queue(5)
        f.client.rows[-1].update(isRecalled="false")
        for _ in range(4):
            self.cycle()
        for i in range(2,6):
            with self.subTest(i=i):
                row = f.d.state["rows"].get(self.ref(i),{})
                self.assertEqual(row.get("op"),"message.new")
                self.assertTrue(row.get("reviewed"))


if __name__=="__main__":
    unittest.main()
