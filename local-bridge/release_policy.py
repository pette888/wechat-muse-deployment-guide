"""Windows V6. Shared policy for synthetic and paired workers. No model or network."""
from collections import Counter, deque
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re
import threading
import time
import unicodedata
import secrets
import release_events as ev

from digest import PRIVATE, RULES, DAY

CN = timezone(timedelta(hours=8))
SENSITIVE = re.compile(
    r"银行卡|支付码|收款码|身份证|口令|验证码|账号密码|助记词|私钥|令牌|卡号|"
    r"cvv|cvc|token|cookie|secret|passwd|api.?key|[a-z0-9_-]{28}|(?:\d[ -]?){7}|"
    r"https?://|www\.|@[\w.-]+\.[a-z]{2,}|[a-z]:\\|\\\\|<[^>]+>", re.I)
CANCEL = re.compile(r"取消|不用交|无需提交|作废|不必去|不用来|不去了|不开了|不用开会|无需开会|停课")
MOVE = re.compile(r"改到|改为|推迟|延期|提前到|调整到|挪到|地点改|时间改")
WHEN = re.compile(r"(?:今天|明天|后天|今晚|明早|今早|(?:本|下|这)?(?:周|星期)[一二三四五六日天]|\d{1,2}月\d{1,2}日|上午|下午|晚上|早上|中午|凌晨|[一二两三四五六七八九十\d]{1,3}点(?:半|[零一二两三四五六七八九十\d]{1,3}分)?|\d{1,2}:\d{2})")
PLACE = re.compile(r"见面|老地方|教室|咱俩|等你|一起|来一趟|见$|集合|实验室|办公室|吃饭")
ASK = re.compile(r"请回复|请确认|收到请|回我|能否|方便吗|怎么样了|可以吗")
NEG = re.compile(r"不(?:是|太|用|怎么|算|很|特别|那么|需|必|\s){0,5}(?:紧急|急|尽快|立刻|马上|务必)")
MARKS = ("urgent","deadline","meeting","todo")
LANES = ("fast","normal","digest")


def normalized(value):
    if not isinstance(value,str) or len(value)>4096:
        return ""
    s="".join(c for c in unicodedata.normalize("NFKC",value)
              if unicodedata.category(c) not in ("Cf","Cs"))
    s=" ".join(s.split())
    if not s or PRIVATE.search(s) or SENSITIVE.search(s) or PRIVATE.search(s.replace(" ","")):
        return ""
    if SENSITIVE.search(s.replace(" ","")):
        return ""
    return s


def decide(body):
    text=NEG.sub("",body)
    text=ev.NOT_CANCEL.sub("",text)
    change="cancel" if CANCEL.search(text) else "move" if MOVE.search(text) else "new"
    if ev.QUESTION.search(body) and (change!="new" or ev.DONE.search(text)):
        change="ask"
    elif ev.DONE.search(text) and change=="new" and not re.search("未完成|没有完成|还没|尚未",text):
        change="done"
    tags=[key for key,(_,pattern) in zip(MARKS,RULES) if pattern.search(text)]
    if change in ("cancel","done"):
        tags=[tag for tag in tags if tag not in ("deadline","todo")]
    if WHEN.search(text) and PLACE.search(text) and "meeting" not in tags:
        tags.append("meeting")
    if ASK.search(text):
        tags.append("reply")
    if change=="ask":
        tags.append("question")
    elif change!="new":
        tags.append("change")
    if not tags:
        tags.append("ordinary")
    return change,tags,list(dict.fromkeys(WHEN.findall(text)))[:5]


def day(t):
    return datetime.fromtimestamp(t,CN).strftime("%Y%m%d")


def key(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=True).encode()).hexdigest()


def blank():
    return dict(rows={},revoked={},water={},gaps=[],sent={},pending=None,unknown=0,
                last={},daily="",cursor=0,trimmed=False,review=0,quota=[])


def related(rows):
    previous={}
    for r in sorted(rows,key=lambda row:row["ts"]):
        prior=previous.setdefault(r["room"],deque())
        while prior and prior[0]["ts"]<r["ts"]-6*3600:
            prior.popleft()
        if r["action"]!="new":
            if r["action"] in ("move","cancel") and len(prior)==1 and prior[0]["ts"]<r["ts"]:
                yield prior[0],r
                if r["action"]=="move":
                    prior[0]=r
        elif set(r["tags"]) & {"meeting","deadline"}:
            prior.append(r)


