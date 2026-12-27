from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from digest import Digest, DAY


class TestDigest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "demo.sqlite"
        self.db = Digest(self.path)
        self.event = dict(event="message.new", sessionId="room", sessionType="group",
                          sourceName="sender", groupName="模拟群", timestamp=int(time.time()),
                          content="周一组会", rawid="123")

    def test_replay_revoke(self):
        self.assertTrue(self.db.ingest(self.event))
        self.assertFalse(Digest(self.path).ingest(self.event))
        self.assertFalse(self.db.ingest({"event": "message.revoke", "rawid": "123"}))
        self.assertFalse(self.db.ingest(self.event))
        self.assertFalse(self.db.query("alerts", {})["items"])
        self.assertEqual(self.db.query("daily", {})["total"], 0)

    def test_cursor(self):
        self.db.ingest(self.event)
        self.assertFalse(self.db.ingest(dict(self.event, rawid="2", content="天气好")))
        self.db.ingest(dict(self.event, rawid="3", content="截止了"))
        first = self.db.query("alerts", {"limit": 1})
        self.assertTrue(first["hasMore"])
        second = self.db.query("alerts", {"after": first["nextAfter"]})
        self.assertEqual(second["items"][0]["rawid"], "3")
        self.assertFalse(second["hasMore"])
        self.assertEqual(self.db.query("recent", {})["count"], 3)
        daily = self.db.query("daily", {"date": datetime.fromtimestamp(self.event["timestamp"]).date().isoformat()})
        self.assertEqual((daily["important"], daily["total"], daily["conversations"]), (2, 3, 1))
        self.assertEqual(self.db.query("memory", {"keyword":"组会"})["count"], 1)
        self.assertEqual(self.db.query("memory", {"keyword":"%' OR 1=1 --"})["count"], 0)

    def test_expiry(self):
        self.db.ingest(self.event)
        self.db.ingest(dict(self.event, rawid="2", content="日常"))
        with patch("digest.time.time", return_value=self.event["timestamp"] + 8 * DAY):
            self.assertEqual(self.db.query("recent", {})["count"], 1)
        with patch("digest.time.time", return_value=self.event["timestamp"] + 91 * DAY):
            self.assertEqual(self.db.query("recent", {})["count"], 0)

    def test_concurrent(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            self.assertEqual(sum(pool.map(self.db.ingest, [self.event]*12)), 1)

    def test_scrub(self):
        self.assertFalse(self.db.ingest(dict(self.event, content="紧急提醒 验证码 111222")))
        self.assertFalse(self.db.ingest(dict(self.event, timestamp=None)))
        self.assertTrue(self.db.ingest(dict(self.event, content="好"*500+"通知 https://example.com/abc")))
        excerpt = self.db.query("alerts", {})["items"][0]["text"]
        self.assertIn("通知", excerpt)
        self.assertNotIn("example.com", excerpt)
        self.assertLessEqual(len(excerpt), 182)

    def test_invalid(self):
        for op, params in [("alerts",{"after":-1}),("recent",{"limit":999}),("daily",{"date":"2026-02-30"}),
                           ("memory",{"keyword":[]}),("memory",{"after":0}),("other",{})]:
            with self.assertRaises(ValueError):
                self.db.query(op, params)


if __name__ == "__main__":
    unittest.main()
