"""Offline check with the installed 0.5.1 queue, router, subscription and ledger."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from wechat_muse_bridge import runtime
from wechat_muse_bridge.ilink_client import IlinkSession
from wechat_muse_bridge.storage import atomic_write_json, read_json


fixtures = runpy.run_path(str(Path(__file__).with_name("test_reply_recovery.py")))
rr, row = fixtures["rr"], fixtures["row"]


class Stream(fixtures["Link"]):
    status = 200

    def __init__(self):
        super().__init__()
        self.chunks = asyncio.Queue()

    @asynccontextmanager
    async def stream_http(self, method, path, *args, **kwargs):
        assert method == "POST" and path == "/chat/subscribe"
        yield self

    async def __aiter__(self):
        while True:
            value = await self.chunks.get()
            if value is None:
                return
            yield (json.dumps(dict(type="event", event="message.assistant", seq=value["seq"],
                                   payload=value["payload"])) + "\n").encode()


async def check(directory):
    sys.addaudithook(offline)
    cfg = runtime.Settings.from_env(dict(BRIDGE_STATE_DIR=str(directory), WECHAT_OWNER_IDS="me",
                                         MUSE_BACKEND="gadget", MUSE_SESSION_ID="inbox",
                                         DEVICE_TOOLS="off", MCP_ENABLED="off", PUSH_PORT="0"))
    cfg.ensure_directories()
    state = cfg.wechat_dir
    atomic_write_json(state / "session.json", IlinkSession("fixture", "test", cfg.wechat_api_base_url,
                                                          suggested_owner_id="me").to_dict())
    atomic_write_json(state / "contexts.json", {"me": {"context_token": "example"}})
    atomic_write_json(state / "active_owner.json", {"owner_id": "me"})
    previous = row(10, "previous", "old report")
    atomic_write_json(state / rr.STATE, rr.baseline("inbox", "me", [previous]))
    atomic_write_json(state / "outbound_seen.json", {"assistant:unknown": {"state": "sending"}})
    attempts, sent = [], []
    links = asyncio.Queue()

    class Api:
        def __init__(self, *, token, **kwargs):
            self.token = token

        async def get_updates(self, cursor):
            await asyncio.Event().wait()

        async def send_message(self, message):
            assert message["to_user_id"] == "me"
            text = message["item_list"][0]["text_item"]["text"]
            attempts.append((text, message["client_id"]))
            if text == "offline" and len(attempts) == 1:
                raise httpx.ConnectTimeout("before write")
            sent.append(text)
            if text == "uncertain":
                raise httpx.ReadTimeout("response lost")
            return {"ret": 0}

        async def close(self):
            pass

    def client(settings):
        muse = runtime.MuseClient(credentials_dir=settings.muse_credentials_dir, session_id="inbox",
                                  reconnect_base_s=0.01, reconnect_max_s=0.02)

        async def connect():
            muse._session = link = await links.get()
            return None, SimpleNamespace(vm_id="fixture", name="test"), asyncio.Event(), link, None

        muse._connect_once = connect
        return muse

    def ledger(mid):
        return read_json(state / "outbound_seen.json", {}).get("assistant:" + mid, {}).get("state")

    def ready(checks):
        h = read_json(directory / "heartbeat.json", {})
        return h.get("reply_history") == "ready" and h.get("reply_checks", 0) >= checks

    async def wait(predicate):
        for _ in range(800):
            if service.done():
                raise AssertionError(f"service stopped: {service.result()}")
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("fixture deadline")

    with patch.object(runtime, "IlinkApi", Api), patch.object(runtime, "make_muse_client", client), \
            patch.object(runtime, "HEARTBEAT_INTERVAL_S", 0.02), patch.object(runtime, "configure_logging"):
        stop = asyncio.Event()
        service = asyncio.create_task(rr.run_service(cfg, stop_event=stop))
        try:
            one = Stream()
            one.events = [previous]
            one.chunks.put_nowait(previous)
            links.put_nowait(one)
            await wait(lambda: ready(1))
            assert sent == []
            one.chunks.put_nowait(None)
            second = Stream()
            missing = row(502, "missed", "offline")
            second.events = [previous, missing, row(503, "unknown"), row(504, "amb", "uncertain")]
            links.put_nowait(second)
            await wait(lambda: bool(attempts))
            second.chunks.put_nowait(missing)
            await wait(lambda: ledger("amb") == "ambiguous" and ready(2))
            assert attempts[0] == attempts[1] and sent == ["offline", "uncertain"]
            assert ledger("missed") == "sent" and ledger("unknown") == "ambiguous"
            second.chunks.put_nowait(None)
            third = Stream()
            third.events = second.events + [row(510, "new", "new reply")]
            third.chunks.put_nowait(missing)
            third.chunks.put_nowait(third.events[-1])
            links.put_nowait(third)
            await wait(lambda: ready(3) and ledger("new") == "sent")
            third.chunks.put_nowait(row(520, "live", "live"))
            await wait(lambda: ledger("live") == "sent")
            assert sent == ["offline", "uncertain", "new reply", "live"]
            assert len(attempts) == 5 and ledger("previous") is None
            assert read_json(state / rr.STATE)["after"] == 510
        finally:
            stop.set()
            assert await asyncio.wait_for(service, 5) == 0
        assert not any(t.get_name() == "reply-history" for t in asyncio.all_tasks())


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("network disabled")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(check(Path(tmp)))
    print("OK: two reconnects, duplicate stream, connect timeout, lost response, live delivery")
