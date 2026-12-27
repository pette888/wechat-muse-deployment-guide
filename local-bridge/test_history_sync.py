"""Synthetic data only. Never start Alpha or access a user account."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from alpha_client import AlphaError
from history_sync import HistorySync


def sample(cursor, more=False, value="synthetic-only"):
    return dict(messages=[] if value is None else [{"content": value}],
                sync={"hasMore": more, "nextSince": cursor})


class Fake:
    account = "test-only"

    def __init__(self):
        self.sessions = {0: {"sessions": [{"username":"room-one"}], "hasMore":False}}
        self.batches = {("room-one", 0):sample(11, True), ("room-one", 11):sample(12)}
        self.calls = []

    def query(self, op, params):
        if op == "sessions":
            assert params["limit"] == 200 and params["order"] == "desc"
            return self.sessions[params["offset"]]
        assert op == "chatlab_messages" and params["limit"] == 500
        pair = (params["talker"], params["since"])
        self.calls.append(pair)
        value = self.batches.get(pair, sample(pair[1], value=None))
        if isinstance(value, Exception):
            raise value
        return value


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.stop = threading.Event()
        self.api = Fake()
        self.verify = Mock(return_value=None)
        self.args = (self.api, self.verify, self.folder, self.stop)
        self.room = {"talker":"room-one"}
        self.sync = self.new()

    def new(self):
        return HistorySync(*self.args, codec=lambda raw, salt, decrypt:raw[::-1])

    def test_incremental(self):
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.sync.run(), dict(state="done", sessions=1, errors=0, pages=2))
        self.assertGreaterEqual(self.verify.call_count, 3)
        self.assertEqual(self.sync.read(self.room)["nextOffset"], 1)
        self.assertFalse(self.sync.read(dict(self.room,offset=1))["hasMore"])
        self.assertEqual(self.sync.run()["pages"], 2)
        self.assertEqual(self.api.calls[-1], ("room-one",12))
        self.api.batches["room-one",12] = sample("30",value="new")
        fresh = self.new()
        self.assertEqual(fresh.status()["pages"], 2)
        self.assertEqual(fresh.run()["pages"], 3)
        result = fresh.read(dict(self.room,offset=2))
        self.assertEqual(result["data"], sample("30",value="new"))
        self.assertIsNone(result["nextOffset"])
        self.assertNotIn(b"room-one", fresh.path.read_bytes())

    def test_sessions_and_resume(self):
        self.api.sessions[0].update(hasMore=True, nextOffset=1)
        self.api.sessions[1] = {"items":[{"session_id":"room-one"}, {"id":"room-two"}],
                                "hasMore":False}
        self.api.batches["room-one",11] = AlphaError("HTTP_500")
        self.assertEqual(self.sync.run(), dict(state="partial", sessions=1, pages=1, errors=1))
        self.assertFalse(self.sync.read(self.room)["hasMore"])
        self.api.batches["room-one",11] = sample(12)
        self.api.calls.clear()
        self.assertEqual(self.new().run(), dict(state="done",sessions=2, pages=2, errors=0))
        self.assertEqual(self.api.calls, [("room-one",11), ("room-two",0)])

    def test_reject_bad_batches(self):
        for bad in [sample(0,True), sample(-1), sample(7,True,None), {"messages":[]},
                    dict(sample(1),error="fake"), {"sync":{"hasMore":False}}]:
            self.api.batches["room-one",0] = bad
            self.assertEqual(self.sync.run()["errors"], 1)
            self.assertEqual(self.sync.status()["pages"], 0)
        with self.assertRaisesRegex(AlphaError, "HISTORY_NOT_FOUND"):
            self.sync.read(self.room)

    def test_directory_snapshot_and_global_errors(self):
        self.api.sessions[0].update(hasMore=True, nextOffset=1)
        self.api.sessions[1] = {"items":[{"username":"room-two"}], "hasMore":False}
        self.api.query = Mock(wraps=self.api.query)
        for code in ("HTTP_401","HTTP_403","HTTP_423","OFFLINE"):
            self.api.query.reset_mock()
            self.api.batches["room-one",0] = AlphaError(code)
            self.assertEqual(self.sync.run(),dict(state="error", errors=1, sessions=0, pages=0))
            self.assertEqual([c.args[0] for c in self.api.query.call_args_list],
                             ["sessions", "sessions", "chatlab_messages"])

    def test_retry_oversized_page(self):
        self.api.query = Mock(side_effect=[self.api.sessions[0], AlphaError("TOO_LARGE"),
                                           sample(42)])
        self.assertEqual(self.sync.run()["pages"],1)
        self.assertEqual(self.api.query.call_args.args[1],
                         dict(talker="room-one", since=0, limit=250))

    def test_cancel_before_commit(self):
        def abort(raw, salt, decrypt):
            self.stop.set()
            return b"test"
        self.sync.codec = abort
        self.assertEqual(self.sync.run(), dict(state="stopped", sessions=0, pages=0, errors=0))
        self.assertEqual(self.api.calls, [("room-one",0)])
        self.assertEqual(self.sync.run()["state"], "stopped")
        self.stop.clear()
        self.assertEqual(self.new().run()["pages"], 2)

    def test_no_bypass(self):
        self.verify.return_value = False
        self.assertEqual(self.sync.run()["state"], "error")
        self.assertFalse(self.sync.path.exists())
        self.verify.return_value = True
        self.sync.run()
        for params in [{}, {"talker":1}, dict(self.room,offset=True),
                       dict(self.room,offset=-1), dict(self.room,account="other")]:
            with self.assertRaisesRegex(AlphaError, "BAD_REQUEST"):
                self.sync.read(params)
        self.api.account = "other"
        with self.assertRaises(AlphaError):
            self.sync.read(self.room)
        with self.assertRaises(AlphaError):
            self.new().read(self.room)

    def test_space(self):
        with patch("history_sync.shutil.disk_usage",return_value=Mock(free=512 << 20)):
            self.assertEqual(self.sync.run()["state"], "low_disk")
        self.assertFalse(self.sync.path.exists())

    def test_codec_failure(self):
        self.sync.codec = Mock(side_effect=RuntimeError("synthetic-only"))
        self.assertEqual(self.sync.run()["pages"],0)
        self.assertNotIn("synthetic-only",str(self.sync.status()))
        self.new().run()
        with self.assertRaisesRegex(AlphaError,"^HISTORY_READ_FAILED$"):
            self.sync.read(self.room)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_windows_dpapi(self):
        sync = HistorySync(*self.args)
        self.assertEqual(sync.run()["pages"],2)
        self.assertEqual(HistorySync(*self.args).read(self.room)["data"], sample(11,True))
        self.assertNotIn(b"synthetic-only",sync.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