def summarize(rows):
    counts=Counter(t for r in rows for t in r["tags"])
    # Only suggest a predecessor, never treat a correction as a confirmed change.
    corrections=[dict(action=r["action"],previous=v["when"],updated=r["when"],
                      confirmed=False) for v,r in related(rows)]
    return dict(events=len(rows),signals=dict(counts),possible_changes=corrections[-5:],
                cancelled=sum(r["action"]=="cancel" for r in rows),
                rescheduled=sum(r["action"]=="move" for r in rows),
                need_review=sum(r["action"]!="new" for r in rows),
                omitted_times=max(0,sum(bool(r["when"]) for r in rows)-6),
                omitted_changes=max(0,len(corrections)-5),
                time_hints=[{"day":day(r["ts"]),"hints":r["when"]} for r in rows if r["when"]][-6:])


class Desk:
    """State holds only typed signals, time hints and opaque ids, never message bodies."""
    room_limit = 32
    def __init__(self,account,rooms,bot,db,clock=time.time,*,options=None):
        if (not account or not bot or bot in rooms or account in rooms or not rooms or (self.room_limit and len(rooms)>self.room_limit)
                or not all(isinstance(r,str) and 0<len(r)<=256 and
                           level in ("priority","normal","quiet") for r,level in rooms.items())):
            raise ValueError("scope")
        self.account,self.rooms,self.bot=account,dict(rooms),bot
        self.clock,self.db=clock,db
        self.options=dict(options or {})
        self.aliases={key(room):"r"+str(i) for i,room in enumerate(self.rooms,1)}
        self.disabled=set(self.options.get("paused_rooms",[]))
        self.details=self.options.get("details") is True
        self.rotation=self.options.get("rotation") is True
        self.auto_since=self.options.get("auto_since",0)
        self.details_since=self.options.get("details_since",0)
        self.dirty=False
        self.lock=threading.RLock()
        self.scope=key(account,sorted(rooms.items()),bot)
        self.state=db.load() or blank()
        if self.state.get("scope",self.scope)!=self.scope:
            raise ValueError("scope changed")
        self.state["scope"]=self.scope
        self.state.setdefault("coverage",{})
        self.state.setdefault("receipts",[])
        self.state.setdefault("attempts",[])
        self.state.setdefault("audit",[])
        if self.state["trimmed"] and not self.state["coverage"]:
            self.state["coverage"]["old_gap"]=[1,int(clock())]
        self.failed=False
        if self.state["pending"]:
            if self.state["pending"].get("phase")=="reserved":
                self.release()
            else:
                self.finish(False)
        self.prune()

    def save(self):
        try:
            self.db.save(self.state)
            self.dirty=False
        except Exception:
            self.failed=True
            raise

    def prune(self):
        with self.lock:
            now=int(self.clock())
            s=self.state
            s["coverage"]={k:v for k,v in s["coverage"].items() if v[1]>now-7*DAY}
            s["trimmed"]=bool(s["coverage"])
            s["receipts"]=[r for r in s["receipts"] if r["time"]>now-7*DAY]
            s["audit"]=[v for v in s["audit"] if v["ts"]>now-7*DAY]
            for name in ("attempts","quota"):
                s[name]=[t for t in s[name] if t>now-DAY]
            s["revoked"]={k:t for k,t in s["revoked"].items() if t>now}
            s["rows"]={k:r for k,r in s["rows"].items()
                       if r["ts"]+(7 if "ordinary" in r["tags"] else 90)*DAY>now}
            s["sent"]={k:t for k,t in s["sent"].items() if t>now}
            self.save()

    def warn(self,reason):
        with self.lock:
            s=self.state
            value=s["coverage"].get(reason,[0,0])
            s["coverage"][reason]=[value[0]+1,int(self.clock())]
            s["trimmed"]=True
            self.dirty=True

    def permitted(self,room):
        return room in self.rooms and self.aliases[key(room)] not in self.disabled

    def ingest(self,e):
        with self.lock:
            if self.failed:
                raise RuntimeError("state unavailable")
            s=self.state
            room=e.get("sessionId")
            if (not isinstance(room,str) or room not in self.rooms or room==self.bot
                    or str(e.get("accountId",""))!=self.account):
                return False
            raw=e.get("rawid")
            if type(raw) not in (int,str) or not 0<len(str(raw).strip())<=256:
                return False
            now=int(self.clock())
            k=key(room,str(raw))
            if e.get("event")=="message.revoke":
                prior=s["rows"].pop(k,None)
                if prior and (k in s["sent"] or prior.get("held")) and not (s["pending"] and k in s["pending"]["ids"]):
                    s["review"]+=1
                if len(s["revoked"])>=8192 and k not in s["revoked"]:
                    self.failed=True
                    raise ValueError("capacity")
                s["revoked"][k]=now+90*DAY
                self.save()
                return False
            if (not self.permitted(room) or e.get("event")!="message.new" or k in s["revoked"] or k in s["sent"]
                    or k in s["rows"]):
                return False
            try:
                ts=int(e.get("timestamp"))
            except (ValueError,TypeError,OverflowError):
                return False
            if not now-7*DAY<ts<=now+60:
                return False
            raw_text=e.get("content")
            if not isinstance(raw_text,str) or len(raw_text)>4096:
                self.warn("unsupported")
                return False
            # URL removal is local classification only. Never relax original excerpt checks.
            body=normalized(ev.URL.sub(" ",unicodedata.normalize("NFKC",raw_text)))
            if not body:
                self.warn("filtered")
                return False
            medium=ev.MEDIA.get(body)
            if medium:
                self.warn("media_pending")
                parts=[dict(action="ask",tags=["attachment"],topic=medium,due=None,
                            when=[],ambiguous=True)]
            else:
                parts=ev.parts(body,ts,CN,decide)
            if len(parts)>8:
                self.warn("many_clauses")
                parts=parts[:8]
            action=next((v["action"] for v in parts if v["action"] in ("move","cancel")),
                        parts[0]["action"] if parts else "new")
            tags=list(dict.fromkeys(t for v in parts for t in v["tags"])) or ["ordinary"]
            hints=list(dict.fromkeys(t for v in parts for t in v["when"]))[:8]
            level=self.options.get("levels",{}).get(self.aliases[key(room)],self.rooms[room])
            expired=parts and all(p["due"] and p["due"]<=now and p["action"]=="new" for p in parts)
            if level=="quiet" or tags==["ordinary"] or now-ts>DAY or medium or expired or (len(parts)==1 and action in ("done","ask")):
                lane="digest"
            elif ("urgent" in tags or action in ("move","cancel") or
                  any(p["due"] and now<p["due"]<=3600+now and "deadline" in p["tags"] for p in parts)
                  or level=="priority" and
                  ("deadline" in tags or "reply" in tags)):
                lane="fast"
            else:
                lane="normal"
            if len(s["rows"])>=4096:
                protected=set((s["pending"] or {}).get("ids",()))
                candidates=[(i,r) for i,r in s["rows"].items() if i not in protected and not r.get("held")]
                old=next((i for i,r in candidates if i in s["sent"] and r["lane"]=="digest"),None)
                if old is None and lane!="digest":
                    old=next((i for i,r in candidates if "ordinary" in r["tags"]),None)
                if old is None:
                    old=next((i for i,r in candidates if i in s["sent"] and r["lane"]!="fast"),None)
                if old is None and lane=="fast":
                    old=next((i for i,r in candidates if r["lane"]!="fast" and not r.get("held")),None)
                if old is None and lane=="fast":
                    old=next((i for i,r in candidates if i in s["sent"]),None)
                self.warn("capacity")
                if old is None:
                    return False
                del s["rows"][old]
            if len(s["sent"])>=16384:
                # Retain recent idempotency keys. Never let an expired ledger block ingest.
                self.warn("dedup_limit")
                old=next((i for i in s["sent"] if i not in s["rows"]),None)
                if old is not None:
                    del s["sent"][old]
            row=dict(ts=ts,arrived=now,room=key(room),lane=lane,
                     tags=tags,action=action,when=hints)
            if parts:
                row.update(parts=parts,ref=secrets.token_hex(10))
            # Keep a bound for the sealed store even under adversarial multi-clause input.
            while parts and len(json.dumps(row,separators=(",",":")))>1150:
                if len(parts)==1:
                    row["when"]=row["when"][:2]
                    parts[0]["when"]=parts[0]["when"][:2]
                    self.warn("oversize")
                    break
                parts.pop()
                self.warn("oversize")
            s["rows"][k]=row
            self.save()
            return lane!="digest"

    def visible(self,row):
        return row["room"] in self.aliases and self.aliases[row["room"]] not in self.disabled

    def items(self,rows=None):
        with self.lock:
            pool=self.state["rows"].values() if rows is None else rows
            return ev.events([r for r in pool if self.visible(r)],self.aliases,int(self.clock()))

    def review(self,ref,mode):
        with self.lock:
            if mode not in ev.MODES or not re.fullmatch("[0-9a-f]{20}-[1-8]",ref):
                raise ValueError("feedback")
            ident,index=ref.split("-")
            for k,r in self.state["rows"].items():
                if r.get("ref")==ident and int(index)<=len(r["parts"]) and self.visible(r):
                    if self.state["pending"] and k in self.state["pending"]["ids"]:
                        raise ValueError("busy")
                    now=int(self.clock())
                    r.setdefault("feedback",{})[index]=dict(state=mode,until=now+3600)
                    if mode in ("open","snooze"):
                        self.state["sent"].pop(k,None)
                        r["arrived"]=now
                    self.save()
                    return
            raise ValueError("missing")

    def outbound(self,r):
        alias=self.aliases.get(r["room"])
        threshold=max(self.auto_since,self.options.get("since",{}).get(alias,0))
        return self.visible(r) and r["ts"]>=threshold

    def available(self,r,now):
        if r.get("held") or not self.outbound(r) or now-r["arrived"]>DAY:
            return False
        if r.get("feedback"):
            for i in range(1,len(r["parts"])+1):
                f=r["feedback"].get(str(i),{})
                if not f or f["state"]=="open" or (f["state"]=="snooze" and f["until"]<=now):
                    return True
            return False
        return True

    def resolve(self,batch,choice):
        """Local adjudication only. No implicit retries, including after restart."""
        with self.lock:
            s=self.state
            record=next((v for v in s["receipts"] if v["batch"]==batch and v["stage"]=="unknown"),None)
            if not record or choice not in ("received","retry") or s["pending"]:
                raise ValueError("unavailable batch")
            now=int(self.clock())
            rows=[(k,r) for k,r in s["rows"].items() if r.get("held")==batch]
            if choice=="retry" and (not rows or any(not self.visible(v) for _,v in rows)):
                raise ValueError("unavailable batch")
            for k,r in rows:
                r.pop("held",None)
                if choice=="received":
                    s["sent"][k]=r["ts"]+(7 if "ordinary" in r["tags"] else 90)*DAY
                else:
                    r["arrived"]=now
            record["stage"]="manual_"+choice
            s["unknown"]=max(0,s["unknown"]-1)
            self.save()

    def enrich(self,report,rows,*,outbound=False):
        s=self.state
        if self.details and outbound:
            refs={r["ref"] for r in rows if "ref" in r}
            # Resolve predecessors across prior batches but only export selected evidence.
            eligible=[v for v in s["rows"].values() if self.outbound(v) and v["ts"]>=self.details_since]
            tasks=[e for e in self.items(eligible) if e["ref"].split("-")[0] in refs]
            report["tasks"]=ev.digest_events(tasks)
        report["partial"]=bool(s["gaps"] or s["trimmed"] or report["omitted_times"]
                               or report["omitted_changes"] or report.get("tasks",{}).get("omitted"))
        return report

    def snapshot(self,kind):
        with self.lock:
            s=self.state
            now=int(self.clock())
            rows=sorted((r for r in s["rows"].values() if self.visible(r)),key=lambda r:r["ts"])
            if kind=="daily":
                rows=[r for r in rows if day(r["ts"])==day(now)]
            elif kind=="recent":
                rows=[r for r in rows if r["ts"]>=now-DAY]
            elif kind=="alerts":
                rows=[r for r in rows if r["lane"]!="digest" and r["ts"]>=now-DAY]
            elif kind=="memory":
                rows=[r for r in rows if r["lane"]!="digest" and r["ts"]>=now-7*DAY]
            else:
                raise ValueError("bad operation")
            return self.enrich(dict(**summarize(rows),unknown=s["unknown"],
                                    withdrawal_review=s["review"]),rows)

    def release(self):
        with self.lock:
            self.state["pending"]=None
            self.save()

    def start_request(self,session,report):
        with self.lock:
            job=self.state["pending"]
            if (self.failed or not job or job.get("phase")!="reserved" or
                    any(k not in self.state["rows"] for k in job["ids"])):
                return None
            now=int(self.clock())
            target,extra=ev.evaluate_side(self.state,now,session,self.rotation)
            if extra.get("new_side_chat"):
                extra["handoff"]={"unknown":self.state["unknown"],"check_changes":True}
                if self.details:
                    eligible=[v for v in self.state["rows"].values() if self.outbound(v) and
                              v["ts"]>=self.details_since and not v.get("held")]
                    pending=[e for e in self.items(eligible) if e["state"] not in
                             ("elapsed","done","cancelled","ignored","snooze") and e["at"]>now-7*DAY]
                    extra["handoff"]["open"]=ev.digest_events(pending,8)
            report.update(extra)
            job.update(phase="request",chars=len(json.dumps(report,ensure_ascii=False)))
            self.save()
            return target

    def take(self,*,reserve=False):
        """Persist an in-flight reservation BEFORE the network call. One sender only."""
        with self.lock:
            s,now=self.state,int(self.clock())
            if self.failed or s["pending"]:
                return None
            today=day(now)
            for lane,interval in (("fast",45),("daily",0),("normal",600),("digest",10800)):
                if self.options.get("quiet_nights") and datetime.fromtimestamp(now,CN).hour in (23,0,1,2,3,4,5,6):
                    continue
                if lane=="daily":
                    if datetime.fromtimestamp(now,CN).hour<21 or s["daily"]==today:
                        continue
                    ids=[k for k,v in s["rows"].items() if day(v["ts"])==today and self.available(v,now)]
                else:
                    ids=[k for k,v in s["rows"].items() if v["lane"]==lane and k not in s["sent"] and self.available(v,now)]
                    review=lane=="fast" and s["review"]>0
                    first=min((s["rows"][i]["arrived"] for i in ids),default=0)
                    if (not ids and not review) or now<max(s["last"].get(lane,0),0 if review else first)+interval:
                        continue
                if not ids and not (lane=="fast" and s["review"]):
                    continue
                if lane!="daily":
                    ids=ids[:100]
                if lane=="fast":
                    # Include an unsent predecessor in the same batch, never notify it later as new.
                    indexed={id(v):k for k,v in s["rows"].items()}
                    chosen=set(ids)
                    for prior,change in related(s["rows"].values()):
                        pk=indexed[id(prior)]
                        if indexed[id(change)] in chosen and pk not in s["sent"] and pk not in chosen and self.available(prior,now):
                            ids.append(pk)
                            chosen.add(pk)
                if lane=="daily":
                    ids=[k for k in ids if s["rows"][k]["lane"]!="fast" or k in s["sent"]]
                    if not ids:
                        continue
                rows=[s["rows"][k] for k in ids]
                report=summarize(rows)
                if report["need_review"]:
                    selected=set(ids)
                    pool=[v for k,v in s["rows"].items() if self.outbound(v) and (v["action"]=="new" or k in selected)]
                    changes=summarize(pool)
                    report.update(possible_changes=changes["possible_changes"],
                                  omitted_changes=changes["omitted_changes"])
                report.update(kind=lane,partial=bool(s["gaps"] or s["trimmed"]),
                              withdrawal_review=s["review"])
                self.enrich(report,rows,outbound=True)
                ticket=secrets.token_hex(8)
                report["batch"]=ticket
                s["pending"]=dict(ids=ids,lane=lane,ts=now,review=s["review"],batch=ticket,
                                  phase="reserved" if reserve else "request")
                self.save()
                return report
            return None

    def finish(self,confirmed,receipt=None):
        with self.lock:
            s=self.state
            job=s["pending"]
            if not job:
                return
            if not confirmed:
                s["unknown"]+=1
                if "chat" in s:
                    s["chat"].pop("ticket",None)
            elif self.rotation and s.get("chat"):
                chat=s["chat"]
                chat["count"]+=1
                chat["chars"]+=job.get("chars",0)
                chat.pop("handoff",None)
            s["receipts"].append(dict(time=job["ts"],batch=job.get("batch","legacy"),
                stage="muse_ack" if confirmed else "unknown",count=len(job["ids"]),
                ack=key(receipt)[:20] if receipt else None))
            s["receipts"]=s["receipts"][-128:]
            s["review"]=max(0,s["review"]-job["review"])
            if job["lane"]=="daily":
                s["daily"]=day(job["ts"])
            for k in job["ids"]:
                row=s["rows"].get(k)
                if not row:
                    s["review"]+=1
                    continue
                if job["lane"]!="daily" or row["lane"]!="fast":
                    if confirmed:
                        s["sent"][k]=row["ts"]+(7 if "ordinary" in row["tags"] else 90)*DAY
                        row.pop("held",None)
                    elif k not in s["sent"]:
                        row["held"]=job.get("batch","legacy")
            s["last"][job["lane"]]=job["ts"]
            s["pending"]=None
            self.save()
