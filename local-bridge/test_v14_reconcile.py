"""Authenticated history replay while the Alpha event stream remains live."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from digest import Digest
from release_policy import key
from test_v13 import ROOM, NOW, event, message
import test_v14_pipeline as lab


RECALL = '"演示群昵称" 撤回了一条消息'
LATE = 9007199254740993


class Reconcile(unittest.TestCase):
    setUp = lab.TestPrivacyWorker.setUp
    queue = lab.TestPrivacyWorker.queue
    wake = lab.TestPrivacyWorker.wake
    ask = lab.TestPrivacyWorker.ask
    finish = lab.TestPrivacyWorker.finish
    notes = lab.TestPrivacyWorker.notes

    def sweep(self, advance=20):
        self.now += advance
        self.feed.repair()

    def reviewed(self, important=False):
        ref = self.queue()
        self.assertTrue(self.p.step())
        self.finish(self.ask(self.wake()),ref if important else "none")
        return ref

    def replace(self, **kw):
        self.client.rows[0].update(dict(dict(text=RECALL,source_type=10000),**kw))

    def test_online_late_record_is_recovered_without_resetting_cursor(self):
        self.reviewed()
        self.client.rows.append(message(LATE,sent_at_unix_ms=str((NOW-1)*1000)))
        before = {k:deepcopy(self.d.state[k]) for k in ("gaps","pages","water","cursor","coverage")}
        self.sweep()
        self.assertEqual({k:self.d.state[k] for k in before},before)
        ref = key(self.d.state["salt"],ROOM,str(LATE))[:32]
        self.assertIn(ref,self.d.state["rows"])
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.assertEqual(len(page["items"]),2)
        self.assertTrue(page["items"][0]["evidence_only"])
        self.assertTrue(page["items"][1]["recheck"])
        self.finish(page)
        self.sweep(180)
        self.assertEqual(self.d.state["seq"],2)
        self.assertEqual(self.tray.query("daily",{})["total"],2)

    def test_reviewed_then_replaced_by_native_recall(self):
        ref = self.reviewed(True)
        self.assertEqual(self.tray.query("daily",{})["total"],1)
        self.replace()
        self.sweep()
        self.assertEqual(self.db.load()["rows"][ref]["op"],"message.revoke")
        self.assertNotIn(ref,self.p.cache)
        self.assertEqual(self.tray.query("daily",{})["total"],0)
        self.assertFalse(self.tray.query("alerts",{})["items"])
        self.p.step()
        self.assertFalse(self.notes())
        self.assertFalse(self.d.ingest(event(1)))
        self.sweep(180)
        self.assertEqual(self.d.state["seq"],2)
        page = self.ask(self.wake())
        self.assertEqual(page["items"][0]["event"],"message.revoke")
        self.finish(page)
        self.assertNotIn("演示群昵称",str(self.db.load()))

    def test_reconnect_replay_also_recognises_replacement(self):
        ref = self.reviewed()
        self.replace(source_type="10000")
        self.d.state.update(water={key(ROOM):NOW},gaps=[key(ROOM)])
        self.feed.last_ready = NOW
        self.sweep()
        self.assertFalse(self.d.state["water"])
        self.assertEqual(self.db.load()["rows"][ref]["op"],"message.revoke")

    def test_user_text_scoped_mismatches_edits_and_duplicates_are_not_revokes(self):
        ref = self.reviewed()
        old = deepcopy(self.client.rows[0])
        for change in (dict(source_type=1),dict(source_type="system"),dict(text=RECALL+"，取消"),
                       dict(text="更正 "+RECALL),dict(text="编辑后的普通消息"),
                       dict(talker="elsewhere"),dict(account_id="another"),
                       dict(sent_at_unix_ms=str((NOW+1)*1000)),dict(rawid="9"),dict(duplicate=True)):
            with self.subTest(change=change):
                self.client.rows = [old.copy()]
                self.replace(**change)
                if change.get("duplicate"):
                    self.client.rows.append(old.copy())
                self.sweep(180)
                self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")
        self.assertEqual(len(self.notes()),1)

    def test_revoke_invalidates_read_ticket_before_finish(self):
        ref = self.queue()
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.replace()
        self.sweep()
        result = self.tools.invoke("alpha.review",dict(action="finish",ticket=page["ticket"],notify=ref))
        self.assertFalse(result["ok"])
        self.assertFalse(self.tray.query("daily",{})["items"])

    def test_stop_or_epoch_change_while_reading_drops_the_page(self):
        ref = self.reviewed()
        self.replace()
        query = self.client.query
        def change(op,params):
            response = query(op,params)
            self.feed.epoch += 1
            return response
        with patch.object(self.client,"query",side_effect=change):
            self.sweep()
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")

    def test_disabled_room_and_recovery_off_do_not_read(self):
        ref = self.reviewed()
        self.replace()
        self.client.calls.clear()
        self.feed.recover = False
        self.sweep()
        self.feed.recover = True
        for field in ("no_history","no_repair"):
            with patch.dict(self.d.options,{field:("r1",)}):
                self.sweep(180)
        self.assertFalse(self.client.calls)
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")

    def test_previously_empty_room_and_account_boundaries(self):
        self.client.rows = [message(LATE),message(2,sent_at_unix_ms=str((NOW-2)*1000))]
        query = self.client.query
        def sessions(op,params):
            if op!="sessions":
                return query(op,params)
            return dict(items=[dict(username=r,lastTimestamp=NOW*1000) for r in
                        (ROOM,"alice","skipped","return")],hasMore=False)
        with patch.object(self.client,"query",side_effect=sessions),patch("v13_local.check_account"),patch("v13_local.check_owner"):
            self.sweep()
        self.assertEqual([r["raw"] for r in self.d.state["rows"].values()],[str(LATE)])
        self.assertEqual(set(self.d.rooms),{ROOM})
        self.assertTrue(all(p["talker"]==ROOM and p["start"]>=(NOW-1)*1000 for _,p in self.client.calls))

    def test_busy_room_advances_past_500_and_replays_once(self):
        self.reviewed()
        self.client.rows.extend(message(i) for i in range(2,503))
        self.client.calls.clear()
        for _ in range(14):
            self.sweep()
        self.assertEqual(len(self.d.state["rows"]),502)
        self.assertEqual(self.d.state["seq"],502)
        self.assertFalse(self.d.state["water"])
        self.assertLessEqual(len(self.client.calls),28)

    def test_same_rawid_in_another_room_is_unchanged(self):
        ref = self.reviewed()
        other = self.queue(1,"future")
        self.p.step()
        self.finish(self.ask(self.wake()))
        self.replace()
        self.sweep()
        self.p.step()
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.revoke")
        self.assertEqual(self.d.state["rows"][other]["op"],"message.new")
        self.assertEqual([n["rawid"] for n in self.notes()],[Digest._review_id("future","1")])
        self.assertEqual(self.tray.query("daily",{})["total"],1)

    def test_false_string_conflicting_flags_wrong_second_or_wrong_room_are_not_proof(self):
        ref = self.reviewed()
        for changes in [dict(revoked="false"),dict(is_revoked="0"),dict(isRecalled=["yes"]),
                        dict(revoked=True,isRecalled=False),dict(revoked=True,sent_at_unix_ms=(NOW+1)*1000)]:
            self.client.rows = [message(1,**changes)]
            self.sweep(180)
            self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")
        self.client.rows=[message(1,revoked=True)]
        self.sweep(180)
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.revoke")

    def test_online_page_holds_new_lead_until_correction_page_and_rejects_duplicate_id(self):
        ref = self.reviewed()
        self.client.rows.extend(message(i,text="明天开会") for i in range(2,101))
        self.client.rows.append(message(101,text="更正，取消开会"))
        self.client.rows.append(message(1,text=RECALL,source_type=10000))
        self.sweep()
        self.assertFalse(self.p.step())
        self.assertIsNone(self.wake())
        self.sweep()
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")
        self.assertEqual(self.d.state["seq"],101)

    def test_97_older_records_can_make_progress_even_when_over_prefill_capacity(self):
        self.reviewed()
        self.client.rows.extend(message(i,sent_at_unix_ms=(NOW-1)*1000) for i in range(2,99))
        self.sweep()
        self.assertEqual(self.d.state["seq"],98)
        self.assertEqual(self.p.PREFILL,96)
        for _ in range(96):
            self.assertTrue(self.p.step())
        self.assertFalse(self.p.step())
        selected,evidence,backlog = self.d.select(False,self.now)
        self.assertTrue(selected)
        self.assertTrue(backlog)
        self.assertIn(1,[i for i,_ in evidence])
        page = self.ask(self.wake())
        while page["more"]:
            page = self.ask(page["ticket"])
        result = self.finish(page,selected[0][1])
        self.assertEqual(result["deferred"],1)
        self.assertEqual(result["local_candidates"],0)
        self.assertTrue(self.p.step())

    def test_same_second_cancellation_is_evidence_and_long_lag_is_found(self):
        self.reviewed()
        for _ in range(16):
            self.sweep(115)
        self.client.rows.append(message(2))
        self.sweep(115)
        self.assertTrue(self.p.step())
        page = self.ask(self.wake())
        self.assertEqual(len(page["items"]),2)
        self.assertTrue(page["items"][0]["evidence_only"])
        self.assertTrue(page["items"][1]["recheck"])
        self.finish(page)
        self.assertFalse(self.tray.query("alerts",{})["items"])

    def test_cleanup_survives_a_locked_sqlite_and_rebuild_of_privacy_worker(self):
        ref = self.reviewed(True)
        self.replace()
        self.sweep()
        with patch.object(Digest,"_withdraw_review",side_effect=OSError("busy")):
            self.p.step()
        self.assertIn(ref,self.p.withdrawals)
        self.assertEqual(len(self.notes()),1)
        self.assertFalse(self.tray.query("daily",{})["items"])
        restarted = lab.Pipeline(self.feed,self.config,self.path,self.bound,
                                 factory=self.factory,timer=lambda:self.now)
        self.addCleanup(restarted.reader.media.close)
        self.d.pipeline = restarted
        restarted.step()
        self.assertFalse(restarted.withdrawals)
        self.assertFalse(self.notes())
        with self.assertRaises(ValueError):
            self.tray._store_review(ROOM,"1",NOW,"r1","","不要复活",lambda:True)

    def test_no_revocation_of_an_already_anonymised_system_notice(self):
        ref = self.queue(text=RECALL)
        self.replace()
        self.model.return_value = "有人撤回了一条消息"
        self.p.step()
        self.finish(self.ask(self.wake()))
        self.sweep()
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")
        self.assertEqual(self.notes()[0]["text"],"有人撤回了一条消息")

    def test_ambiguous_reconnect_pages_cannot_revoke_original(self):
        ref = self.reviewed()
        self.client.rows.extend(message(i) for i in range(2,51))
        self.client.rows.append(message(1,text=RECALL,source_type=10000))
        self.d.state.update(water={key(ROOM):NOW},gaps=[key(ROOM)])
        self.feed.last_ready = NOW
        self.sweep()
        self.assertFalse(self.d.state["water"])
        self.assertEqual(self.d.state["rows"][ref]["op"],"message.new")
        self.assertEqual(self.p.stats()["recovered_revokes"],0)
        self.assertEqual(self.p.stats()["recovered_new"],49)

    def test_earlier_online_page_never_retains_text_or_crosses_epoch(self):
        self.reviewed()
        self.client.rows.extend(message(i,text="独立的测试消息") for i in range(2,102))
        self.sweep()
        self.assertTrue(self.feed.windows)
        self.assertNotIn("独立的测试消息",str(self.feed.windows))
        self.assertNotIn("content",str(self.feed.windows))
        self.feed.epoch += 1
        self.client.rows=self.client.rows[:1]
        self.sweep()
        self.assertEqual(self.d.state["seq"],1)
        self.assertFalse(self.feed.windows)

    def test_scope_loss_during_cleanup_rolls_back_and_retries(self):
        self.reviewed()
        self.replace()
        self.sweep()
        self.bound.side_effect = [True,False]
        self.p._withdraw()
        self.assertEqual(self.p.stats()["withdrawal_pending"],1)
        self.assertEqual(len(self.notes()),1)
        self.bound.side_effect = None
        self.now += 10
        self.p._withdraw()
        self.assertEqual(self.p.stats()["withdrawal_pending"],0)
        self.assertFalse(self.notes())
