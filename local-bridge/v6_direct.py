"""Gadget V6 simulation. Device commands cannot select a source, account or target."""
import collections
import threading
import time

CATEGORIES=("紧急","截止与提交","会议与安排","待办与通知")
COMMANDS={
    "alpha.ping":"Check that this simulation is online.",
    "alpha.alerts":"Count synthetic flagged events by category. No private data.",
    "alpha.daily":"Get synthetic daily counts only. No text or identities.",
}


def specs():
    return {k:dict(description=v,required={},optional={}) for k,v in COMMANDS.items()}


class Simulation:
    """A narrow in-process projection. Discard everything but known categories."""
    def __init__(self, clock=time.monotonic):
        self._clock=clock
        self._calls=collections.deque()
        self._lock=threading.Lock()
        self._online=False
        self._counts=collections.Counter()
        self._claimed=False
        self._accepted=0
        self.queried=threading.Event()

    def set_online(self,value):
        with self._lock:
            self._online=value is True

    def snapshot(self, rows):
        # Replacing the snapshot also handles deduplication and withdrawals upstream.
        counts=collections.Counter()
        for row in rows[:20]:
            label=row.get("category")
            if type(label) is str and label in CATEGORIES:
                counts[label]+=1
        with self._lock:
            self._counts=counts

    @property
    def accepted(self):
        with self._lock:
            return self._accepted

    def invoke(self,name,params,timeout_ms=None):
        with self._lock:
            if not self._online:
                return {"ok":False,"error":"offline"}
            now=self._clock()
            while self._calls and now-self._calls[0]>=60:
                self._calls.popleft()
            if len(self._calls)>=8:
                return {"ok":False,"error":"rate_limited"}
            self._calls.append(now)
            if (type(name) is not str or name not in COMMANDS or
                    type(params) is not dict or params or
                    (timeout_ms is not None and (type(timeout_ms) is not int or timeout_ms<=0))):
                return {"ok":False,"error":"denied"}
            data={"simulation":True}
            if name=="alpha.ping":
                data["online"]=True
            elif name=="alpha.alerts":
                self.queried.set()
                data["categories"]={c:self._counts[c] for c in CATEGORIES if self._counts[c]}
            else:
                data["flagged"]=sum(self._counts.values())
            self._accepted+=1
            return {"ok":True,"payload":data}

    def claim_notice(self):
        # One-shot even after ambiguous delivery. Never interpolate a message body.
        with self._lock:
            if self._claimed or not self._online or not self._counts:
                return None
            self._claimed=True
            return ("【Alpha V6 模拟测试】这是一条虚构的会议提醒，没有读取微信。"
                    "仅调用当前设备的 alpha.alerts，无参数。请回复模拟事项数量。"
                    "如果工具不可用，只回复“工具不可用”。不要使用其他工具、保存记忆或发送通知。")


def sample():
    """Re-use only the local classifier rules. No account, event stream or database."""
    from digest import PRIVATE, RULES
    rows=[]
    for body in ("演示会议", "演示作业提交", "测试验证码 000000", "演示闲聊"):
        if not PRIVATE.search(body):
            for category,pattern in RULES:
                if pattern.search(body):
                    rows.append({"category":category})
                    break
    sim=Simulation()
    sim.snapshot(rows)
    return sim
