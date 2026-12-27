"""Synthetic history pages only. Reuse the V3 fake client's cursor contract."""
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

from alpha_client import AlphaError
from history_sync import HistorySync
from test_history_sync import Fake, sample


class TestHistoryPacing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stop = threading.Event()
        self.verify = Mock(return_value=True)
        self.api = Fake()
        self.args = self.api, self.verify, tmp.name, self.stop
        self.directory = self.api.sessions[0]
        self.worker = self.new()

    def new(self):
        return HistorySync(*self.args, codec=lambda buf, salt, decrypt:buf[::-1])

    def test_retry_only_failing_page_and_commit_once(self):
        self.api.query = Mock(side_effect=[self.directory, sample(11, True),
            AlphaError("HTTP_503"), AlphaError("HTTP_503"), sample(12)])
        with patch.object(self.stop, "wait", return_value=False) as wait:
            self.assertEqual(self.worker.run(), dict(state="done", sessions=1, pages=2, errors=0))
            self.assertEqual(wait.call_args_list, [call(0.15)]*3 + [call(1), call(2)])
        requests = self.api.query.call_args_list
        self.assertEqual(requests[2:], [call("chatlab_messages",
                         dict(talker="room-one", since=11, limit=500))]*3)
        self.assertEqual(self.verify.call_count, len(requests) + 1)
        self.assertEqual(self.worker.read({"talker":"room-one", "offset":1})["data"], sample(12))

    def test_retry_catalog_without_restarting(self):
        directory = dict(self.directory, hasMore=True, nextOffset=1)
        self.api.query = Mock(side_effect=[directory, AlphaError("HTTP_429"),
                               {"items":[], "hasMore":False}, sample(10)])
        with patch.object(self.stop, "wait", return_value=False):
            self.assertEqual(self.worker.run()["state"], "done")
        self.assertEqual(self.api.query.call_args_list[1:3],
                         [call("sessions", dict(limit=200, offset=1, order="desc"))]*2)

    def test_exhaustion_preserves_v3_checkpoint(self):
        self.api.query = Mock(side_effect=[self.directory, sample(11,True)] +
                                         [AlphaError("HTTP_503") for _ in range(4)])
        with patch.object(self.stop, "wait", return_value=False) as wait:
            self.assertEqual(self.worker.run(), dict(state="error", sessions=0, pages=1, errors=1))
            self.assertEqual(wait.call_args_list[-3:], [call(1),call(2),call(4)])
            self.assertEqual(self.api.query.call_count, 6)
            self.api.query = Mock(side_effect=[self.directory, sample(12)])
            self.assertEqual(self.new().run()["pages"], 2)
            self.assertEqual(self.api.query.call_args.args[1]["since"], 11)

    def test_release_foreground(self):
        self.worker.foreground.set()
        self.api.query = Mock(wraps=self.api.query)
        def release(delay):
            if delay == 0.1:
                self.assertFalse(self.api.query.called)
                self.worker.foreground.clear()
            return False
        with patch.object(self.stop, "wait", side_effect=release) as wait:
            self.assertEqual(self.worker.run()["state"], "done")
            self.assertIn(call(0.1),wait.call_args_list)

    def test_busy_room_does_not_block_other_checkpoints(self):
        rooms={"sessions":["room-one","room-two"],"hasMore":False}
        self.api.query=Mock(side_effect=[rooms,sample(11,True)]+[AlphaError("HTTP_503") for _ in range(4)]
                                       +[sample(22),rooms,sample(12),sample(22,value=None)])
        with patch.object(self.stop,"wait",return_value=False):
            self.assertEqual(self.worker.run(),dict(state="partial",sessions=1,pages=2,errors=1))
            self.assertEqual(self.worker.last_error,"HTTP_503")
            self.assertEqual(self.new().run(),dict(state="done",sessions=2,pages=3,errors=0))
        calls=self.api.query.call_args_list
        self.assertEqual([c.args[1]["limit"] for c in calls[2:6]],[500,125,31,7])
        self.assertEqual([c.args[1]["since"] for c in calls[2:6]],[11]*4)
        self.assertEqual([c.args[1]["since"] for c in calls[-2:]],[11,22])

    def test_global_busy_pauses_instead_of_scanning_all_rooms(self):
        rooms={"sessions":["one","two","three"],"hasMore":False}
        self.api.query=Mock(side_effect=[rooms]+[AlphaError("HTTP_503") for _ in range(8)])
        with patch.object(self.stop,"wait",return_value=False):
            self.assertEqual(self.worker.run(),dict(state="error",sessions=0,pages=0,errors=2))
        self.assertEqual(self.api.query.call_count,9)

    def test_stop_interrupts_foreground_or_backoff(self):
        real_wait = self.stop.wait
        for delay in (0.1, 1):
            with self.subTest(delay=delay):
                self.stop.clear()
                self.worker.foreground.clear()
                if delay == 0.1:
                    self.worker.foreground.set()
                self.api.query = Mock(side_effect=AlphaError("HTTP_503"))
                entered = threading.Event()
                def wait(seconds):
                    if seconds == delay:
                        entered.set()
                        return real_wait(3)
                    return False
                with patch.object(self.stop, "wait", side_effect=wait):
                    thread = threading.Thread(target=self.worker.run, daemon=True)
                    thread.start()
                    try:
                        self.assertTrue(entered.wait(2))
                    finally:
                        self.stop.set()
                        thread.join(1)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(self.worker.status()["state"], "stopped")
                self.assertEqual(self.api.query.call_count, 0 if delay == 0.1 else 1)

    def test_recheck_owner_before_retry(self):
        self.verify.side_effect = [True,True,False]
        self.api.query = Mock(side_effect=AlphaError("HTTP_502"))
        with patch.object(self.stop,"wait",return_value=False):
            self.assertEqual(self.worker.run()["state"], "error")
        self.assertEqual(self.api.query.call_count, 1)


if __name__ == "__main__":
    unittest.main()
