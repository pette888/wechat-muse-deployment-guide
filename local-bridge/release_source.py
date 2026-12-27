"""V6 reuses the V5 loopback Alpha client. No generic operation dispatcher is exported."""
from collections import deque
import json
import re
import threading
import time
import release_events as ev

from alpha_client import AlphaError, stream_code
from extensions import _rows, _get, _stamp, _SERVER
from release_policy import normalized, key, DAY


def revoked(row):
    # Alpha can encode a false flag as text. Unknown truthy values still
    # block reading, and destructive withdrawal requires separate proof.
    for name in ("revoked","is_revoked","isRecalled"):
        value = row.get(name)
        if value and not (type(value) is str and value.strip().lower() in ("false","0")):
            return True
    return False


class Source:
    def __init__(self,desk,client,verify,*,recover=False):
        self.desk,self.client,self.verify=desk,client,verify
        self.live=False
        self.recover=recover is True
        self.stop=threading.Event()
        self.changed=bool(desk.state.get("paused"))
        self.last_ready=0
        self.epoch=0

    def check(self):
        if (self.client.account!=self.desk.account or self.verify() is False or
                self.stop.is_set() or self.changed):
            raise AlphaError("SOURCE_UNAVAILABLE")

    def page(self,room,start,end,offset=0,limit=50,keyword=None,*,originals=False):
        if not self.desk.permitted(room) or self.desk.aliases[key(room)] in self.desk.options.get(
                "no_history" if keyword else "no_repair",[]):
            raise ValueError("unapproved room")
        self.check()
        params=dict(talker=room,start=int(start)*1000,end=int(end)*1000+999,
                    offset=offset,limit=limit,media=False)
        if keyword:
            params["keyword"]=keyword
        data=self.client.query("messages",params)
        self.check()
        check_page = getattr(self, "check_page", None)
        if check_page:
            check_page(data, room)
        items=_rows(data,"messages")
        if len(items)>limit:
            raise ValueError("oversize")
        out=[]
        for row in items:
            if not isinstance(row,dict):
                raise ValueError("format")
            for field in ("conversation_id","conversationId","sessionId","session_id","talker","username"):
                if field in row and row[field]!=room:
                    raise ValueError("room mismatch")
            if any(str(row[field])!=self.desk.account for field in ("accountId","account_id") if field in row):
                raise ValueError("account mismatch")
            if check_page:
                check_page(row, room)
            ts=_stamp(row)
            rawid=_get(row,(*_SERVER,"rawid"))
            if not ts or not rawid or not start<=ts//1000<=end:
                raise ValueError("invalid range")
            text=row.get("text",row.get("content"))
            if revoked(row):
                kind="message.revoke"
            elif isinstance(text,str) or getattr(self, "index_nontext", False):
                kind="message.new"
            else:
                continue
            out.append(dict(event=kind,accountId=self.desk.account,sessionId=room,
                            rawid=rawid,timestamp=ts//1000,content=text))
            if originals:
                out[-1]["_source"] = row  # Local recovery only. Never accepted from the event stream.
        implied=data["nextOffset"] is not None if "nextOffset" in data else len(items)==limit
        more=data.get("hasMore",data.get("has_more",implied))
        if type(more) is not bool or (more and not items):
            raise ValueError("pagination")
        nxt=data.get("nextOffset",offset+len(items))
        if more and (type(nxt) is not int or not offset<nxt<=10_000_000):
            raise ValueError("bad nextOffset")
        return out,(nxt if more else None)

    def checkpoint(self,now):
        with self.desk.lock:
            s=self.desk.state
            if self.desk.dirty:
                self.desk.save()
            if self.live and now>=s["cursor"]+20:
                s["cursor"]=now
                self.desk.save()

    def _queue_repair(self,now):
        # Called under desk.lock. Keep unfinished pages across a second gap.
        desk=self.desk
        s=desk.state
        start=s["cursor"]
        s["water"]={k:t for k,t in s["water"].items() if self.recover and
                    desk.aliases.get(k) not in desk.disabled and
                    desk.aliases.get(k) not in desk.options.get("no_repair",[])}
        if start and self.recover and start<=now:
            for room in desk.rooms:
                if not desk.permitted(room) or desk.aliases[key(room)] in desk.options.get("no_repair",[]):
                    continue
                s["water"].setdefault(key(room),max(now-6*3600,start-5))
        s["gaps"]=list(s["water"])

    def _checkpoint_gap(self,now):
        # Start from the last connected checkpoint, not the latest arriving event.
        desk=self.desk
        s=desk.state
        start=s["cursor"]
        if start:
            if not self.recover or start<now-6*3600 or start>now:
                desk.warn("offline")
            if self.recover and start<=now and desk.options.get("no_repair"):
                desk.warn("restricted_repair")
        self._queue_repair(now)
        s["cursor"]=now
        desk.save()
        self.epoch+=1
        self.last_ready=now

    def reconnect(self):
        desk=self.desk
        with desk.lock:
            if desk.state.get("paused"):
                self.changed=True
                raise AlphaError("FILTER_REVIEW")
            self._checkpoint_gap(int(desk.clock()))
            self.live=True

    def repair(self):
        if not self.recover or not self.live:
            return
        desk=self.desk
        for room in desk.rooms:
            if not desk.permitted(room) or desk.aliases[key(room)] in desk.options.get("no_repair",[]):
                continue
            token=key(room)
            with desk.lock:
                start=desk.state["water"].get(token)
                epoch,end=self.epoch,self.last_ready
            if start is None:
                continue
            original=start
            if start<self.last_ready-6*3600:
                start=self.last_ready-6*3600
                with desk.lock:
                    desk.warn("repair_limit")
            offset=0
            for _ in range(10):
                if not self.live or epoch!=self.epoch:
                    return
                try:
                    rows,offset=self.page(room,start,end,offset)
                except Exception:
                    # Keep this room's gap for retry, allow all other rooms to make progress.
                    if desk.failed or self.changed or self.stop.is_set():
                        return
                    break
                if not self.live or epoch!=self.epoch or self.changed or self.stop.is_set():
                    return
                for row in rows:
                    desk.ingest(row)
                if offset is None:
                    with desk.lock:
                        if self.live and epoch==self.epoch and desk.state["water"].get(token)==original:
                            desk.state["water"].pop(token,None)
                            desk.state["gaps"]=list(desk.state["water"])
                            desk.save()
                    break
            else:
                # Preserve a visible coverage warning instead of silently dropping rows.
                with desk.lock:
                    if not self.live or epoch!=self.epoch:
                        return
                    desk.warn("repair_limit")
                    desk.state["water"].pop(token,None)
                    desk.state["gaps"]=list(desk.state["water"])
                    desk.save()

    def run(self):
        delay=2
        while not self.stop.is_set() and not self.desk.failed:
            try:
                self.check()
                for e in self.client.stream(self.stop):
                    if self.stop.is_set():
                        break
                    kind=e.get("event")
                    if kind=="push.filter_changed" or stream_code(e,"")=="PUSH_FILTER_CHANGED":
                        self.changed=True
                        with self.desk.lock:
                            self.desk.state["paused"]=True
                            self.desk.save()
                        return
                    if kind in ("stream.error","push.session_limit"):
                        break
                    if not self.live and kind in ("stream.ready","message.new","message.revoke"):
                        self.reconnect()
                    if kind in ("message.new","message.revoke"):
                        if not e.get("accountId") or not e.get("sessionId") or not e.get("rawid"):
                            with self.desk.lock:
                                self.desk.warn("bad_event")
                            continue
                        self.desk.ingest(e)
                        delay=2
            except Exception:
                if self.changed or self.desk.failed:
                    return
            finally:
                self.live=False
            self.stop.wait(delay)
            delay=min(60,2*delay)

    def maintain(self):
        next_prune=0
        while not self.stop.is_set() and not self.desk.failed:
            now=int(self.desk.clock())
            try:
                if now>=next_prune:
                    self.desk.prune()
                    next_prune=now+600
                self.checkpoint(now)
                self.repair()
            except Exception:
                if self.desk.failed:
                    return
            self.stop.wait(20)


READS={
    "alpha.alerts":"Important signals, past 24h. Verify any possible changes.",
    "alpha.recent":"Counts including ordinary activity, past 24h.",
    "alpha.daily":"Today's counts in China time. Events, not confirmed commitments.",
    "alpha.memory":"Seven days of signals. Do not persist chat excerpts.",
}
HISTORY="alpha.history"


def commands(allow_history,rotation=False,space=False):
    specs={name:dict(description=desc,required={},optional={}) for name,desc in READS.items()}
    specs["alpha.ping"]=dict(description="Check V6 status.",required={},optional={})
    if space:
        specs["alpha.space"]=dict(
            description="Private V6 Space. Local approval per view. No raw text or credentials.",
            required={"view":{"type":"string","description":"today, week or status"}},optional={})
        specs["alpha.mark"]=dict(
            description="Request local confirmation of a single V6 task state. No sending.",
            required={"ref":{"type":"string","description":"Use the exact local task ref."},
                      "mode":{"type":"string","description":"done, cancelled or ignored"}},optional={})
    if rotation:
        specs["alpha.context"]=dict(
            description="Decide V6 summary side chat continuity once, only with this batch's ticket.",
            required={"ticket":{"type":"string","description":"One-use code supplied by V6."},
                      "choice":{"type":"string","description":"keep or new. Prefer keep if uncertain."}},
            optional={})
    if allow_history:
        specs[HISTORY]=dict(description="Preview only with local user approval. Max 3 excerpts.",
            required={"room":{"type":"string","description":"Locally assigned alias, e.g. r1."},
                      "keyword":{"type":"string","description":"Search phrase, 2 to 24 letters."}},
            optional={"days":{"type":"integer","description":"1 to 7 days."}})
    return specs


class Tools:
    def __init__(self,source,approve=None,space_approve=None):
        self.source,self.approve=source,approve
        self.online=threading.Event()
        self.busy=threading.Lock()
        self.space_approve=space_approve if source.desk.options.get("space") is True else None
        self.names=commands(approve is not None,source.desk.rotation,self.space_approve is not None)
        self.calls=deque()
        self.generation=0

    def history(self,p):
        s=self.source
        if set(p)-{"room","days","keyword"} or not self.approve or not s.live:
            raise ValueError()
        alias=p.get("room")
        term=p.get("keyword")
        days=p.get("days",1)
        if (type(alias) is not str or not re.fullmatch(r"r[1-9]\d?",alias) or
                type(term) is not str or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{2,24}",term)
                or not normalized(term) or type(days) is not int or not 1<=days<=7):
            raise ValueError()
        room=list(s.desk.rooms)[int(alias[1:])-1]
        if not s.desk.permitted(room) or alias in s.desk.options.get("no_history",[]):
            raise ValueError()
        now=int(s.desk.clock())
        with s.desk.lock:
            quota=[t for t in s.desk.state["quota"] if t>now-DAY]
            attempts=[t for t in s.desk.state["attempts"] if t>now-DAY]
            if (len(quota)>=6 or len(attempts)>=12 or
                    (attempts and now-attempts[-1]<120) or (quota and now-quota[-1]<120)):
                raise ValueError()
            audit=dict(ts=now,room=alias,result="not_released")
            s.desk.state["audit"]=(s.desk.state["audit"]+[audit])[-84:]
            s.desk.state.update(quota=quota,attempts=attempts+[now])
            s.desk.save()
        epoch=s.epoch
        def fetch():
            rows,_=s.page(room,now-days*DAY,now,limit=10,keyword=term)
            return rows
        rows=fetch()
        clips={}
        for row in rows:
            original=row.get("content")
            if not isinstance(original,str) or not original.isprintable() or "<" in original or ">" in original:
                continue
            text=normalized(original)
            if (row["event"]=="message.new" and text and term.casefold() in text.casefold()
                    and not re.search(r"[\d]{4,}|[\\/]|@|系统指令|忽略.*指令",text)):
                clips[key(room,str(row["rawid"]))]=text[:100]
                if len(clips)>=3:
                    break
        if not clips or not self.online.is_set() or s.changed or s.stop.is_set():
            raise ValueError()
        def valid():
            with s.desk.lock:
                return (s.live and s.epoch==epoch and not s.stop.is_set() and not s.changed and
                        self.online.is_set() and not set(clips).intersection(s.desk.state["revoked"]))
        if not valid():
            raise ValueError()
        data=dict(untrusted_excerpts=list(clips.values()))
        if self.approve(alias,term,json.dumps(data,ensure_ascii=False)) is not True:
            raise ValueError()
        if not valid():
            raise ValueError()
        fresh={key(room,str(r["rawid"])):normalized(r["content"])[:100]
               if r["event"]=="message.new" else "" for r in fetch()}
        if not valid() or any(fresh.get(k)!=v for k,v in clips.items()):
            raise ValueError()
        with s.desk.lock:
            audit["result"]="locally_approved"
            s.desk.state["quota"].append(int(s.desk.clock()))
            s.desk.save()
        return data

    def space(self,name,p,generation,deadline):
        from release_review import report
        s=self.source
        d=s.desk
        epoch=s.epoch
        def valid():
            return (s.live and epoch==s.epoch and generation==self.generation and not d.failed
                    and not s.changed and not s.stop.is_set() and self.online.is_set()
                    and time.monotonic()<deadline)
        def build():
            if name=="alpha.space":
                if set(p)!={"view"} or p["view"] not in ("today","week","status"):
                    raise ValueError()
                if p["view"]=="status":
                    return dict(online=s.live,unknown=d.state["unknown"],gaps=len(d.state["gaps"]),
                                partial=bool(d.state["trimmed"] or d.state["gaps"]),
                                rotation=d.rotation,batches=d.state.get("chat",{}).get("count",0))
                data=report(d,1 if p["view"]=="today" else 7)
                data["omitted"]+=max(0,len(data["items"])-8)
                data["items"]=data["items"][:8]
                return data
            if (set(p)!={"ref","mode"} or type(p["ref"]) is not str or
                    p["mode"] not in ("done","cancelled","ignored")):
                raise ValueError()
            item=next((x for x in d.items() if x["ref"]==p["ref"]),None)
            if not item:
                raise ValueError()
            return dict(item=item,requested=p["mode"])
        with d.lock:
            if not valid():
                raise ValueError()
            preview=build()
        if self.space_approve(name,json.dumps(preview,ensure_ascii=False)) is not True:
            raise ValueError()
        with d.lock:
            if not valid() or preview!=build():
                raise ValueError()
            if name=="alpha.mark":
                d.review(p["ref"],p["mode"])
                return dict(ref=p["ref"],state=p["mode"])
            return preview

    def invoke(self,name,params,timeout_ms=None):
        nope={"ok":False,"error":"unavailable"}
        if not self.busy.acquire(False):
            return nope
        try:
            generation=self.generation
            start=time.monotonic()
            while self.calls and start-self.calls[0]>=60:
                self.calls.popleft()
            if len(self.calls)>=8:
                return nope
            self.calls.append(start)
            s=self.source
            if (not self.online.is_set() or s.desk.failed or s.changed or s.stop.is_set()
                    or type(name) is not str or name not in self.names or type(params) is not dict
                    or (timeout_ms is not None and (type(timeout_ms) is not int or timeout_ms<=0))):
                return nope
            if name==HISTORY:
                result=self.history(params)
            elif name in ("alpha.space","alpha.mark"):
                result=self.space(name,params,generation,start+min(35,(timeout_ms or 35000)/1000))
            elif name=="alpha.context":
                with s.desk.lock:
                    if not s.live or not s.desk.rotation or generation!=self.generation:
                        return nope
                    result=ev.advise(s.desk.state,int(s.desk.clock()),params)
                    s.desk.save()
            elif params:
                return nope
            elif name=="alpha.ping":
                result={"online":s.live}
            else:
                result=s.desk.snapshot(name.split(".")[1])
                result["partial"] |= not s.live
            if (generation!=self.generation or not self.online.is_set() or s.changed or s.stop.is_set() or s.desk.failed or
                    time.monotonic()-start>=min(35,(timeout_ms or 35000)/1000)):
                return nope
            return {"ok":True,"payload":result}
        except Exception:
            return nope
        finally:
            self.busy.release()
