"""Local-only review surface, under the release process lock. Never connects to a service."""
from collections import Counter
from datetime import datetime
import json
from release_policy import Desk, CN, DAY, key, normalized, decide
import release_events as ev

OPTIONS={"space":"注册空间查看和标记请求，同账号其他会话也可能发起。逐次本机预览确认，可能显示近七天结构化事项",
         "details":"允许把固定事项分类、会话代号、随机引用、推测时间和人工状态发到 V6 旁聊",
         "rotation":"允许 Muse 凭单次授权码为 V6 摘要换旁聊，最多每天一次，不改变微信绑定",
         "quiet_nights":"北京时间 23:00 到 07:00 暂缓全部自动通知，包括紧急通知"}

def stamp(ts):
    return datetime.fromtimestamp(ts,CN).strftime("%Y-%m-%d %H:%M")

def report(d,days=1):
    now=int(d.clock())
    start=int(datetime.fromtimestamp(now,CN).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    start-=(days-1)*DAY
    rows=[v for v in d.state["rows"].values() if d.visible(v) and v["ts"]>=start]
    refs={v["ref"] for v in rows if "ref" in v}
    items=[e for e in d.items() if e["ref"].split("-")[0] in refs]
    return dict(start=stamp(start),end=stamp(now),messages=len(rows),
                rooms=dict(Counter(d.aliases[r["room"]] for r in rows)),
                flags={k:v[0] for k,v in d.state["coverage"].items() if v[1]>=start},
                missing_rooms=len(d.state["gaps"]),unknown=d.state["unknown"],
                held=sum(bool(v.get("held")) for v in rows),
                **ev.digest_events(items,limit=100))

def attach(d,ref,text):
    """Accept a user-supplied local transcript, never open a file or follow a URL."""
    if not isinstance(text,str) or not 0<len(text)<=4096:
        raise ValueError()
    safe=normalized(ev.URL.sub(" ",text))
    parts=ev.parts(safe,int(d.clock()),CN,decide) if safe else []
    if not 1<=len(parts)<=8:
        raise ValueError()
    with d.lock:
        for r in d.state["rows"].values():
            if (r.get("ref","")+"-1"==ref and r["tags"]==["attachment"] and d.visible(r)
                    and not r.get("held") and not d.state["pending"]):
                # Use source time, not transcription time. Human review never triggers a send.
                r.update(parts=ev.parts(safe,r["ts"],CN,decide),feedback={},transcribed=True,
                         tags=["attachment","review"],action="ask")
                d.save()
                return
        raise ValueError()

def configure_options(policy,config,options):
    new=dict(config,options=options)
    policy.save(new)
    if policy.load()!=new:
        raise ValueError("save")
    config.update(new)

def manage(root):
    import getpass
    from release_runtime import Sealed,device
    policy=Sealed(root/"policy.dpapi")
    config=policy.load()
    dev=device(Sealed(root/"device.dpapi").load())
    if config["owner"]!=key(dev["node"],dev["session"],dev["vm"]):
        raise ValueError()
    data=Sealed(root/"signals.dpapi")
    print("V6 本机管理。请勿在共享屏幕时查看。以下操作不会启动桥。")
    while True:
        opts=dict(config.get("options",{}))
        d=Desk(config["account"],config["rooms"],config["bot"],data,options=opts)
        print("today / week / status / receipts / attempts / mark 引用 状态 / attach 引用")
        print("level r1 quiet|normal|priority（对未来收到的消息生效）")
        print("limit r1 history|repair / restore r1 history|repair（仍须全局允许）")
        print("pause r1 / resume r1 / set details|rotation|quiet_nights|space on|off")
        print("resolve 批次 received|retry / 回车退出。状态可用 open done cancelled ignored snooze")
        cmd=input("> ").split()
        if not cmd:
            return
        try:
            if cmd in (["today"],["week"]):
                print(json.dumps(report(d,1 if cmd[0]=="today" else 7),ensure_ascii=False,indent=2))
            elif cmd==["status"]:
                print(dict(rooms=len(d.rooms),disabled=sorted(d.disabled),auto=config["auto"],
                           history=config["history"],recover=config["recover"],options=opts,
                           paused=d.state.get("paused",False),gaps=len(d.state["gaps"]),
                           coverage=d.state["coverage"],unknown=d.state["unknown"],
                           ack_batches=d.state.get("chat",{}).get("count",0)))
            elif cmd==["receipts"]:
                for row in d.state["receipts"]:
                    print(stamp(row["time"]),row["batch"],row["stage"],row["count"])
            elif cmd==["attempts"]:
                print("近24小时查询尝试和通过本地复核的次数",
                      *[sum(t>d.clock()-DAY for t in d.state[k]) for k in ("attempts","quota")])
                for row in d.state["audit"]:
                    print(stamp(row["ts"]),row["room"],row["result"])
            elif len(cmd)==3 and cmd[0]=="mark":
                d.review(cmd[1],cmd[2])
            elif len(cmd)==2 and cmd[0]=="attach":
                attach(d,cmd[1],getpass.getpass("原文仅本机分析。若已授权事项，分类可能进入摘要。粘贴已核实转写："))
            elif len(cmd)==3 and cmd[0]=="resolve":
                if input("请先核实投递结果。重试可能重复，输入 YES 确认：")=="YES":
                    d.resolve(cmd[1],cmd[2])
            elif (len(cmd)==3 and cmd[0]=="level" and cmd[1] in d.aliases.values()
                  and cmd[2] in ("quiet","normal","priority")):
                if input("仅变更新消息的优先级，quiet 仍会汇总。输入 YES 确认：")=="YES":
                    opts.setdefault("levels",{})[cmd[1]]=cmd[2]
                    configure_options(policy,config,opts)
            elif (len(cmd)==3 and cmd[0] in ("limit","restore") and cmd[1] in d.aliases.values()
                  and cmd[2] in ("history","repair")):
                field="no_"+cmd[2]
                restricted=set(opts.get(field,[]))
                if cmd[0]=="limit":
                    restricted.add(cmd[1])
                elif input("恢复后仅按原有全局授权处理，可能涉及已有历史。输入 YES 确认：")=="YES":
                    restricted.discard(cmd[1])
                opts[field]=sorted(restricted)
                configure_options(policy,config,opts)
            elif len(cmd)==2 and cmd[0] in ("pause","resume") and cmd[1] in d.aliases.values():
                if cmd[0]=="pause":
                    d.disabled.add(cmd[1])
                elif input("恢复后历史统计可见，仅新消息参与自动投递。输入 YES 确认：")=="YES":
                    d.disabled.discard(cmd[1])
                    opts.setdefault("since",{})[cmd[1]]=int(d.clock())+1
                configure_options(policy,config,dict(opts,paused_rooms=sorted(d.disabled)))
            elif len(cmd)==3 and cmd[0]=="set" and cmd[1] in OPTIONS and cmd[2] in ("on","off"):
                enable=cmd[2]=="on"
                if not enable or input(OPTIONS[cmd[1]]+"，输入 YES 确认：")=="YES":
                    if cmd[1]=="details" and enable and not opts.get("details"):
                        opts["details_since"]=int(d.clock())+1
                    opts[cmd[1]]=enable
                    if cmd[1]=="rotation" and not enable:
                        d.state.pop("chat",None)
                        d.save()
                    configure_options(policy,config,opts)
            else:
                print("命令或参数不匹配。")
        except ValueError:
            print("未能完成。请核对参数、授权和事项状态。")
