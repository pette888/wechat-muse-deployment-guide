"""Review authorization on a pinned Muse connection, optionally scoped to one task."""
import asyncio
import threading
from contextlib import aclosing

from v6_link import confirmed


def _id(value):
    return type(value) is str and 0 < len(value) <= 256 and value.isprintable() and not any(c.isspace() for c in value)


def _one(fields, *keys):
    values = [fields[k] for k in keys if k in fields]
    if not values:
        return None
    if any(not _id(v) or v != values[0] for v in values):
        raise ValueError("conflicting host metadata")
    return values[0]


def _receipt(link, reply):
    """Only a successful, unambiguous ACK can arm a batch."""
    def rejected(part):
        return (type(part) is not dict or part.get("ok",True) is not True or part.get("error")
                or "status" in part and (type(part["status"]) is not int or not 200 <= part["status"] < 300))

    identity = ("session_id","sessionId","message_id","messageId","is_thread","isThread")
    if not confirmed(reply) or rejected(reply) or any(k in reply for k in identity):
        raise ValueError("unconfirmed wake")
    body = link.acknowledgement(reply)
    if "result" in body:
        if rejected(body) or any(k in body for k in identity):
            raise ValueError("ambiguous wake")
        body = body["result"]
    if rejected(body) or "result" in body or any(k in body for k in ("sessionId","messageId","isThread")):
        raise ValueError("invalid wake")
    return body


class ReviewOrigin:
    """One wake receipt, one running task and distinct invocation IDs. No transcripts or tool arguments."""
    def __init__(self, session):
        if not _id(session):
            raise ValueError("invalid target")
        self.session = session
        self.mid = self.task = None
        self.pending = []
        self.ended = set()
        self.parents = {}
        self.closed = threading.Event()
        self.ids = set()
        self.events = 0

    def deny(self):
        self.closed.set()
        raise ValueError("invalid review origin")

    def acknowledge(self, body):
        if (self.closed.is_set() or self.mid or type(body) is not dict or body.get("session_id") != self.session
                or body.get("is_thread") is not True or body.get("error") or not _id(body.get("message_id"))):
            self.deny()
        self.mid = body["message_id"]
        for entry in self.pending:
            self._accept(*entry)
        self.pending.clear()

    def _accept(self, task, parent, status):
        if parent and self.parents.setdefault(task,parent) != parent:
            self.deny()
        if status != "running":
            self.ended.add(task)
            if task == self.task:
                self.closed.set()
        elif parent == self.mid:
            if task in self.ended or self.task is not None and self.task != task:
                self.deny()
            self.task = task

    def event(self, raw):
        if (self.closed.is_set() or type(raw) is not dict or raw.get("type") != "event"
                or raw.get("event") != "task.status"):
            return
        p = raw.get("payload")
        if type(p) is not dict:
            self.deny()
        sid = [v[k] for v in (raw,p) for k in ("session_id","sessionId") if k in v]
        if sid and self.session not in sid:
            return
        if not sid or any(s != self.session for s in sid):
            self.deny()
        self.events += 1
        if self.events > 256:
            self.deny()
        try:
            task = _one(p,"task_id","taskId")
            parent = _one(p,"reply_to_message_id","parent_message_id")
            outer_task = _one(raw,"task_id","taskId")
            outer_parent = _one(raw,"reply_to_message_id","parent_message_id")
        except ValueError:
            self.deny()
        if not task or (outer_task and task != outer_task) or (outer_parent and parent != outer_parent):
            self.deny()
        if not self.mid:
            self.pending.append((task,parent,"running" if p.get("status") == "running" else "other"))
        else:
            self._accept(task,parent,p.get("status"))

    def check(self, frame, *, paired_muse=False):
        """False is insufficient evidence. A conflict permanently invalidates this turn."""
        if (self.closed.is_set() or not self.mid or type(frame) is not dict or frame.get("method") != "link.invoke"
                or frame.get("command") != "alpha.review" or type(frame.get("params")) is not dict
                or not _id(frame.get("id")) or frame["id"] in self.ids or len(self.ids) >= 64):
            self.deny()
        self.ids.add(frame["id"])
        # The caller is the authenticated Muse connection. Routing metadata
        # does not select a destination or grant access to another batch.
        if paired_muse:
            return True
        try:
            session = _one(frame,"session_id","sessionId")
            task = _one(frame,"task_id","taskId")
            parent = _one(frame,"reply_to_message_id","parent_message_id")
        except ValueError:
            self.deny()
        if (session and session != self.session or parent and parent != self.mid
                or task and (task in self.ended or self.task and task != self.task)):
            self.deny()
        return bool(session and task and self.task == task)


