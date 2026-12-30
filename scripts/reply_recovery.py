"""Resume the pinned single-owner Gadget bridge without a second sender."""
import asyncio
import hashlib
import logging
import re
from urllib.parse import urlencode

LOG = logging.getLogger(__name__)
PAGE = 50
STATE = "reply-position.json"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("unexpected reply history or binding")


def message_id(row):
    payload = row["payload"]
    mid = row.get("message_id") or payload.get("message_id")
    require(isinstance(mid, str) and 0 < len(mid) <= 512 and mid == mid.strip()
            and all(d.get("message_id", mid) == mid for d in (row, payload)))
    return mid


def validate(row, sid, previous):
    payload, seq = row["payload"], row["seq"]
    require(type(payload) is dict and type(seq) is int and seq > previous)
    ids = []
    for d in (row, payload):
        ids.extend(d[k] for k in ("session_id", "sessionId") if k in d)
        ctx = d.get("chat_context") or {}
        require(ctx.get("chat_id", sid) == sid and d.get("is_thread", True) is True
                and d.get("chat_event_seq", seq) == seq and d.get("seq", seq) == seq)
    require(ids and all(i == sid for i in ids))
    if row.get("event_name") == "message.assistant":
        message_id(row)
    return seq


async def history(link, sid, after=None, limit=PAGE):
    args = dict(session_id=sid, limit=limit)
    if after is not None:
        args["after_seq"] = after
    res = await link.request("GET", "/chat/history?" + urlencode(args), timeout=12)
    require(res.get("ok") is True and res.get("status") == 200)
    body = res["response"]
    page = body.get("result", body)
    require(all(not d.get("error") and d.get("session_id", sid) == sid for d in (body, page)))
    rows, more = page["chat_events"], page["has_more"]
    require(type(rows) is list and len(rows) <= limit and type(more) is bool and (rows or not more))
    previous = after or 0
    for row in rows:
        previous = validate(row, sid, previous)
    return rows, more


def baseline(sid, owner, rows):
    last = 0
    excluded = []
    for row in rows:
        last = validate(row, sid, last)
        if row.get("event_name") == "message.assistant":
            excluded.append(digest(message_id(row)))
    return dict(route=digest(sid + "\0" + owner), after=last, excluded=excluded, waiting={})


def final_text(row):
    """None means still composing. An empty string means do not forward."""
    p = row["payload"]
    if (row.get("event_name") != "message.assistant" or p.get("is_thread") is not True
            or p.get("event_name", "message.assistant") != "message.assistant"
            or p.get("status") in ("cancelled", "canceled", "failed", "aborted", "deleted")):
        return ""
    for d in (row, p):
        if (d.get("role") != "assistant" or d.get("visibility") != "public"
                or d.get("transcript_surface") != "main_chat" or d.get("agent_id")
                or d.get("hidden") or d.get("is_hidden") or d.get("silent")
                or d.get("deleted") or d.get("retracted")):
            return ""
    if p.get("status") != "completed" or any(d.get("display_text_ready") is not True for d in (row, p)):
        return None
    text = row.get("display_text")
    if not isinstance(text, str) or not text.strip() or text != p.get("display_text"):
        return ""
    return text


def check_state(record, sid, owner):
    require(record["route"] == digest(sid + "\0" + owner)
            and type(record["after"]) is int and record["after"] >= 0
            and type(record["excluded"]) is list and type(record["waiting"]) is dict)
    for seq in record["waiting"]:
        require(seq.isdecimal() and 0 < int(seq) <= record["after"])
    for item in [*record["excluded"], *record["waiting"].values()]:
        require(re.fullmatch("[a-f0-9]{64}", item))
    return record


