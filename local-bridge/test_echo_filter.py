"""Offline regression tests for filtering assistant replies from digest queries."""
import hashlib
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from digest import Digest
from echo_filter import EchoFilter


ROOM = "fixture-assistant"
OTHER = "fixture-classmate"
ME = "fixture-user"
OLD = "123"


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


class EchoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "fixture.sqlite"
        self.ts = int(time.time()) - 120
        self.day = datetime.fromtimestamp(self.ts).date().isoformat()
        self.lookup = Mock()

    def open_filtered(self):
        echo = EchoFilter(fingerprint(ROOM), fingerprint(OLD), self.lookup)
        return Digest(self.path, echo=echo)

    def event(self, rawid, room=ROOM, **kw):
        return dict(dict(event="message.new", rawid=rawid, sessionType="private",
                         sessionId=room, sourceName="琉璃", timestamp=self.ts,
                         content="模拟日报，明天提交作业"), **kw)

    def row(self, rawid, sender, **kw):
        return dict(dict(server_id=rawid, sender_id=sender,
                         sent_at_unix_ms=str(self.ts * 1000)), **kw)

    def query_all(self, db):
        return {op: db.query(op, {"date": self.day} if op == "daily" else {})
                for op in ("alerts", "recent", "daily", "memory")}

    def test_exact_sender_not_name_content_or_timestamp(self):
        db = self.open_filtered()
        # Identical content, name, room and timestamp. Only server_id identifies a row.
        self.lookup.return_value = {"items": [self.row("201", ROOM), self.row("202", ME)]}
        self.assertFalse(db.ingest(self.event("201")))
        self.lookup.assert_called_with(ROOM, self.ts)
        self.assertTrue(db.ingest(self.event("202")))
        self.assertFalse(db.ingest(self.event("202")))
        for page in self.query_all(db).values():
            self.assertEqual([r["rawid"] for r in page["items"]], ["202"])

    def test_stream_suppresses_tray_and_all_four_surfaces(self):
        from live import Service
        api=Mock(account="fixture")
        notify=Mock()
        bridge=Service(api,self.open_filtered(),self.path.parent,Mock(),notify)
        self.addCleanup(bridge.media.close)
        self.lookup.return_value={"items":[self.row("701", ROOM)]}
        def stream(stop):
            yield self.event("701")
            stop.set()
        api.stream.side_effect=stream
        bridge.stream()
        notify.assert_not_called()
        state=bridge.status()
        self.assertTrue(state["echoFilter"])
        self.assertEqual((state["echoSkipped"],state["echoUnresolved"]),(1,0))
        self.assertGreater(state["lastEvent"],0)
        for op in ("daily","memory","alerts","recent"):
            self.assertEqual(bridge.answer("t",{"id":"t","type":op})["count"],0)

    def test_same_name_and_forwarded_report_elsewhere(self):
        db = self.open_filtered()
        self.lookup.side_effect = AssertionError("unrelated session must not trigger lookup")
        self.assertTrue(db.ingest(self.event("203", OTHER)))
        self.assertTrue(db.ingest(self.event("204", "fixture@chatroom",
                                              groupName="琉璃", sessionType="group", sourceName=ROOM)))
        self.assertEqual(db.query("alerts", {})["count"], 2)
        self.lookup.assert_not_called()

    def test_renaming_assistant_does_not_bypass_filter(self):
        db = self.open_filtered()
        self.lookup.return_value = {"items": [self.row("205", ROOM)]}
        self.assertFalse(db.ingest(self.event("205", sourceName="模拟新备注", content="今天开会")))
        self.assertEqual(db.query("recent", {})["count"], 0)

    def test_known_report_replay_does_not_need_a_lookup(self):
        db = self.open_filtered()
        self.lookup.return_value = {"items": [self.row(OLD, ME)]}
        self.assertFalse(db.ingest(self.event(OLD)))
        self.lookup.assert_not_called()
        self.assertEqual(db.query("recent", {})["count"], 0)

    def test_time_and_ambiguous_server_id(self):
        db = self.open_filtered()
        self.lookup.return_value = {"items": [self.row("211", ME, sent_at_unix_ms=str((self.ts-1)*1000))]}
        self.assertFalse(db.ingest(self.event("211")))
        self.lookup.return_value = {"items": [self.row("212", ME), self.row("212", ROOM)]}
        self.assertFalse(db.ingest(self.event("212")))
        self.lookup.return_value = {"messages": [self.row(213, ME, sent_at_unix_ms=str(self.ts*1000+999))]}
        self.assertTrue(db.ingest(self.event("213")))
        self.assertEqual([m["rawid"] for m in db.query("recent", {})["items"]], ["213"])

    def test_bound_lookup_checks_owner_and_account_and_preserves_client_timeout(self):
        mock_api = Mock(account="fixture", timeout=155)
        verify = Mock(return_value=False)
        cfg = '{"roomHash":"%s","rawHash":"%s"}' % (fingerprint(ROOM), fingerprint(OLD))
        with patch("echo_filter.Path.exists", return_value=True), patch("echo_filter.read_small", return_value=cfg):
            echo = EchoFilter.load(self.path.parent, mock_api, verify)
        db = Digest(self.path, echo=echo)
        self.assertFalse(db.ingest(self.event("221")))
        mock_api.query.assert_not_called()
        verify.return_value = True
        mock_api.query.return_value = {"items": [self.row("222", ME)]}
        self.assertTrue(db.ingest(self.event("222")))
        mock_api.query.assert_called_once_with("messages", {"talker": ROOM, "start": self.ts,
                                                            "end": self.ts, "limit": 50})
        self.assertEqual(mock_api.timeout, 155)
        mock_api.account = "different"
        self.assertFalse(db.ingest(self.event("223")))
        mock_api.query.assert_called_once()

    def test_unknown_missing_or_failed_lookup_only_skips_bound_room(self):
        for i, result in enumerate((
                {"items": []}, {"items": [self.row("999", ME)]},
                {"items": [self.row("302", "")]}, {"items": [{"server_id": "303"}]},
                {"items": None}, None, OSError("offline"))):
            with self.subTest(case=i):
                db = self.open_filtered()
                self.lookup.side_effect = result if isinstance(result, Exception) else None
                self.lookup.return_value = result
                self.assertFalse(db.ingest(self.event(str(300 + i))))
                self.assertTrue(db.ingest(self.event(str(400 + i), OTHER)))
        self.assertEqual({r["talker"] for r in db.query("recent", {})["items"]}, {OTHER})

    def test_legacy_report_is_hidden_but_retained(self):
        legacy = Digest(self.path)
        self.assertTrue(legacy.ingest(self.event(OLD)))
        self.assertTrue(legacy.ingest(self.event("501", OTHER, content="周五组会")))
        self.assertTrue(legacy.ingest(self.event("502", content="请确认出席")))
        self.assertEqual(legacy.query("recent", {})["count"], 3)
        for _ in range(2):
            db = self.open_filtered()
            pages = self.query_all(db)
            for page in pages.values():
                self.assertEqual({m["rawid"] for m in page["items"]}, {"501", "502"})
            daily = pages["daily"]
            self.assertEqual((daily["total"], daily["important"], daily["conversations"]), (2, 2, 2))
            self.assertEqual(sum(daily["categories"].values()), 2)
            self.assertNotIn("截止与提交", daily["categories"])
            self.assertEqual(db.query("memory", {"keyword": "模拟日报"})["count"], 0)
        with closing(sqlite3.connect(self.path)) as conn:
            row = conn.execute("SELECT text FROM notes WHERE rawid=? AND talker=?", (OLD, ROOM)).fetchone()
        self.assertEqual(row[0], self.event(OLD)["content"])
        self.lookup.assert_not_called()

    def test_legacy_rawid_alone_is_insufficient(self):
        legacy = Digest(self.path)
        self.assertTrue(legacy.ingest(self.event(OLD, OTHER)))
        db = self.open_filtered()
        for page in self.query_all(db).values():
            self.assertEqual(page["items"][0]["rawid"], OLD)

    def test_hidden_only_no_phantom_daily_stats_or_backwards_cursor(self):
        legacy = Digest(self.path)
        legacy.ingest(self.event(OLD))
        last = legacy.query("recent", {})["nextAfter"]
        db = self.open_filtered()
        pages = self.query_all(db)
        for page in pages.values():
            self.assertEqual(page["items"], [])
            self.assertFalse(page["hasMore"])
        day = pages["daily"]
        self.assertEqual((day["total"], day["important"], day["conversations"], day["categories"]),
                         (0, 0, 0, {}))
        for op in ("alerts", "recent"):
            self.assertEqual(pages[op]["nextAfter"], last)
            self.assertEqual(db.query(op, {"after": last + 200})["nextAfter"], last + 200)

    def test_filter_before_limit_and_offset(self):
        legacy = Digest(self.path)
        for rawid in ("601", OLD, "602", "603"):
            legacy.ingest(self.event(rawid))
        db = self.open_filtered()
        for op in ("alerts", "recent"):
            first = db.query(op, {"limit": 1})
            self.assertTrue(first["hasMore"])
            self.assertEqual(first["items"][0]["rawid"], "601")
            second = db.query(op, {"after": first["nextAfter"], "limit": 2})
            self.assertFalse(second["hasMore"])
            self.assertEqual([r["rawid"] for r in second["items"]], ["602", "603"])
        for op, arg in (("daily", {"date": self.day}), ("memory", {"keyword": "模拟日报"})):
            first = db.query(op, dict(arg, limit=2))
            self.assertTrue(first["hasMore"])
            second = db.query(op, dict(arg, offset=first["nextOffset"], limit=2))
            self.assertFalse(second["hasMore"])
            self.assertEqual([r["rawid"] for r in first["items"] + second["items"]], ["603", "602", "601"])

    def test_hidden_tail_advances_cursor_and_future_records_are_seen(self):
        legacy = Digest(self.path)
        legacy.ingest(self.event("701", OTHER))
        legacy.ingest(self.event(OLD))
        last = legacy.query("recent", {})["nextAfter"]
        db = self.open_filtered()
        for op in ("alerts", "recent"):
            page = db.query(op, {"limit": 1})
            self.assertEqual([r["rawid"] for r in page["items"]], ["701"])
            self.assertFalse(page["hasMore"])
            self.assertEqual(page["nextAfter"], last)
        self.assertTrue(db.ingest(self.event("702", OTHER)))
        for op in ("alerts", "recent"):
            page = db.query(op, {"after": last})
            self.assertEqual([r["rawid"] for r in page["items"]], ["702"])
            self.assertGreater(page["nextAfter"], last)

    def test_revoke_remains_effective_even_if_lookup_fails(self):
        db = self.open_filtered()
        self.lookup.return_value = {"items": [self.row("801", ME)]}
        self.assertTrue(db.ingest(self.event("801")))
        self.lookup.reset_mock()
        self.lookup.side_effect = OSError("offline")
        self.assertFalse(db.ingest(self.event("801", event="message.revoke")))
        self.lookup.assert_not_called()
        self.assertEqual(db.query("recent", {})["count"], 0)
        self.lookup.side_effect = None
        self.assertFalse(db.ingest(self.event("801")))
        self.assertEqual(db.query("alerts", {})["count"], 0)


if __name__ == "__main__":
    unittest.main()
