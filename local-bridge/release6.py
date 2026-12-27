"""V6 release launcher. No arguments runs the in-memory demonstration."""
import sys
from pathlib import Path
if __name__=="__main__":
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        sys.exit("Use python -I -B -X utf8 release6.py")
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from release_policy import Desk, key


def demo():
    from datetime import datetime
    from release_policy import CN
    from release_source import Source,Tools
    import json
    class Memory:
        def load(self):
            return None
        def save(self,state):
            pass
    now=[int(datetime(2026,1,5,13,0,tzinfo=CN).timestamp())]
    d=Desk("demo",{"demo-group":"normal"},"excluded",Memory(),lambda:now[0])
    for i,text in enumerate(("明天下午三点开组会","改到周五下午三点，地点不变",
                            "不是很紧急","验证码 123456","普通聊天")):
        d.ingest(dict(event="message.new",sessionId="demo-group",accountId="demo",
                      timestamp=now[0],rawid=i+1,content=text))
        now[0]+=1
    s=Source(d,None,lambda:False)
    s.live=True  # simulated healthy source, no network
    t=Tools(s)
    t.online.set()
    print("本地模拟，不连接 Alpha 或 Muse")
    summary=t.invoke("alpha.daily",{})["payload"]
    print("虚构样本 5 条，其中 1 条验证码在本地排除。")
    print("组会 1 条，改期 1 条，普通 2 条。改期需要核实，普通消息留给汇总。")
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    now[0]+=60
    print("待核对的变更",json.dumps(d.take(),ensure_ascii=False))
    d.finish(True)
    t.online.clear()
    print("SIMULATED_OFFLINE")


def configure(root):
    import getpass
    from release_runtime import Sealed, device
    from alpha_client import Alpha
    if not sys.stdin.isatty():
        raise ValueError()
    store=Sealed(root/"policy.dpapi")
    previous=store.load()
    d=device(Sealed(root/"device.dpapi").load())
    owner=key(d["node"],d["session"],d["vm"])
    if previous and previous.get("owner")!=owner:
        raise ValueError("device changed")
    if previous:
        print("已有策略。仅可复核相同账号、ClawBot 和会话范围，更新开关与令牌。")
    print("只写本机正式配置，不会启动。请使用本机终端，输入均隐藏。")
    def read(prompt):
        value=getpass.getpass(prompt).strip()
        if not 0<len(value)<=256 or not value.isprintable():
            raise ValueError()
        return value
    alpha=read("Alpha API 令牌：")
    Alpha(alpha)
    account=read("已核对的账号 ID：")
    bot=read("必须排除的 ClawBot 会话 ID：")
    rooms={}
    for n in range(1,33):
        level=input(f"r{n}，输入 priority、normal 或 quiet，回车完成：").strip()
        if not level:
            break
        if level not in ("priority","normal","quiet"):
            raise ValueError()
        room=read("已获准分析的会话 ID：")
        if room in rooms or room in (bot,account):
            raise ValueError()
        rooms[room]=level
    if not rooms:
        raise ValueError()
    if previous and (account!=previous["account"] or bot!=previous["bot"] or
                     list(rooms.items())!=list(previous["rooms"].items())):
        raise ValueError("scope changed")
    def yes(description):
        return input(description+" 输入 YES 开启，直接回车关闭：")=="YES"
    if not yes("我理解已配对设备的只读工具可能被其他 Muse 会话调用，同意开放统计查询"):
        return
    auto=yes("自动向正式设备独立旁聊发送分类、数量和时间线索？")
    if auto and not yes("确认已安排单一提醒来源，避免与 V5 的原有任务重复"):
        return
    history=yes("允许主动查询原文？每次仍须在电脑确认。")
    recover=yes("允许按上述名单独立查历史，补最近六小时断线缺口？该操作独立于 Alpha 推送筛选。")
    if not yes("确认加密保存上述本地策略？"):
        return
    signals=Sealed(root/"signals.dpapi")
    existing=signals.load()
    paused=bool(existing and existing.get("paused"))
    if paused and not yes("检测到 Alpha 推送筛选有变，确认已在本机核对，允许恢复相同范围"):
        return
    import time
    options=dict((previous or {}).get("options",{}))
    if auto and not (previous or {}).get("auto"):
        options["auto_since"]=int(time.time())+1
    store.save(dict(alpha=alpha,account=account,rooms=rooms,bot=bot,auto=auto,
                    recover=recover,history=history,owner=owner,allow_queries=True,
                    options=options))
    if paused:
        existing.update(paused=False,trimmed=True)
        signals.save(existing)
    print("已保存，未启动。")


def main(args):
    if args in ([],["--simulate"]):
        demo()
        return
    if args==["--scenario"]:
        from release_scenario import run
        run()
        return
    if args==["--prepare"]:
        from release_runtime import ROOT,secure_folder
        secure_folder(ROOT,create=True)
        print("已准备空的正式目录。")
        return
    if args not in (["--pair"],["--configure"],["--live"],["--review"]):
        raise ValueError("unknown command")
    import logging
    logging.disable(logging.CRITICAL)
    from release_runtime import ROOT,exclusive,Sealed,run
    if args==["--live"]:
        if not sys.stdin.isatty() or input("此操作会接入真实 Alpha 和 Muse。确认独立设备和授权范围后输入 LIVE 启动：")!="LIVE":
            raise ValueError("explicit opt in required")
        run()
        return
    with exclusive(ROOT):
        if args==["--review"]:
            if not sys.stdin.isatty():
                raise ValueError()
            from release_review import manage
            manage(ROOT)
        elif args==["--configure"]:
            configure(ROOT)
        else:
            import v6_pair
            v6_pair.main(Sealed(ROOT/"device.dpapi"))


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("STOPPED")
    except Exception:
        print("已安全停止。请核对独立目录、配对、权限、账号及连接，详细内容不写入日志。")
        sys.exit(2)
