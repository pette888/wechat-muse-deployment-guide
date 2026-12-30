"""Send review excerpts through the local Magpie gateway."""
from collections import OrderedDict, deque
from copy import copy, deepcopy
from datetime import datetime
import re
import time

from digest import Digest, DAY
from echo_filter import fingerprint
from extensions import _stamp
from release_policy import key
from v6_vault import private_dir
from v13_delivery import reserved
from v13_tools import Queries, in_room
from v14_scope import room_start


def _privacy():
    # Status and migrations do not open the gateway.
    from v14_magpie import BridgeAgent
    return BridgeAgent()


class Pipeline:
    # Keep space for active leases, recheck evidence and nearby context.
    PREFILL = 96
    CACHE = 320
    REQUESTS = 64
    AUDIT_PAGE = 64
    AUDIT_INTERVAL = 120
    FAILURE_STAGES = ("warm","withdraw","repair","source","model","verify","store")
    RETRY_FIELDS = ("privacy_retry_waiting","privacy_retry_context","privacy_retry_stale",
                    "privacy_retired")

    def __init__(self, source, config, path, bound, *, factory=_privacy, timer=time.monotonic):
        self.source,self.d,self.path,self.bound = source,source.desk,path,bound
        if (not self.d.scheduled or not self.d.options.get("analysis_only")
                or self.d.options.get("grant")!=key(config) or fingerprint(self.d.account)!=config["account"]
                or self.d.bot!="excluded:"+config["bot"]):
            raise ValueError("unbound privacy scope")
        self.reserved = {config["account"],config["bot"],*config.get("excluded",())}
        self.factory,self.timer = factory,timer
        self.reader = Queries(source)  # Independent lookup, history, router and media.
        self.model = self.digest = None
        self.cache,self.requests,self.retry = OrderedDict(),OrderedDict(),OrderedDict()
        self.turns = {}
        self.audit,self.repairs,self.audit_after = deque(),deque(),0
        self.withdrawals = OrderedDict((ref,r["seq"]) for ref,r in self.d.state["rows"].items()
                                       if r["op"]=="message.revoke" and "original_ts" in r)
        self.withdraw_after = self.repair_after = 0
        self.processed = self.errors = self.cooldown = 0
        self.retired = 0
        self.failures = dict.fromkeys(self.FAILURE_STAGES,0)
        self.phase = "source"
        self.busy = False

    def _failed(self,stage):
        self.failures[stage] += 1
        self.errors += 1

    def _retry_kind(self,ref,seq,now,clock):
        # Backoff belongs to one generation. A temporary request can share
        # its key with a regular pending record, which must keep its delay.
        row = self.d.state["rows"].get(ref)
        if row is not None:
            if row.get("seq")!=seq or row["op"]!="message.new":
                return "stale"
            if not row.get("reviewed") and row["delivery"]=="waiting" and row["ts"]>=clock-7*DAY:
                return "waiting"
        elif seq is not None:
            return "stale"
        request = self.requests.get(ref)
        if request and request[0].get("seq")==seq and request[1]>now:
            return "context"
        return "stale"

    def stats(self):
        # Under desk.lock. Never include a message, account, ref or model exception.
        now,clock = self.timer(),self.d.clock()
        counts = dict.fromkeys(("waiting","context","stale"),0)
        for ref,(_,_,seq) in self.retry.items():
            counts[self._retry_kind(ref,seq,now,clock)] += 1
        return dict(magpie_online=bool(getattr(self.model,"magpie_online",False)),
                    privacy_ready=len(self.cache),privacy_retry=len(self.retry),privacy_busy=self.busy,
                    privacy_processed=self.processed,privacy_errors=self.errors,
                    privacy_retired=self.retired,
                    **{"privacy_retry_"+k:v for k,v in counts.items()},
                    **{"privacy_fail_"+k:v for k,v in self.failures.items()},
                    revisit_pages=self.source.revisit_pages,revisit_errors=self.source.revisit_errors,
                    recovered_new=self.source.recovered_new,recovered_revokes=self.source.recovered_revokes,
                    withdrawal_pending=len(self.withdrawals))

    def _warm(self):
        # Check routing without journal entries. Magpie may also mask the probe.
        self.busy = True
        try:
            if self.source.stop.is_set() or self.bound() is not True:
                return
            self.model = self.factory()
            if not self.model("明天正常开会。"):
                raise ValueError("warmup")
        except Exception:
            if self.model is not None:
                self.model.close()
                self.model = None
            self._failed("warm")
            self.cooldown = self.timer()+15
        finally:
            self.busy = False

    def ready(self,ref,row):
        # Only called while holding desk.lock. Never waits for local I/O.
        if row["op"]=="message.revoke":
            return True
        hit = self.cache.get(ref)
        return bool(hit and hit[0]==row.get("seq") and
                    ("seq" not in row or row.get("reviewed") or hit[3]))

    def mentioned(self,ref):
        # A mention only expedites review. It never authorizes a reminder.
        hit = self.cache.get(ref)
        return bool(hit and hit[4])

    def discard(self,ref):
        self.cache.pop(ref,None)
        self.requests.pop(ref,None)
        self.retry.pop(ref,None)
        row = self.d.state["rows"].get(ref)
        if row and row["op"]=="message.revoke" and "original_ts" in row:
            self.withdrawals[ref] = row["seq"]

    @staticmethod
    def recall_message(original,text):
        return (str(original.get("source_type"))=="10000" and type(text) is str
                and bool(re.fullmatch(r'"[^"\r\n]{1,256}"[ \t]+撤回了一条消息',text)))

    def replaced(self,room,ref,old,event,original):
        # Only a scoped Alpha history row can replace an existing anchor.
        # Ordinary quoted text and unrelated edits are not revocations.
        if (old["op"]!="message.new" or not self.d.in_scope(old)
                or self.d.by_alias[old["room"]]!=room or old["ts"]!=event["timestamp"]
                or old["raw"]!=event["rawid"] or not original or not in_room(original,room)
                or not self.recall_message(original,event["content"])):
            return False
        # The maintenance thread must not write to the privacy thread's lookup.
        reader = copy(self.reader)
        reader.lookup = {}
        view = reader.project(room,original,metadata_only=True)
        if not view or view["ref"]!=ref:
            return False
        proof = self._content(room,original,view)[1]
        if "excerpt_source" in old:
            return key(self.d.state["salt"],proof)!=old["excerpt_source"]
        if "rechecking_wake" in old:
            return key(self.d.state["salt"],proof)!=old["rechecking_wake"]
        hit = self.cache.get(ref)
        return bool(hit and hit[0]==old["seq"] and hit[1]!=proof)

    def _withdraw(self):
        # Journal first. A crash or SQLite lock can only postpone cleanup,
        # never expose the old anonymous note in a scheduled projection.
        d,s = self.d,self.source
        with d.lock:
            if not self.withdrawals or self.timer()<self.withdraw_after:
                return
            ref,seq = next(iter(self.withdrawals.items()))
            r = d.state["rows"].get(ref)
            if not r or r["seq"]!=seq or r["op"]!="message.revoke":
                self.withdrawals.pop(ref)
                return
            room,epoch = d.by_alias[r["room"]],s.epoch
        def current():
            s.check()
            if self.bound() is not True:
                raise ValueError("changed device")
            with d.lock:
                if (not self._active() or epoch!=s.epoch or not d.in_scope(r)
                        or d.state["rows"].get(ref) is not r or fingerprint(room) in self.reserved
                        or key(d.state["salt"],room,r["raw"])[:32]!=ref
                        or r["original_ts"]<room_start(d.options,room)):
                    raise ValueError("changed withdrawal scope")
        try:
            current()
            self._digest()._withdraw_review(room,r["raw"],r["original_ts"],r["room"],current)
            with d.lock:
                self.withdrawals.pop(ref,None)
        except Exception:
            with d.lock:
                self.withdrawals.move_to_end(ref)
                self.withdraw_after = self.timer()+10
                self._failed("withdraw")

    def request(self,ref,row):
        # Private queue for evidence selected locally or already scoped context.
        # Do not queue the original text, even when inference is backlogged.
        if ref not in self.requests and len(self.requests)<self.REQUESTS:
            self.requests[ref] = (row.copy(),self.timer()+300)

    def _current(self,ref,row,room,epoch):
        d,s = self.d,self.source
        with d.lock:
            latest = d.state["rows"].get(ref)
            if (d.failed or d.state.get("paused") or not s.live or s.changed or s.stop.is_set()
                    or s.epoch!=epoch or s.client.account!=d.account or d.by_alias.get(row["room"])!=room
                    or d.aliases.get(key(room))!=row["room"] or not d.in_scope(row)
                    or fingerprint(room) in self.reserved or row["op"]!="message.new"
                    or key(d.state["salt"],room,row["raw"])[:32]!=ref
                    or not max(d.clock()-7*DAY,room_start(d.options,room,context="seq" not in row))<=row["ts"]<=d.clock()+60
                    or (latest is None)!=("seq" not in row)
                    or latest and any(latest[k]!=row[k] for k in ("seq","op","room","ts","raw"))):
                raise ValueError("changed review scope")

    @staticmethod
    def _content(room,target,view):
        if not view or not in_room(target,room):
            raise ValueError("changed source")
        value = target.get("text",target.get("content"))
        text = value if type(value) is str else ""
        return text,key(room,view["ref"],_stamp(target),view["sender"],view["direction"],text)

    def project(self,room,target,view,row):
        # Called with a freshly located, scoped Alpha record, never user tool fields.
        ref = view["ref"]
        _,signature = self._content(room,target,view)
        with self.d.lock:
            self._current(ref,row,room,self.source.epoch)
            hit = self.cache.get(ref)
            if not self.ready(ref,row) or hit[1]!=signature:
                self.cache.pop(ref,None)
                raise ValueError("unprepared")
            view["untrusted_text"] = hit[2] or None
            if any(mark in hit[2] for mark in ("［长文中段已省略",
                                               "［非文字内容已隐藏］","［卡片节选］")):
                view["partial"] = True
            return hit[3]

    def context(self,room,target,view,anchor):
        ref = view["ref"]
        with self.d.lock:
            row = self.d.state["rows"].get(ref,anchor)
            if any(row[k]!=anchor[k] for k in ("op","raw","ts","room")):
                return False
            try:
                self.project(room,target,view,row)
                return True
            except ValueError:
                self.request(ref,row)
                return False

    def _active(self):
        return (self.source.live and not self.source.changed and not self.source.stop.is_set()
                and not self.d.failed and not self.d.state.get("paused") and self.timer()>=self.cooldown)

    def _next(self):
        # Caller holds desk.lock. Only one background thread consumes jobs.
        d,now = self.d,self.timer()
        rows = d.state["rows"]
        clock = d.clock()
        for ref,(row,expiry) in list(self.requests.items()):
            if (expiry<=now or self.ready(ref,row)
                    or rows.get(ref,{}).get("seq")!=row.get("seq")):
                del self.requests[ref]
        # Drop only in-memory delays that no longer belong to a job.
        # Sweep before returning the first ready request, even under load.
        for ref,(_,_,seq) in list(self.retry.items()):
            if self._retry_kind(ref,seq,now,clock)=="stale":
                del self.retry[ref]
                self.retired += 1
        for ref,(row,_) in self.requests.items():
            if self.retry.get(ref,(0,))[0]<=now:
                return ref,row
        # Alternate rooms even when a single busy group has a long backlog.
        first,allowed = {},{}
        pending = [0,0]  # Separate bounded budgets for fresh messages and rechecks.
        for ref,r in rows.items():
            if (r["delivery"]!="waiting" or r["op"]!="message.new" or r.get("reviewed")
                    or r.get("unresolved") or r["ts"]<clock-7*DAY or r.get("retry",0)>clock):
                continue
            room = r["room"]
            if room not in allowed:
                allowed[room] = d.in_scope(r)
            if not allowed[room]:
                continue
            if self.ready(ref,r):
                # Rechecks may themselves be waiting on fresh messages. They
                # must not fill the prefetch budget and block those messages.
                pending["checked" in r] += 1
                continue
            if self.retry.get(ref,(0,))[0]>now:
                continue
            rank = ("checked" in r,r["seq"],ref)
            if room not in first or rank<first[room]:
                first[room] = rank
        available = [a for a,rank in first.items() if pending[rank[0]]<self.PREFILL]
        if not available:
            return None
        alias = min(available,key=lambda a:(self.turns.get(a,0),first[a]))
        self.turns[alias] = 1+self.processed+self.errors
        ref = first[alias][-1]
        return ref,rows[ref].copy()

    def _locate(self,ref,row,room,epoch):
        self._current(ref,row,room,epoch)
        self.reader.verify(room,row["room"])
        target = self.reader.locate(room,row)
        view = self.reader.project(room,target,metadata_only=True)
        if not view or view["ref"]!=ref or view["time"]!=row["ts"]:
            raise ValueError("changed anchor")
        text,signature = self._content(room,target,view)
        # A recall notice may itself be the original, reviewed system message.
        if (row.get("reviewed") and self.recall_message(target,text)
                and row.get("excerpt_source")!=key(self.d.state["salt"],signature)):
            raise ValueError("withdrawn source")
        # Before the direction fix, a distinct Alpha account selector made
        # some sent rows hash as 'other'. Only repair an unchanged, already
        # sealed legacy excerpt. Never accept the old hash on a live review.
        legacy = None
        if ("direction" not in row and "excerpt_source" in row and view["direction"]=="self"
                and target.get("direction") in (2,"2") and view["sender"]
                and view["sender"]!=self.reader.pseudonym(room,self.d.account)
                and not {"is_self","isSelf"}.intersection(target)):
            legacy = self._content(room,target,dict(view,direction="other"))[1]
        return text,signature,view["sender"] or "",legacy,view["direction"]

    def _digest(self):
        private_dir(self.path.parent)
        if self.path.is_symlink() or self.path.exists() and self.path.stat().st_nlink!=1:
            raise ValueError("invalid digest")
        if self.digest is None:
            self.digest = Digest(self.path)
        return self.digest

    def _audit_page(self):
        # Only the idle worker audits. Keep a bounded ref list and one page of
        # snapshots, never a second index of messages or a full SQL table scan.
        d,now = self.d,self.timer()
        with d.lock:
            state = d.state
            rows,salt = state["rows"],state["salt"]
            if not self.audit:
                if now<self.audit_after:
                    return
                self.audit_after = now+self.AUDIT_INTERVAL
                clock = d.clock()
                def priority(ref):
                    r = rows[ref]
                    if r.get("candidate") and r["ts"]>=clock-DAY and not reserved(r,clock):
                        return (0,r["ts"])
                    return (1,-r["ts"])
                self.audit.extend(sorted((ref for ref,r in rows.items() if r.get("reviewed")),key=priority))
            page = []
            for _ in range(min(len(self.audit),self.AUDIT_PAGE)):
                ref = self.audit.popleft()
                r = rows.get(ref)
                if (r and r.get("reviewed") and not r.get("redacted") and not r.get("unresolved")
                        and r["op"]=="message.new" and r["ts"]>d.clock()-7*DAY and d.in_scope(r)
                        and r["room"] not in d.options.get("no_repair",())):
                    page.append((ref,deepcopy(r),d.by_alias[r["room"]]))
        if not page:
            return
        digest = self._digest()
        tokens = [digest._review_id(room,r["raw"]) for _,r,room in page]
        notes,withdrawn = digest._review_page(tokens,[r["raw"] for _,r,_ in page])
        for token,(ref,r,room) in zip(tokens,page):
            raw,ts,alias = r["raw"],r["ts"],r["room"]
            if raw in withdrawn:
                continue
            note = notes.get(token)
            day = datetime.fromtimestamp(ts).date().isoformat()
            if (r.get("excerpt_via")=="magpie" and note and note["talker"]==note["name"]==alias and note["timestamp"]==ts
                    and note["day"]==day
                    and note["expiry"]==ts+7*DAY and type(note["text"]) is str and type(note["sender"]) is str
                    and r.get("excerpt_id")==note["id"]
                    and r.get("excerpt")==key(salt,ref,ts,alias,note["sender"],note["text"])):
                continue
            self.repairs.append((ref,r))

    def _prepare(self,ref,row,room,epoch,*,repair=False):
        def current():
            with self.d.lock:
                self._current(ref,row,room,epoch)
                if repair and self.d.state["rows"][ref]!=row:
                    raise ValueError("changed review")
        if self.bound() is not True:
            raise ValueError("changed device")
        if repair:
            current()
        text,signature,sender,legacy,direction = self._locate(ref,row,room,epoch)
        current()
        salt = self.d.state["salt"]
        proof = key(salt,signature)
        if row.get("rechecking_wake",proof)!=proof:
            raise ValueError("changed unread source")
        if repair and row.get("excerpt_source",proof)!=proof:
            if not legacy or "excerpt" not in row or row["excerpt_source"]!=key(salt,legacy):
                raise ValueError("changed original")
        self.phase = "model"
        if text.strip() and self.model is None:
            try:
                self.model = self.factory()
            except Exception:
                self.cooldown = self.timer()+15
                raise
            self.source.check()
            current()
        result = self.model(text) if text.strip() else ""
        if type(result) is not str:
            raise ValueError("invalid projection")
        filtered = result.strip()[:4096]
        # A long inference can span a reconnect, edit, withdrawal or changed grant.
        self.phase = "verify"
        if self.bound() is not True or self._locate(ref,row,room,epoch)[1]!=signature:
            raise ValueError("source changed")
        current()
        seal = None
        if repair or "seq" in row and not row.get("reviewed"):
            self.phase = "store"
            digest = self._digest()
            def validate():
                if repair:
                    self.source.check()
                    if self.bound() is not True:
                        raise ValueError("changed grant")
                current()
            if repair:
                candidate = digest._review_excerpt(filtered)
                if not candidate or (row.get("excerpt_via")=="magpie" and
                        row["excerpt"]!=key(salt,ref,row["ts"],row["room"],sender,candidate)):
                    raise ValueError("different projection")
            excerpt,idx = digest._store_review(room,row["raw"],row["ts"],row["room"],sender,
                                               filtered,validate,restore_id=row.get("excerpt_id") if repair else None)
            seal = (key(salt,ref,row["ts"],row["room"],sender,excerpt),proof,idx)
        with self.d.lock:
            current()
            if repair:
                # Rebuild from the authorized source without reopening review or delivery.
                if row.get("excerpt_via")!="magpie":
                    restored = self.d.state["rows"][ref]
                    restored["excerpt"],restored["excerpt_source"],restored["excerpt_id"] = seal
                    restored["excerpt_via"] = "magpie"
                    restored.setdefault("direction",direction)
                    self.d.save()
                self.processed += 1
                return
            mentioned = direction!="self" and room.endswith("@chatroom") and bool(
                re.search(r"(?<![A-Za-z0-9_.+-])[@＠](?=[^\s@＠])",text))
            self.cache[ref] = (row.get("seq"),signature,filtered,seal,mentioned)
            self.cache.move_to_end(ref)
            if len(self.cache)>self.CACHE:
                pinned = {r for _,r in self.d.lease["entries"]} if self.d.lease else set()
                del self.cache[next(r for r in self.cache if r not in pinned)]
            self.retry.pop(ref,None)
            self.requests.pop(ref,None)
            self.processed += 1

    def step(self):
        with self.d.lock:
            if not self._active():
                return False
        self._withdraw()
        with self.d.lock:
            if not self._active():
                return False
            job = self._next()
        repair = not job
        if repair and self.timer()<self.repair_after:
            return False
        self.phase = "source"
        try:
            if repair and not self.repairs:
                self._audit_page()
            with self.d.lock:
                if repair:
                    if not self.repairs or not self._active():
                        return False
                    job = self.repairs.popleft()
                    if not self.repairs and not self.audit:
                        self.audit_after = self.timer()+self.AUDIT_INTERVAL
                ref,row = job
                room,epoch = self.d.by_alias[row["room"]],self.source.epoch
                self.busy = True
            self._prepare(ref,row,room,epoch,repair=repair)
        except Exception:
            # Fail closed. A bad or temporarily locked record must not stall the queue.
            with self.d.lock:
                if repair:
                    # Revisit on the next audit. Never back off a live correction.
                    if not job:
                        self.audit.clear()
                    self.audit_after = self.timer()+self.AUDIT_INTERVAL
                    if self.phase=="model" and getattr(self.model,"magpie_online",None) is False:
                        self.repair_after = self.timer()+15
                    self._failed("repair")
                    return bool(job)
                if self.d.state["rows"].get(ref,{}).get("op")=="message.revoke":
                    self.discard(ref)
                    return True
                delay = min(300,2*self.retry.get(ref,(0,2))[1])
                self.retry[ref] = (self.timer()+delay,delay,row.get("seq"))
                self.retry.move_to_end(ref)
                if len(self.retry)>self.d.CAP+self.REQUESTS:
                    self.retry.popitem(last=False)
                self._failed(self.phase)
        finally:
            self.reader.lookup.clear()
            self.busy = False
        return True

    def run(self):
        try:
            try:
                self._warm()
                while not self.source.stop.is_set():
                    if not self.step():
                        self.source.stop.wait(.5)
            finally:
                self.reader.media.close()
                if self.model is not None:
                    self.model.close()
        except Exception:
            # The resident supervises thread liveness. Do not print an upstream exception.
            raise RuntimeError("privacy worker ended") from None
