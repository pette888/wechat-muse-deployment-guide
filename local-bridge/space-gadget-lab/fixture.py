"""A single in-memory V6 fixture. No Alpha client, deployment, disk store or outbound channel."""
from copy import deepcopy
from datetime import datetime
import hashlib
import hmac
import json
import re
import threading
import time
import uuid

from release_policy import CN, DAY, Desk
from release_source import Source, Tools

READ, MARK = "alpha.space", "alpha.mark"
PLAN = (
    (READ, {"view": "today"}),
    (READ, {"view": "week"}),
    (READ, {"view": "status"}),
    (MARK, {"ref": "A", "mode": "done"}),
    (MARK, {"ref": "B", "mode": "cancelled"}),
    (READ, {"view": "today"}),
)
TTL = 240
CODE = "23YDC"
FIXED_NOW = int(datetime(2026, 1, 5, 10, tzinfo=CN).timestamp())
SAMPLES = {
    "A": (-10, "明天下午三点开组会"),
    "B": (-5, "今晚十点前提交报告"),
    "C": (-2*DAY, "下周三开会"),
}


def sha(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def digest_ok(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def uuid_ok(value):
    if type(value) is not str or len(value) != 36:
        return False
    try:
        return str(uuid.UUID(value, version=4)) == value
    except ValueError:
        return False


def require(condition):
    if not condition:
        raise ValueError("invalid simulation state")


def advertised():
    # Keep the existing V6 tool definitions and narrow the simulation interface.
    from release_source import commands
    specs = commands(False, space=True)
    result = {}
    for name in (READ, MARK):
        command = deepcopy(specs[name])
        command["description"] = "Private simulation only. Use exactly the assigned step once."
        command["required"].update({
            "step": {"type": "string", "description": "Exact one-character step 1 to 6."},
            "grant": {"type": "string", "description": "This short-lived simulation task only."},
        })
        if name == MARK:
            command["required"]["ref"]["description"] = "A or B, simulation only."
            command["required"]["mode"]["description"] = "A: done. B: cancelled."
        result[name] = command
    return result


class Memory:
    """Never open or receive a file, connection or caller-provided data source."""
    def __init__(self):
        self.image = None

    def load(self):
        return deepcopy(self.image)

    def save(self, state):
        self.image = deepcopy(state)


class Fixture:
    def __init__(self):
        self.store = Memory()
        self.desk = self.open()
        for label, (offset, body) in SAMPLES.items():
            # ingest()'s return value concerns immediate notification, not retention.
            self.desk.ingest(dict(event="message.new", accountId="lab-account",
                                  sessionId="lab-room", timestamp=FIXED_NOW+offset,
                                  rawid="lab-"+label, content=body))
        items = self.desk.items()
        require(len(items) == len(SAMPLES))
        self.refs = {}
        for label, (offset, _) in SAMPLES.items():
            [row] = [x for x in items if x["at"] == FIXED_NOW + offset]
            require(row["state"] == "pending")
            self.refs[label] = row["ref"]
        require(len(set(self.refs.values())) == 3)
        # No Alpha instance, worker, network queries, reminder delivery or live state.
        self.source = Source(self.desk, None, lambda: False)
        self.source.live = True
        self.tools = Tools(self.source, space_approve=self.approve_fixture)
        self.tools.names = {k: self.tools.names[k] for k in (READ, MARK)}
        self.current = None
        self.tools.online.set()
        self.counts = []

    def open(self):
        return Desk("lab-account", {"lab-room": "normal"}, "lab-bot", self.store,
                    lambda: FIXED_NOW, options={"space": True})

    def approve_fixture(self, name, preview):
        # This decision exists solely for the three generated rows in this process.
        if (self.source.desk is not self.desk or self.desk.db is not self.store
                or self.source.client is not None or self.current is None):
            return False
        expected_name, params = PLAN[self.current]
        obj = json.loads(preview)
        if expected_name != name:
            return False
        if name == MARK:
            return (obj["requested"] == params["mode"] and
                    obj["item"]["ref"] == self.refs[params["ref"]] and
                    obj["item"]["state"] == "pending")
        if params["view"] == "status":
            return obj["online"] is True and not obj["partial"]
        labels = "ABC" if params["view"] == "week" else "AB"
        return (obj["omitted"] == 0 and len(obj["items"]) == len(labels) and
                {v["ref"] for v in obj["items"]} == {self.refs[x] for x in labels})

    def run(self, index, timeout_ms):
        name, params = PLAN[index]
        local = dict(params)
        if name == MARK:
            local["ref"] = self.refs[params["ref"]]
        self.current = index
        try:
            response = self.tools.invoke(name, local, timeout_ms)
        finally:
            self.current = None
        require(response.get("ok") is True)
        data = response["payload"]
        if name == MARK:
            require(data == {"ref": local["ref"], "state": local["mode"]})
            return {"ref": params["ref"], "state": data["state"]}
        if params["view"] == "status":
            require(data["online"] is True and data["gaps"] == 0 and data["unknown"] == 0)
            self.counts.append("Y")
            return {"online": True, "gaps": 0, "unknown": 0}
        labels = "ABC" if params["view"] == "week" else "AB"
        actual = {x["ref"]: x["state"] for x in data["items"]}
        rows = {k: actual[self.refs[k]] for k in labels}
        require(len(actual) == len(labels) == data["messages"])
        if index < 5:
            require(all(value == "pending" for value in rows.values()))
            self.counts.append(str(len(rows)))
        else:
            require(rows == {"A": "done", "B": "cancelled"})
            saved = {x["ref"]: x["state"] for x in self.open().items()}
            require({k: saved[self.refs[k]] for k in "ABC"} == dict(rows, C="pending"))
        public = {"items": [{"ref": k, "state": v} for k, v in rows.items()],
                  "messages": len(rows)}
        if index == 5:
            code = "".join(self.counts) + rows["A"][0].upper() + rows["B"][0].upper()
            require(code == CODE)
            public["code"] = code
        return public

    def stop(self):
        self.source.stop.set()
        self.tools.online.clear()
        self.source.live = False
        self.store.image = None


class Trial:
    """Only a fixed, single-use sequence; a grant proves possession, not native caller ID."""
    def __init__(self, commitment, *, owned, clock=time.monotonic):
        require(digest_ok(commitment) and callable(owned))
        self.commitment = commitment
        self.owned = owned
        self.clock = clock
        self.fixture = Fixture()
        self.idle = threading.RLock()
        self.deadline = None
        self.terminal = None
        self.progress = 0
        self.receipt = None
        self.expected = None

    def arm(self):
        with self.idle:
            require(not self.terminal and self.deadline is None and self.owned())
            self.receipt = str(uuid.uuid4())
            self.expected = sha(self.commitment+"|"+self.receipt+"|"+CODE)
            self.deadline = self.clock()+TTL
            return self.expected

    def active(self):
        return (self.deadline is not None and self.clock() < self.deadline and
                self.terminal is None and self.owned())

    def close(self, reason="closed"):
        with self.idle:
            self.terminal = self.terminal or reason
            self.receipt = None
            if self.fixture is not None:
                self.fixture.stop()
                self.fixture = None

    def invoke(self, name, params, timeout_ms=None):
        with self.idle:
            no = {"ok": False, "error": "unavailable"}
            if self.terminal or self.deadline is None:
                return no
            try:
                require(self.active() and self.progress < len(PLAN))
                require(timeout_ms is None or (type(timeout_ms) is int and timeout_ms > 0))
                required, args = PLAN[self.progress]
                require(type(name) is str and name == required and type(params) is dict)
                require(set(params) == set(args).union(("grant", "step")))
                require(all(type(v) is str and len(v) <= 36 for v in params.values()))
                require(params["step"] == str(self.progress+1))
                require(all(params[k] == v for k, v in args.items()))
                require(uuid_ok(params["grant"]))
                require(hmac.compare_digest(sha(params["grant"]), self.commitment))
                result = self.fixture.run(self.progress, timeout_ms)
                require(self.active())
                self.progress += 1
                if self.progress == len(PLAN):
                    result["receipt"] = self.receipt
                    require(self.match(result))
                    self.close("issued")
                return {"ok": True, "payload": result}
            except Exception:
                self.close("refused")
                return no

    def match(self, data):
        return (self.progress == len(PLAN) and type(data) is dict and
                set(data) == {"receipt", "code", "messages", "items"} and
                type(data["messages"]) is int and data["messages"] == 2 and
                data["items"] == [{"ref": "A", "state": "done"}, {"ref": "B", "state": "cancelled"}] and
                uuid_ok(data.get("receipt")) and data.get("code") == CODE and
                digest_ok(self.expected) and hmac.compare_digest(
                    self.expected, sha(self.commitment+"|"+data["receipt"]+"|"+data["code"])))
