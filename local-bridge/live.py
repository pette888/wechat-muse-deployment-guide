"""V14 scheduled compatibility endpoint. Preserves V4 API and V3 wire format."""
import sys
from pathlib import Path
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ctypes as ct
from ctypes import wintypes as wt
import datetime as dt
import hashlib
import json
import os
import threading
import time
import re
import secrets
from bridge import ID, plain, publish
from alpha_client import Alpha, AlphaError, HTTP_OPS
from media_bridge import MediaBridge
from alpha_mcp import Catalog, READ, EXPORT
from pages import Pages
from routing import Router
from digest import Digest
from echo_filter import EchoFilter

ROOT = Path(r"D:\MuseBridge\temp\Muse-Alpha-V3")
PRIVATE = Path(r"D:\MuseBridge\outputs\data\Muse-Alpha-V3\private")
LOCAL = {"alerts", "daily", "memory", "recent"}
os_lock = threading.Lock()


def request_json(path):
    if not plain(path) or not path.is_file():
        raise ValueError()
    with path.open("rb") as f:
        raw=f.read(1048577)
    if len(raw)>1048576:
        raise AlphaError("TOO_LARGE")
    return json.loads(raw.decode("utf-8-sig"))


def emit(kind, **values):
    with os_lock:
        print(json.dumps(dict(kind=kind, **values), ensure_ascii=True), flush=True)


def check_owner():
    # Verify the listening executable before disclosing a local API credential.
    net = ct.WinDLL("iphlpapi").GetExtendedTcpTable
    count = wt.DWORD()
    net(None, ct.byref(count), False, 2, 3, 0)
    if not count.value:
        raise AlphaError("OFFLINE")
    buf = ct.create_string_buffer(count.value)
    if net(buf, ct.byref(count), False, 2, 3, 0):
        raise AlphaError("OFFLINE")
    import struct
    for i in range(struct.unpack_from("<I", buf)[0]):
        _, addr, port, _, _, pid = struct.unpack_from("<6I", buf, 4 + i * 24)
        if addr != 0x0100007f or port != int.from_bytes((5031).to_bytes(2,"big"),"little"):
            continue
        k = ct.WinDLL("kernel32")
        k.OpenProcess.restype = wt.HANDLE
        h = k.OpenProcess(0x1000, 0, pid)
        if not h:
            raise AlphaError("OWNER")
        try:
            path = ct.create_unicode_buffer(32768)
            size = wt.DWORD(len(path))
            if k.QueryFullProcessImageNameW(wt.HANDLE(h), 0, path, ct.byref(size)):
                if path.value.lower() == r"d:\alpha\alpha.exe":
                    return
        finally:
            k.CloseHandle(wt.HANDLE(h))
        raise AlphaError("OWNER")
    raise AlphaError("OFFLINE")


def safe_error(exc):
    code = str(exc)
    if isinstance(exc, AlphaError) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,44}", code):
        return code
    if isinstance(exc, (ValueError, TypeError, RecursionError)):
        return "BAD_REQUEST"
    return "LOCAL_ERROR"


