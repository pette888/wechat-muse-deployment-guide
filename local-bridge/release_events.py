"""Local typed events. Only fixed labels, aliases and time tokens can leave this layer."""
from datetime import datetime,timedelta
from collections import Counter
import re
import secrets
import uuid

# No arbitrary extracted noun phrases, filenames, sender names, URLs or attachment bytes.
TOPICS = (
    ("seminar","组会"),("exam","考试"),("interview","面试"),("defense","答辩"),
    ("class","上课|课程安排|调课|停课"),("meeting","会议|开会|见面|集合"),
    ("report","报告"),("paper","论文"),("assignment","作业"),("registration","报名")
)
MEDIA = {"[图片]":"image","[语音]":"voice","[文件]":"file","[视频]":"video",
         "[合并转发]":"forward","[引用]":"quote"}
DONE = re.compile(r"(?<!未)(?<!没)(?:已经|已)(?:提交|上交|完成|交了|回复|确认提交)|交完了|提交成功|不用再提醒")
QUESTION = re.compile(r"假如|如果|是否|考虑|建议|要不要|能否|可以吗|[吗么？?]")
NOT_CANCEL = re.compile(r"(?:没有|并未|未|暂不|不再|不要|不用|没|不)取消|取消不了|不改期|不延期|没改期")
URL = re.compile(r"(?:https?://|www\.)[^\s，。；！？、（）【】<>]+",re.I)
MODES = ("open","done","ignored","cancelled","snooze")
WEEK = "一二三四五六日"
CN_NUM = "零一二三四五六七八九十"
DAY = 86400

def number(s):
    if s.isdecimal():
        return int(s)
    s=s.replace("两","二")
    if "十" in s:
        a,b=s.split("十",1)
        return (CN_NUM.index(a) if a else 1)*10+(CN_NUM.index(b) if b else 0)
    return CN_NUM.index(s)

def due(hints,ts,tz):
    """Conservative local interpretation, never infer missing meridiem or a year rollover."""
    base=datetime.fromtimestamp(ts,tz)
    days=set()
    hours=set()
    try:
        for x in hints:
            if x in ("今天","今晚","今早","明早","明天","后天"):
                days.add(base.date()+timedelta(days=2 if x=="后天" else int(x.startswith("明"))))
            elif "周" in x or "星期" in x:
                delta=WEEK.index(x[-1].replace("天","日"))-base.weekday()
                if x.startswith("下"):
                    delta+=7
                elif delta<0:
                    return None
                days.add(base.date()+timedelta(days=delta))
            elif "月" in x:
                m,d=map(int,x[:-1].split("月"))
                days.add(base.replace(month=m,day=d).date())
            elif ":" in x or "点" in x:
                h,m=re.split("点|:",x)
                hour=number(h)
                minute=30 if m=="半" else number(m.rstrip("分")) if m else 0
                if 1<=hour<12:
                    if set(hints)&{"下午","晚上","今晚","中午"}:
                        hour+=12
                    elif not (set(hints)&{"上午","早上","今早","明早","凌晨"}) and not (":" in x and x.startswith("0")):
                        return None
                hours.add((hour,minute))
        if len(days)==len(hours)==1:
            h,m=next(iter(hours))
            dt=datetime.combine(next(iter(days)),base.time(),tzinfo=tz)
            return int(dt.replace(hour=h,minute=m,second=0,microsecond=0).timestamp())
    except (ValueError,OverflowError):
        pass
    return None

def parts(body,ts,tz,decide):
    # Preserve separate obligations when only one clause announces a change.
    clauses=re.split(r"[；;。！\n]+|[，,](?=[^，,。；]{0,24}(?:会议|组会|提交|交报告|作业|考试|答辩))",body)
    if len(clauses)>1 and not all(decide(c)[1]!=["ordinary"] for c in clauses if c.strip()):
        clauses=re.split(r"[；;。！\n]+",body)
    out=[]
    for clause in clauses:
        if not clause.strip():
            continue
        action,tags,hints=decide(clause)
        if tags==["ordinary"]:
            continue
        topics=[k for k,pattern in TOPICS if re.search(pattern,clause)]
        out.append(dict(action=action,tags=tags,when=hints,topic=topics[0] if len(topics)==1 else "other",
                        due=due(hints,ts,tz),ambiguous=len(topics)>1))
    return out