def guard_reviews(base, link, tools):
    """Trust is chosen locally. Never change policy in response to missing frame fields."""
    from v13_review import TTL
    desk = tools.source.desk
    paired_muse = desk.review_trust == "muse"

    class Guarded(base):
        _watcher = None
        _origin = None
        _lease = None
        _reviewing = None

        def _current(self):
            if not self.registered.is_set() or not tools.online.is_set():
                return False
            if paired_muse:
                # The pinned SDK checks this again at worker start and under the send lock.
                guard = getattr(self,"_owner_guard",None)
                return callable(guard) and guard() is True
            return self._watcher is not None and not self._watcher.done()

        async def _clear_review(self):
            watcher, self._watcher = self._watcher, None
            if self._origin:
                self._origin.closed.set()
            if self._lease is not None:
                self._lease.pop("pairing_valid", None)
            self._origin = self._lease = None
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher,return_exceptions=True)

        async def _observe(self, origin, opened):
            try:
                async with aclosing(self.subscribe_chat(origin.session,opened=opened)) as events:
                    async for event in events:
                        origin.event(event)
                        del event
                        if origin.closed.is_set():
                            break
            finally:
                origin.closed.set()
                opened.set()  # Also wake the sender if the subscription failed during setup.

        async def post_notice(self, sender, message):
            from v13_delivery import NotSubmitted, post_notice
            try:
                if (sender is None or sender is not getattr(tools,"personal",None) or sender.d is not desk
                        or not paired_muse or not self._current() or sender.sid in desk.targets
                        or sender.route.load()!=sender.saved or sender.sid!=sender.saved["session"]):
                    raise ValueError("unavailable notice")
            except Exception:
                raise NotSubmitted() from None
            return await post_notice(link,super().send_chat,sender.sid,message)

        async def send_chat(self, msg, session_id):
            # An unverified review wake is settled as unknown. It must not take
            # down unrelated commands or trigger automatic retransmission.
            await self._clear_review()
            lease = desk.lease
            if not lease or not self.registered.is_set() or session_id != desk.destination():
                return None
            origin = ReviewOrigin(session_id)
            desk.last_wake_http = 0
            lease["origin_closed"] = origin.closed
            if paired_muse:
                # The worker rechecks after reading data and before advancing the journal.
                lease["pairing_valid"] = self._current
            try:
                if not paired_muse:
                    opened = asyncio.Event()
                    self._watcher = asyncio.create_task(asyncio.wait_for(self._observe(origin,opened),TTL))
                    await asyncio.wait_for(opened.wait(),8)
                if (origin.closed.is_set() or not self._current() or lease is not desk.lease
                        or session_id != desk.destination()):
                    raise ValueError("unavailable review stream")
                reply = await super().send_chat(msg,session_id=session_id)
                # Numeric diagnostic only. A transport status is never an ACK.
                status = reply.get("status") if type(reply) is dict else None
                desk.last_wake_http = status if type(status) is int and 100<=status<=599 else 0
                desk.wake_rejected = bool(400<=desk.last_wake_http<500 and reply.get("ok") is False)
                body = _receipt(link,reply)
                origin.acknowledge(body)
                if origin.closed.is_set() or not self._current() or lease is not desk.lease:
                    raise ValueError("review stream lost")
                self._origin,self._lease = origin,lease
                return dict(reply,response=body)
            except ValueError:
                await self._clear_review()
                print("REVIEW_WAKE_UNVERIFIED",flush=True)
                return None
            except BaseException:
                await self._clear_review()
                raise

        async def _invoke(self, message):
            if message.get("command") != "alpha.review":
                return await super()._invoke(message)
            try:
                admitted = (self._current() and not self._reviewing
                            and self._lease is not None and self._lease is desk.lease and self._lease["ready"]
                            and self._origin.session == desk.destination()
                            and self._origin.check(message,paired_muse=paired_muse))
            except ValueError:
                admitted = False
            if not admitted:
                if self._origin and not self._reviewing:
                    print("REVIEW_ORIGIN_UNVERIFIED",flush=True)
                    await self._clear_review()
                if _id(message.get("id")) and self.registered.is_set():
                    await self.send(dict(method="link.result",id=message["id"],ok=False,error="unavailable"))
                return
            self._reviewing = (message["id"],self._origin)
            lease = self._lease
            try:
                await super()._invoke(message)
            finally:
                self._reviewing = None
                if lease is self._lease and (lease is not desk.lease or self._origin.closed.is_set()):
                    await self._clear_review()

        async def send(self, message):
            # Recheck the configured trust boundary after the worker returns.
            active = self._reviewing
            if (active and message.get("method") == "link.result" and message.get("id") == active[0]
                    and message.get("ok") and (not self._current()
                    or active[1] is not self._origin or active[1].closed.is_set())):
                message = dict(method="link.result",id=active[0],ok=False,error="unavailable")
            await super().send(message)

        async def run(self, stop):
            try:
                return await super().run(stop)
            finally:
                await self._clear_review()

    return Guarded
