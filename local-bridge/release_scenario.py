"""Interactive-free simulation exercising the same local policy and delivery paths."""
from datetime import datetime
import asyncio
from release_policy import Desk,CN
from release_review import report
from release_source import Source,Tools
from release_runtime import deliver

class Memory:
    def load(self):
        return None
    def save(self,state):
        pass

def run():
    now=[int(datetime(2026,1,5,9,tzinfo=CN).timestamp())]
    d=Desk("sample",{"demo_a":"priority","demo_b":"normal"},"bot",Memory(),lambda:now[0],
           options=dict(rotation=True,details=True))
    s=Source(d,None,lambda:False)
    s.live=True
    t=Tools(s)
    t.online.set()
    for i,text in enumerate(["明天下午三点半开组会 https://example.invalid/demo",
                             "改到周六下午四点","改到下周三上午九点","验证码 123456",
                             "今晚交报告；明天的会议取消","已经提交作业","[图片]"]):
        d.ingest(dict(event="message.new",accountId="sample",sessionId="demo_a" if i<4 else "demo_b",
                      rawid=i+1,timestamp=now[0],content=text))
        now[0]+=1
    print("全部为虚构消息。未连接真实设备。")
    week=report(d,7)
    for item in week["items"]:
        print(item["room"],item["topic"],item["state"]," ".join(item["hints"]))
    print("覆盖提示",week["flags"])
    class Fake:
        def __init__(self):
            self.targets=[]
        async def send_chat(self,text,session_id):
            self.targets.append(session_id)
            return dict(ok=True,status=200,response={"message_id":"synthetic-"+str(len(self.targets))})
    conn=Fake()
    now[0]+=60
    d.state["chat"]=dict(chars=49000,count=25)
    asyncio.run(deliver(conn,d,"demo-side",lambda:True))
    ticket=d.state["chat"]["ticket"]
    result=t.invoke("alpha.context",dict(ticket=ticket,choice="new"))
    if not result["ok"]:
        raise RuntimeError("review failed")
    now[0]+=12000
    asyncio.run(deliver(conn,d,"demo-side",lambda:True))
    print("模拟 Muse 选择新旁聊，下一批切换成功",len(set(conn.targets))==2)
    print("模拟接收批次",len(conn.targets),"真实微信未连接")
    print("SIMULATED_OFFLINE")