class Service:
    def __init__(self, client, store, root, verify=check_owner, send=emit, single=False):
        self.client, self.store, self.root = client, store, root
        self.verify, self.send = verify, send
        self.stop = threading.Event()
        self.stream_state = "CONNECTING"
        self.last_notice = float("-inf")
        self.last_update = 0
        self.count = 0
        self.reads = {}
        self.last_scan = 0
        self.started = time.time()
        self.run_id = secrets.token_hex(4)
        self.report = None
        self.written = set()
        self.completed = set()
        self.media = MediaBridge(client,verify)
        self.pages = Pages()
        self.catalog = Catalog(client,verify,self.media,single)
        self.export_since = float("inf")
        self.router = Router(self)
        self.next_check = 0
        self.counts = dict(nativeCount=0,extensionCount=0,unavailableCount=0,controlledCount=0)
        self.stream_errors=0
        self.last_failure=None
        self.live_since=0
        self.available = None
        self.mcp_state = "CHECKING"
        self.history = None
        self.sync_failed = False

    def sync(self):
        while not self.stop.is_set():
            try:
                self.history.run()
                self.sync_failed=False
            except Exception:
                self.sync_failed=True
            self.stop.wait(120 if self.history.status()["state"]=="error" else 1800)

    def history_status(self):
        if self.history is None:
            return {"state":"OFF","sessions":0,"pages":0,"errors":0}
        info=dict(self.history.status())
        code=getattr(self.history,"last_error",None)
        if isinstance(code,str):
            info.update(lastError=code)
        if self.sync_failed:
            info.update(state="FAILED",errors=info["errors"]+1)
        return info

    def check_tools(self,refresh=False):
        try:
            summary=self.router.refresh(refresh)
            self.available=summary["available"]
            self.counts=dict(nativeCount=summary["nativeCount"],extensionCount=summary["extensionCount"],
                             unavailableCount=len(summary["unavailable"]),controlledCount=len(summary["controlled"]))
            self.mcp_state="OK"
            self.next_check=time.monotonic()+300
            return summary
        except Exception as exc:
            self.mcp_state=safe_error(exc)
            self.available=None
            self.router.summary=None
            self.next_check=time.monotonic()+60
            raise

    def refresh(self):
        try:
            self.check_tools(True)
        except Exception:
            self.send("status",**self.status())

    def set_export(self,enabled):
        if type(enabled) is not bool:
            raise ValueError()
        self.export_since=time.time() if enabled else float("inf")
        self.catalog.export_enabled=enabled
        self.next_check=0

    def stream(self):
        delay = 2
        while not self.stop.is_set():
            try:
                self.verify()
                for e in self.client.stream(self.stop):
                    if self.stop.is_set():
                        return
                    if e.get("accountId") and str(e["accountId"]) != self.client.account:
                        continue
                    if e.get("event") == "stream.ready":
                        self.stream_state = "LIVE"
                        self.live_since=int(time.time())
                    elif e.get("event") in ("stream.error","push.filter_changed","push.session_limit"):
                        from alpha_client import stream_code
                        raise AlphaError(stream_code(e,"STREAM_ERROR"))
                    elif e.get("event") in ("message.new","message.revoke"):
                        self.stream_state = "LIVE"
                        if not self.live_since:
                            self.live_since=int(time.time())
                        delay=2
                        important = self.store.ingest(e)
                        self.last_update = int(time.time())
                        if important and time.monotonic() - self.last_notice > 30:
                            self.last_notice = time.monotonic()
                            self.send("alert")
                self.stream_state = "DISCONNECTED"
            except Exception as exc:
                self.stream_state = safe_error(exc)
            if self.stop.is_set():
                break
            now=int(time.time())
            if self.live_since and now-self.live_since>=45:
                delay=2
            self.live_since=0
            self.stream_errors+=1
            self.last_failure={"time":now,"code":self.stream_state}
            if self.stop.wait(delay):
                break
            delay = min(15 if self.stream_state!="HTTP_409" else 60, delay*2)

    def status(self):
        echo = getattr(self.store, "echo", None)
        return dict(mode="live", stream=self.stream_state, started=int(self.started),
                    updated=int(time.time()), lastEvent=self.last_update,
                    run=self.run_id, handled=self.count, report=self.report, digestReads=self.reads,
                    version=3,mcp=self.mcp_state,available=self.available,documented=len(READ),
                    bridgeVersion=4,exportEnabled=self.catalog.export_enabled,
                    appVersion=5, echoFilter=echo is not None,
                    **getattr(self.store,"review_status",{}),
                    echoHidden=int(bool(getattr(self.store,"hidden_id",0))),
                    echoSkipped=echo.filtered if echo is not None else 0,
                    echoUnresolved=echo.unresolved if echo is not None else 0,
                    streamErrors=self.stream_errors,lastStreamError=self.last_failure,liveSince=self.live_since,
                    history=self.history_status(),**self.counts)

    def answer(self, rid, doc):
        if not isinstance(doc,dict) or doc.get("id") != rid:
            raise ValueError()
        op = doc.get("type")
        params = {k:v for k,v in doc.items() if k not in ("id","type","chunked")}
        if not isinstance(op,str) or type(doc.get("chunked",False)) is not bool:
            raise ValueError()
        if op == "ping" and not params:
            return dict(pong=True, **self.status())
        if op=="capabilities" and not params:
            try:
                catalog=self.check_tools()
            except AlphaError:
                catalog={}
            return dict(http=sorted(HTTP_OPS),mcp=catalog.get("availableNames",[]),documentedNames=sorted(READ),
                        native=catalog.get("native",[]),extensions=catalog.get("extensions",[]),
                        controlled=catalog.get("controlled",[]),unavailable=catalog.get("unavailable",[]),
                        local=sorted(LOCAL),bridgeVersion=4,
                        protocol=["ping","capabilities","tools","schema","mcp","media","chunk","history"])
        if op=="tools" and not params.keys()-{"refresh"} and type(params.get("refresh",False)) is bool:
            return self.check_tools(params.get("refresh",False))
        if op=="schema" and set(params)=={"name"}:
            return self.router.schema(params["name"])
        if op=="chunk":
            return self.pages.read(params)
        if op=="media":
            return self.media.fetch(params)
        if op in LOCAL:
            fields = {"alerts":{"after"}, "recent":{"after"}, "memory":{"keyword","offset"}, "daily":{"date","offset"}}
            if params.keys() - fields[op] - {"limit"}:
                raise ValueError()
            if op in ("alerts","daily") and getattr(self.store,"verified_only",False) is True:
                return self.store.query(op,params,stop=self.stop)
            return self.store.query(op,params)
        if op=="history":
            if not self.history:
                raise AlphaError("SYNC_DISABLED")
            data=self.history.read(params)
        elif op=="mcp" and not params.keys()-{"name","arguments"}:
            args=params.get("arguments")
            if (params.get("name")=="wechat.chat.get_message_around" and type(args) is dict
                    and getattr(self.store,"verified_only",False)
                    and any(type(args.get(k)) is str and re.fullmatch(r"r[1-9][0-9]{0,7}",args[k])
                            for k in ("username","session_id","conversation_id"))
                    and type(args.get("anchor_id")) is str and re.fullmatch("[0-9a-f]{32}",args["anchor_id"])):
                account = self.client.account
                if self.verify() is False:
                    raise AlphaError("VERIFY_FAILED")
                data = self.store.query("context",args)
                if self.verify() is False or self.client.account!=account:
                    raise AlphaError("VERIFY_FAILED")
                return data
            data=self.router.call(params.get("name"),params.get("arguments",{}))
        elif op in HTTP_OPS and not params.keys() & {"account","accountId","account_id","url","path","token"}:
            self.verify()
            data=self.client.query(op,params)
        else:
            raise ValueError()
        data=self.media.replace(data)
        self.catalog.observe(data)
        return data

    def handle(self, marker):
        rid = marker.name[8:-6]
        if rid in self.completed or not ID.fullmatch(rid) or not plain(marker) or not marker.is_file():
            return False
        src = self.root / ("request-"+rid+".json")
        dest = self.root / ("result-"+rid+".json")
        if os.path.lexists(dest):
            self.completed.add(rid)
            return False
        if not src.exists():
            return False
        # Never run requests queued before the current local consent/session.
        if min(marker.lstat().st_mtime, src.lstat().st_mtime) < max(self.started-0.05, time.time()-300):
            self.completed.add(rid)
            return False
        result = dict(id=rid, mode="live", run=self.run_id, created=int(time.time()))
        op = None
        totals = {}
        if self.history:
            self.history.foreground.set()
        try:
            request=request_json(src)
            if isinstance(request,dict) and request.get("type") in ("alerts","daily","recent","memory"):
                op=request["type"]
            if (isinstance(request,dict) and request.get("type")=="mcp" and request.get("name")==EXPORT
                    and min(marker.stat().st_mtime,src.stat().st_mtime)<self.export_since):
                raise AlphaError("EXPORT_DISABLED")
            data = self.answer(rid,request)
            if op and isinstance(data,dict):
                totals={k:data[k] for k in ("count","total","important","pending","incomplete","hasMore")
                        if type(data.get(k)) in (int,bool)}
            data = self.pages.encode(data,request.get("chunked",request.get("type") in ("schema","mcp","history")))
            result.update(ok=True, data=data, check=secrets.token_hex(8))
        except Exception as exc:
            result.update(ok=False, error=safe_error(exc))
        finally:
            if self.history:
                self.history.foreground.clear()
        if not self.stop.is_set():
            publish(dest, result)
            self.written.add(rid)
            self.completed.add(rid)
            self.count += 1
            if op:
                # Only completed file replies. The tray's internal 21:00 summary
                # must never be mistaken for an external daily read or delivery.
                last=self.reads.get(op,{})
                now=int(time.time())
                # Preserve just the time and count across later successful polls.
                failures={k:last[k] for k in ("reviewFailures","lastReviewFailure") if k in last}
                if result.get("error")=="REVIEW_UNAVAILABLE":
                    failures.update(reviewFailures=last.get("reviewFailures",0)+1,lastReviewFailure=now)
                self.reads={**self.reads,op:dict(calls=last.get("calls",0)+1,at=now,**failures,
                              ok=result["ok"],success=last.get("success",0)+int(result["ok"]),
                              **(totals if result["ok"] else {}))}
        return True

    def scan(self):
        if not plain(self.root) or not self.root.is_dir():
            raise ValueError("Unsafe folder")
        for path in self.root.glob("request-*.ready"):
            try:
                if self.handle(path):
                    break
            except OSError:
                continue

    def monitor(self):
        # This thread never relies on Muse being awake or on an API query finishing.
        while not self.stop.is_set():
            try:
                now = dt.datetime.now()
                today = now.date().isoformat()
                if hasattr(self.store,"poll") and self.store.poll():
                    self.send("alert")
                if now.hour >= 21 and self.report != today and getattr(self.store,"ready",True):
                    summary = self.store.query("daily", {"date":today,"limit":10})
                    self.send("report",total=summary.get("total",0),important=summary.get("important",0))
                    self.report = today
                if not plain(self.root):
                    raise ValueError()
                tmp = self.root / (".state-" + secrets.token_hex(8))
                publish(tmp, self.status())
                tmp.replace(self.root / "status.json")
                self.send("status", **self.status())
                if time.time() - self.last_scan >= 60:
                    self.expire()
                    self.last_scan = time.time()
            except Exception:
                self.send("warning",code="LOCAL_ERROR")
            self.stop.wait(5)

    def expire(self):
        # Delete only this program's own ephemeral replies, never user request files.
        for path in self.root.glob("result-*.json"):
            try:
                if (ID.fullmatch(path.name[7:-5]) and plain(path) and path.is_file()
                        and time.time()-path.stat().st_mtime>900 and path.stat().st_size<800000):
                    with path.open("rb") as f:
                        obj = json.loads(f.read(800000))
                    if (isinstance(obj,dict) and obj.get("mode")=="live" and
                            obj.get("id")==path.name[7:-5] and path.name[7:-5] in self.written
                            and obj.get("run")==self.run_id):
                        path.unlink()
                        self.written.discard(path.name[7:-5])
            except (OSError,ValueError,RecursionError):
                pass

    def run(self):
        self.root.mkdir(parents=True, exist_ok=True)
        if not plain(self.root):
            raise ValueError()
        threading.Thread(target=self.stream,daemon=True).start()
        threading.Thread(target=self.monitor,daemon=True).start()
        if self.history:
            threading.Thread(target=self.sync,daemon=True).start()
        try:
            while not self.stop.is_set():
                if time.monotonic()>=self.next_check:
                    self.refresh()
                self.scan()
                self.pages.prune()
                self.stop.wait(0.4)
        finally:
            self.media.close()