class Recovery:
    def __init__(self, bridge, store):
        self.bridge = bridge
        self.muse = bridge.muse
        self.sid = self.muse.session_id
        self.owner, = bridge.settings.wechat_owner_ids
        require(self.sid == bridge.settings.muse_session_id and self.owner == bridge.active_owner)
        self.path = bridge.settings.wechat_dir / STATE
        require(not self.path.is_symlink())
        self.store = store
        self.record = store.read_json(self.path)
        require(self.record is not None or not self.path.exists())
        if self.record is not None:
            check_state(self.record, self.sid, self.owner)
        self.wake = asyncio.Event()
        self.status = "connecting"
        self.recovered = self.live_count = self.checks = 0

    def save(self, record):
        if self.record != record:
            self.store.atomic_write_json(self.path, record)
            self.record = record

    def connected(self, link):
        return self.muse.connected and link is self.muse._session and self.muse.session_id == self.sid

    def allow_live(self, event):
        if event.get("event") not in ("message.assistant", "delta.message_done", "delta.text_append"):
            return True
        p, raw = event.get("payload") or {}, event.get("raw") or {}
        mid = p.get("message_id") or raw.get("message_id") or p.get("id")
        if self.record is not None:
            if isinstance(mid, str) and digest(mid) in self.record["excluded"]:
                return False
            seq = p.get("chat_event_seq")
            if type(seq) is int and 0 < seq <= self.record["after"] and str(seq) not in self.record["waiting"]:
                return False
        if event.get("event") != "delta.text_append":
            if self.record is not None and (not self.bridge.wechat_logged_in or not self.bridge.owner_provider()):
                self.wake.set()
                return False
            self.live_count += 1
            # Refresh long before the upstream 2,000-entry delivery ledger rolls over.
            if self.live_count == 100:
                self.wake.set()
        return True

    async def relay(self, link, row, text):
        bridge = self.bridge
        mid = message_id(row)
        key = "assistant:" + mid
        seen = bridge.router.outbound_seen
        fresh = seen.get(key) is None
        if fresh:
            if not (self.connected(link) and bridge.wechat_logged_in
                    and bridge.owner_provider() == self.owner):
                raise ConnectionError("owner not ready")
            text = bridge.history_text(text)
            if not text.strip():
                return
            payload = dict(session_id=self.sid, message_id=mid, role="assistant",
                           display_text=text, display_text_ready=True)
            await bridge.route_reply(dict(type="event", event="message.assistant",
                                          seq=row["seq"], payload=payload))
        if (seen.get(key) or {}).get("state") in ("claimed", "sending"):
            await asyncio.wait_for(bridge.outbound_queue.join(), 30)
        state = (seen.get(key) or {}).get("state")
        require(state in ("sent", "ambiguous"))
        if fresh and state == "sent":
            self.recovered += 1

    async def sweep(self, link):
        require(self.connected(link))
        if self.record is None:
            rows, _ = await history(link, self.sid, limit=100)
            require(self.connected(link))
            self.save(baseline(self.sid, self.owner, rows))
            return
        after = self.record["after"]
        waiting = dict(self.record["waiting"])
        # Muse can finish a previously displayed placeholder at the original sequence.
        position = min(map(int, waiting)) - 1 if waiting else after
        while True:
            rows, more = await history(link, self.sid, position)
            require(self.connected(link))
            for row in rows:
                position = row["seq"]
                key = str(position)
                if position <= after and key not in waiting:
                    continue
                if key in waiting:
                    require(digest(message_id(row)) == waiting[key])
                text = final_text(row)
                if text is None:
                    waiting[key] = digest(message_id(row))
                else:
                    if text and digest(message_id(row)) not in self.record["excluded"]:
                        await self.relay(link, row, text)
                    waiting.pop(key, None)
                after = max(after, position)
            self.save(dict(self.record, after=after, waiting=waiting.copy()))
            if not more:
                break
            await asyncio.sleep(0.25)

    async def run(self):
        delay = 2
        settled = None
        while True:
            await self.wake.wait()
            self.wake.clear()
            link = self.muse._session
            if not self.connected(link):
                continue
            self.status = "checking"
            self.live_count = 0
            try:
                await self.sweep(link)
                self.checks += 1
                if not self.record["waiting"]:
                    self.status = "ready"
                    delay = 2
                    if link is settled:
                        continue
                    # Once more after subscription, in case the history index lagged behind.
                    settled = link
                else:
                    self.status = "pending"
            except Exception as exc:
                self.status = "retry"
                LOG.warning("Reply history deferred (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), delay)
            except asyncio.TimeoutError:
                self.wake.set()
                delay = min(delay * 2, 120)


def retry_connect(api, owner):
    import httpx
    original = api.send_message

    async def send(message):
        delay = 2
        identity = api.token
        while True:
            try:
                return await original(message)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                # Only connection establishment failed. Never retry a write or a lost reply.
                if (message.get("to_user_id") != owner or not message.get("client_id")
                        or not all(item.get("type") == 1 for item in message.get("item_list", []))):
                    raise
                await asyncio.sleep(delay)
                if api.token != identity:
                    raise
                delay = min(delay * 2, 60)

    api.send_message = send


async def run_service(settings, *, stop_event=None):
    from wechat_muse_bridge import runtime, storage, __version__
    from wechat_muse_bridge.text import extract_file_markers
    require(__version__ == "0.5.1" and settings.muse_backend == "gadget"
            and len(settings.wechat_owner_ids) == 1 and not settings.stream_early_send_enabled)
    original = runtime.BridgeCoordinator

    class Coordinator(original):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.serial = asyncio.Lock()
            self.replay = r = Recovery(self, storage)
            if (r.record is not None and self.contexts.context_token(r.owner)
                    and (storage.read_json(self.active_owner_path) or {}).get("owner_id") == r.owner):
                self.enable_default_session_forwarding()
            connected = self.muse._set_connected

            def subscribed(vm):
                connected(vm)
                r.wake.set()

            self.muse._set_connected = subscribed
            retry_connect(self.ilink.api, r.owner)
            task = asyncio.create_task(r.run(), name="reply-history")
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

        @staticmethod
        def history_text(text):
            return extract_file_markers(text).remaining_text

        async def route_reply(self, event):
            async with self.serial:
                await super().handle_muse_event(event)

        async def handle_muse_event(self, event):
            if self.replay.allow_live(event):
                await self.route_reply(event)

        def health_snapshot(self):
            r = self.replay
            return dict(super().health_snapshot(), reply_history=r.status,
                        reply_checks=r.checks, reply_recovered=r.recovered,
                        reply_waiting=len(r.record["waiting"]) if r.record else 0)

    runtime.BridgeCoordinator = Coordinator
    try:
        return await runtime.run_service(settings, stop_event=stop_event)
    finally:
        runtime.BridgeCoordinator = original