def events(rows,aliases,now):
    """Rebuild the timeline from active evidence; withdrawal naturally removes that revision."""
    active={}
    result=[]
    for row in sorted(rows,key=lambda r:r["ts"]):
        room=aliases.get(row["room"])
        if not room:
            continue
        for n,p in enumerate(row.get("parts",[])):
            ref=row["ref"]+"-"+str(n+1)
            state={"move":"proposed","cancel":"cancel_review","done":"done_review",
                   "ask":"question"}.get(p["action"],"pending")
            if p["ambiguous"]:
                state="review"
            event=dict(ref=ref,room=room,topic=p["topic"],tags=p["tags"],hints=p["when"],
                       at=row["ts"],due=p["due"],state=state,action=p["action"])
            candidates=active.setdefault(room,[])
            candidates[:]=[v for v in candidates if v["at"]>=row["ts"]-21600]
            if p["action"] in ("move","cancel","done") and not p["ambiguous"]:
                matches=[v for v in candidates if p["topic"]=="other" or v["topic"]==p["topic"]]
                if len(matches)==1 and matches[0]["at"]<event["at"]:
                    old=matches[0]
                    event.update(previous=old["ref"],topic=old["topic"])
                    if p["action"]=="move":
                        candidates[candidates.index(old)]=event
                        if old["state"] in ("pending","elapsed","proposed"):
                            old["state"]="change_review"
                else:
                    event["state"]="review"
            elif p["action"]=="new" and set(p["tags"])&{"meeting","deadline","todo","reply"}:
                candidates.append(event)
            override=row.get("feedback",{}).get(str(n+1))
            if override:
                event["state"]=override["state"]
                if override["state"]=="snooze" and now>=override["until"]:
                    event["state"]="open"
            if event["state"] in ("pending","open") and p["due"] and p["due"]<now:
                event["state"]="elapsed"
            result.append(event)
    return result

def digest_events(items,limit=24):
    counts=Counter(x["state"] for x in items)
    rank={"open":0,"review":1,"cancel_review":1,"proposed":1,"pending":2,"elapsed":5,
          "ignored":6,"cancelled":6,"done":6,"snooze":6}
    ordered=sorted(items,key=lambda x:(rank.get(x["state"],3),x["due"] or 10**12,-x["at"]))
    return dict(items=ordered[:limit],states=dict(counts),omitted=max(0,len(items)-limit))

def evaluate_side(state,now,session,enabled):
    """Local volume is only a proxy. Ask Muse to decide, never infer a context window size."""
    current=state.setdefault("chat",dict(count=0,chars=0))
    if not enabled:
        return session,{}
    extra={}
    if current.get("switch") and now-current.get("last",0)>=DAY:
        current=dict(count=0,chars=0,last=now,id=str(uuid.uuid4()),handoff=True)
        state["chat"]=current
    if current.get("handoff"):
        extra["new_side_chat"]=True
    if ((current["count"]>=24 or current["chars"]>=48000) and not current.get("switch")
            and now>=current.get("next",0) and now-current.get("last",0)>=DAY):
        ticket=secrets.token_hex(16)
        current.update(ticket=ticket,expires=now+600,next=now+3600)
        extra["review_context"]=dict(ticket=ticket,batches=current["count"],
                                     outgoing_chars=current["chars"])
    return current.get("id",session),extra

def advise(state,now,p):
    c=state.get("chat",{})
    if (set(p)!={"ticket","choice"} or type(p["ticket"]) is not str or
            not re.fullmatch("[0-9a-f]{32}",p["ticket"]) or p["choice"] not in ("keep","new") or
            now>=c.get("expires",0) or not c.get("ticket") or
            not secrets.compare_digest(p["ticket"],c["ticket"])):
        raise ValueError("invalid review")
    c.pop("ticket")
    c["switch"]=p["choice"]=="new"
    return dict(next_batch=c["switch"])
