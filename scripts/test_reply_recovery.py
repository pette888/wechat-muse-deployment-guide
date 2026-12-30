"""Synthetic events only. No SDK, account, saved history or network needed."""
import asyncio
import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location("reply_recovery", Path(__file__).with_name("reply_recovery.py"))
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)


def row(seq, mid, text="visible", **options):
    fields = dict(message_id=mid, seq=seq, display_text=text, display_text_ready=True,
                  visibility="public", transcript_surface="main_chat", role="assistant")
    p = dict(fields, session_id="inbox", is_thread=True, status="completed",
             chat_context={"chat_id": "inbox"}, chat_event_seq=seq, content="not the display")
    p.update(options)
    return dict(fields, event_name="message.assistant", payload=p)


class Link:
    def __init__(self):
        self.events, self.calls = [], []

    async def request(self, method, path, *, timeout):
        parsed = urlsplit(path)
        args = parse_qs(parsed.query)
        assert method == "GET" and parsed.path == "/chat/history"
        assert args["session_id"] == ["inbox"] and timeout > 0
        size = int(args["limit"][0])
        after = int(args["after_seq"][0]) if "after_seq" in args else None
        self.calls.append(after)
        rows = [e for e in self.events if after is None or e["seq"] > after]
        page = rows[-size:] if after is None else rows[:size]
        return dict(ok=True, status=200, response=dict(result=dict(chat_events=copy.deepcopy(page),
                                                                  has_more=len(rows) > size)))


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.link = Link()
        self.saved, self.posts, self.seen = {}, [], {}
        self.settings = SimpleNamespace(wechat_dir=Path("."), wechat_owner_ids={"me"}, muse_session_id="inbox")
        self.active_owner = "me"
        self.muse = SimpleNamespace(_session=self.link, connected=True, session_id="inbox")
        self.router = SimpleNamespace(outbound_seen=self.seen)
        self.wechat_logged_in = True
        self.outbound_queue = asyncio.Queue()
        self.recovery = rr.Recovery(self, self)

    def read_json(self, path):
        return copy.deepcopy(self.saved.get(path))

    def atomic_write_json(self, path, record):
        self.saved[path] = copy.deepcopy(record)

    def owner_provider(self):
        return self.active_owner

    @staticmethod
    def history_text(text):
        return text

    async def route_reply(self, event):
        p = event["payload"]
        key = "assistant:" + p["message_id"]
        assert key not in self.seen and p["session_id"] == "inbox"
        self.seen[key] = {"state": "sent"}
        self.posts.append((p["message_id"], p["display_text"]))

    async def sync(self):
        await self.recovery.sweep(self.link)

    async def test_first_run_skips_all_old_including_late_stream(self):
        self.link.events = [row(1, "previous"), row(777, "old-note", "private")]
        await self.sync()
        self.assertFalse(self.posts)
        self.assertNotIn("private", str(self.saved))
        self.assertNotIn("old-note", str(self.saved))
        self.assertNotIn("inbox", str(self.saved))
        self.recovery = rr.Recovery(self, self)
        for event in ("message.assistant", "delta.message_done", "delta.text_append"):
            self.assertFalse(self.recovery.allow_live(dict(event=event, payload=dict(message_id="old-note"))))
        await self.sync()
        self.assertEqual(self.link.calls, [None, 777])
        self.assertFalse(self.posts)

    async def test_gaps_repeat_reconnect_and_restart(self):
        await self.sync()
        self.link.events = [row(8, "a"), row(507, "b"), row(900, "a")]
        await self.sync()
        await self.sync()
        self.recovery = rr.Recovery(self, self)
        self.link.events.append(row(1200, "c"))
        await self.sync()
        self.assertEqual(self.posts, [("a", "visible"), ("b", "visible"), ("c", "visible")])
        self.assertEqual(self.recovery.record["after"], 1200)

    async def test_paging(self):
        await self.sync()
        self.link.events = [row(3 * i, str(i)) for i in range(1, rr.PAGE + 3)]
        await self.sync()
        self.assertEqual(self.link.calls, [None, 0, 3 * rr.PAGE])
        self.assertEqual(self.posts, [(str(i), "visible") for i in range(1, rr.PAGE + 3)])

    async def test_sending_and_ambiguous_never_repeat(self):
        await self.sync()
        for i, state in enumerate(("claimed", "sending", "ambiguous", "sent"), 1):
            self.link.events.append(row(i, state))
            self.seen["assistant:" + state] = dict(state=state)
        for name in ("claimed", "sending"):
            with self.assertRaises(ValueError):
                await self.sync()
            self.assertEqual(self.recovery.record["after"], 0)
            self.seen["assistant:" + name]["state"] = "ambiguous"
        await self.sync()
        self.assertFalse(self.posts)
        self.assertEqual(self.recovery.record["after"], 4)

    async def test_half_page_interrupted(self):
        await self.sync()
        self.link.events = [row(1, "one"), row(2, "two")]
        send = self.route_reply

        async def interrupt(event):
            await send(event)
            raise ConnectionError

        self.route_reply = interrupt
        with self.assertRaises(ConnectionError):
            await self.sync()
        self.recovery = rr.Recovery(self, self)
        self.route_reply = send
        await self.sync()
        self.assertEqual(self.posts, [("one", "visible"), ("two", "visible")])

    async def test_pending_can_finish_in_place_even_after_restart(self):
        await self.sync()
        self.link.events = [row(5, "first", display_text_ready=False), row(600, "next")]
        await self.sync()
        self.assertEqual(self.posts, [("next", "visible")])
        self.assertEqual(len(self.recovery.record["waiting"]), 1)
        self.recovery = rr.Recovery(self, self)
        self.link.events[0] = row(5, "first", "complete")
        await self.sync()
        self.assertEqual(self.posts[-1], ("first", "complete"))
        self.assertFalse(self.recovery.record["waiting"])
        await self.sync()
        self.assertEqual(len(self.posts), 2)

    async def test_only_visible_assistant_text(self):
        await self.sync()
        fields = (dict(visibility="private"), dict(status="failed"), dict(silent=True),
                  dict(role="user"), dict(transcript_surface="analysis"), dict(is_hidden=True))
        self.link.events = [row(i, str(i), **extra) for i, extra in enumerate(fields, 1)]
        self.link.events += [dict(row(21, "user"), event_name="message.user"),
                             dict(row(22, "tool"), event_name="tool.result"),
                             row(23, "blank", ""), row(24, "yes", "OK")]
        await self.sync()
        self.assertEqual(self.posts, [("yes", "OK")])

    async def test_bad_page_stops_before_first_send(self):
        await self.sync()
        for extra in (dict(session_id="elsewhere"), dict(chat_context={"chat_id": "wrong"}),
                      dict(message_id="conflict"), dict(is_thread=False), dict(chat_event_seq=99)):
            self.link.events = [row(1, "first"), row(2, "second", **extra)]
            with self.assertRaises(ValueError):
                await self.sync()
        self.link.events = [row(2, "new"), row(1, "old")]
        with self.assertRaises(ValueError):
            await self.sync()
        self.assertFalse(self.posts)
        self.assertEqual(self.recovery.record["after"], 0)

    async def test_index_lag_without_another_stream_event(self):
        await self.sync()
        task = asyncio.create_task(self.recovery.run())
        try:
            self.recovery.wake.set()
            for _ in range(30):
                await asyncio.sleep(0)
                if self.recovery.checks:
                    break
            self.assertEqual(self.recovery.checks, 1)
            self.link.events = [row(123, "delayed")]
            for _ in range(80):
                if self.posts:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(self.posts, [("delayed", "visible")])
            self.assertEqual(self.link.calls, [None, 0, 0])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_stalled_pagination_and_api_error_do_not_advance(self):
        self.link.events = [row(21, "old")]
        await self.sync()
        for response in (dict(status=503, ok=False),
                         dict(status=200, ok=True, response=dict(has_more=True, chat_events=[])),
                         dict(status=200, ok=True, response=dict(has_more=True, chat_events=self.link.events))):
            async def invalid(*a, **kw):
                return response
            self.link.request = invalid
            with self.assertRaises(ValueError):
                await self.sync()
        self.assertEqual(self.recovery.record["after"], 21)
        self.assertFalse(self.posts)

    async def test_busy_live_stream_refreshes_window(self):
        await self.sync()
        for i in range(100):
            self.assertTrue(self.recovery.allow_live(dict(event="delta.message_done", payload=dict(id=str(i)))))
        self.assertTrue(self.recovery.wake.is_set())

    async def test_binding_change_does_not_reset_position(self):
        await self.sync()
        self.settings.wechat_owner_ids = {"other"}
        self.active_owner = "other"
        with self.assertRaises(ValueError):
            rr.Recovery(self, self)
        self.assertFalse(self.posts)

    async def test_offline_or_replaced_link_stays_pending(self):
        await self.sync()
        self.link.events = [row(1, "todo")]
        self.wechat_logged_in = False
        self.assertFalse(self.recovery.allow_live(dict(event="delta.message_done", payload={})))
        with self.assertRaises(ConnectionError):
            await self.sync()
        self.wechat_logged_in = True
        self.muse._session = Link()
        with self.assertRaises(ValueError):
            await self.sync()
        self.assertEqual(self.recovery.record["after"], 0)
        self.muse._session = self.link
        await self.sync()
        self.assertEqual(self.posts, [("todo", "visible")])

    async def test_retry_read_after_transport_recovers_without_new_message(self):
        await self.sync()
        self.link.events = [row(1, "lost")]
        original = self.link.request
        called = asyncio.Event()

        async def broken(*a, **kw):
            self.link.request = original
            called.set()
            raise TimeoutError

        self.link.request = broken
        t = asyncio.create_task(self.recovery.run())
        try:
            self.recovery.wake.set()
            await asyncio.wait_for(called.wait(), 1)
            self.assertEqual(self.recovery.record["after"], 0)
            self.recovery.wake.set()
            for _ in range(60):
                await asyncio.sleep(0)
                if self.recovery.status == "ready":
                    break
            self.assertEqual(self.posts, [("lost", "visible")])
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