def main():
    conf = json.loads(sys.stdin.readline(8192))
    client = Alpha(conf.pop("key"))
    check_owner()
    accounts = client.accounts()
    if conf["mode"] == "check":
        emit("accounts",accounts=accounts)
        return
    chosen = conf["account"]
    if chosen and accounts == []:
        raise AlphaError("ACCOUNT_PENDING")
    if not chosen or chosen not in {str(a["id"]) for a in accounts}:
        raise AlphaError("ACCOUNT_REQUIRED")
    client.account = chosen
    folder = PRIVATE / hashlib.sha256(chosen.encode()).hexdigest()[:24]
    folder.mkdir(exist_ok=True, parents=True)
    if not plain(PRIVATE) or not plain(folder):
        raise ValueError()
    echo=EchoFilter.load(folder,client,check_owner)
    from v13_scheduled import ScheduledDigest
    store = ScheduledDigest.open_live(folder/"digest.db",echo,client,check_owner)
    svc = Service(client,store,ROOT,single=len(accounts)==1)
    # A restart after 21:00 must not replay the tray's summary on the bound account.
    if echo is not None:
        try:
            previous = request_json(ROOT/"status.json")
            today = dt.date.today().isoformat()
            if (isinstance(previous,dict) and previous.get("mode")=="live"
                    and previous.get("report")==today and previous.get("echoFilter",True)):
                svc.report=today
        except (ValueError, OSError, AlphaError):
            pass
    if conf.get("history") is True:
        from history_sync import HistorySync
        svc.history=HistorySync(client,check_owner,folder,svc.stop)
    def watch():
        while line := sys.stdin.readline():
            op = line.strip()
            if op=="stop":
                break
            if op in ("exports-on","exports-off"):
                svc.set_export(op=="exports-on")
                emit("export",enabled=svc.catalog.export_enabled)
                continue
            if op=="daily":
                try:
                    emit("daily",data=svc.store.query("daily",{"limit":12}))
                except Exception:
                    emit("warning",code="LOCAL_ERROR")
        svc.stop.set()
        svc.media.close()
        os._exit(0)
    threading.Thread(target=watch,daemon=True).start()
    emit("connected")
    svc.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit("error",code=safe_error(exc))
        sys.exit(1)
