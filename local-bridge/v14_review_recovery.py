"""One-shot local review recovery. No message sending, new pairing or credential rotation.

Run --inspect first. After checking that the analysis side chat is unavailable, run
--approve CHECK using the short inspection code and promptly restart only
the resident. This command confirms a single handoff, never a WeChat delivery.
"""
import asyncio
from copy import deepcopy
import json
import logging
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import urlencode

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from digest import Digest
from release_policy import key
from release_runtime import API, HOST, Sealed, clean_environment, device, sdk, secure_folder, select
from v13_local import ROOT, PRIVATE, load_source, check_account, verify
from v13_resident import Scope, make, restore_review_channel, unread_batch
from v13_review import TTL
from v14_pipeline import Pipeline


def require(ok):
    if not ok:
        raise ValueError("recovery conditions not met")


class Snapshot:
    def __init__(self,value):
        self.save(value)

    def load(self):
        return deepcopy(self.value)

    def save(self,value):
        self.value = deepcopy(value)


def history_clear(result,session,receipts,batches):
    # Require a known accepted predecessor in the same contiguous page.
    # An empty, truncated, mixed or unrelated result cannot establish absence.
    require(type(result) is dict and result.get("ok") is True and result.get("status")==200)
    info = result["response"]
    root = info.get("result",info)
    for part in (info,root):
        require(not part.get("error") and part.get("ok",True) is True)
        require(all(part.get(k,session)==session for k in ("session_id","sessionId")))
    events = root["chat_events"]
    require(type(events) is list and 0<len(events)<=24)
    for event in events:
        require(type(event) is dict)
        ids = [obj[k] for obj in (event,event.get("payload")) if type(obj) is dict
               for k in ("session_id","sessionId") if k in obj]
        require(ids and all(s==session for s in ids))
    indices = [i for i,r in enumerate(receipts) if key(r) in batches]
    require(batches and len(indices)==len(batches) and all(receipts[i]["ack"] is None for i in indices))
    previous = next((r for r in reversed(receipts[:indices[0]]) if r["ack"]),None)
    require(previous)
    matched = 0
    for event in events:
        payload = event.get("payload")
        if type(payload) is not dict or event.get("role")!="user" or payload.get("role")!="user":
            continue
        mid = event.get("message_id")
        if not mid or mid!=payload.get("message_id") or key(mid)[:24]!=previous["ack"]:
            continue
        content = payload.get("content")
        require(type(content) is str and "alpha.review" in content)
        pos = content.rfind('{"ticket":')
        require(pos>=0)
        wake = json.loads(content[pos:])
        require(wake.get("batch")==previous["batch"] and wake.get("ticket"))
        matched += 1
    page = json.dumps(events,ensure_ascii=True)
    require(matched==1 and all(receipts[i]["batch"] not in page for i in indices))


async def inspect_history(record,sid,valid,receipts,batches):
    link,api = sdk()
    vms,status = await asyncio.to_thread(api.fetch_vms_with_status,record["access"],API)
    require(status==200 and valid())
    vm = select(vms,record["vm"],api.vm_session_id)

    class Reader(link.LinkSession):
        async def _read_muse_name(self):
            pass

        async def _invoke(self,*args):
            pass

    conn = Reader(noise_host=HOST,vm_id=record["vm"],vm_auth_token=vm["vm_auth_token"],
                  device=link.DeviceDescription(record["node"],"Review status","1",{}),
                  register_device=False,owner_guard=valid,
                  run_command=lambda *_:{"ok":False,"error":"disabled"})
    stop = asyncio.Event()
    task = asyncio.create_task(conn.run(stop))
    try:
        await conn.wait_transport_ready(timeout=25)
        require(not task.done() and not conn.registered.is_set() and valid())
        side = await asyncio.wait_for(conn.open_side_chat(sid),14)
        require(side.exists and side.session_id==sid and not conn.registered.is_set() and valid())
        query = urlencode(dict(session_id=sid,limit=24))
        result = await conn.request("GET","/chat/history?"+query,timeout=16)
        require(valid() and not conn.registered.is_set())
        history_clear(result,sid,receipts,batches)
    finally:
        stop.set()
        await asyncio.wait_for(task,10)


def prepare(conn,path,ledger):
    d = conn.desk
    state = d.state
    require(not state.get("flight") and not state.get("paused") and not state["gaps"]
            and not state["trimmed"] and not state.get("analysis_index"))
    require(not any(r.get("notice",{}).get("state") in ("claimed","submitting","unknown")
                    for r in state["rows"].values()))
    unread = {k:r for k,r in state["rows"].items()
              if not r.get("reviewed") and r["delivery"]=="unknown" and r.get("attempts")==1
              and r.get("attempted",d.clock())+TTL<=d.clock() and r["op"]=="message.new"
              and not (set(r)-{"room","op","raw","seq","ts","delivery","attempted","attempts","wake_batch"})}
    require(unread)
    unread = dict(sorted(unread.items(),key=lambda kv:kv[1]["seq"])[:48])
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink==1)
    require(ledger["account"]==conn.tools.personal.saved["account"])
    items = {}
    db = sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=4)
    reader = conn.tools.reader
    try:
        db.execute("PRAGMA query_only=ON")
        for ref,r in unread.items():
            room = d.by_alias[r["room"]]
            ts,raw = r["ts"],r["raw"]
            require(r["op"]=="message.new" and d.eligible(r) and not d.quiet(r)
                    and ref==key(state["salt"],room,raw)[:32] and r.get("attempts")==1
                    and r["attempted"]+TTL<=d.clock() and key(room,raw,ts) not in ledger["issued"])
            token = Digest._review_id(room,raw)
            require(not db.execute("SELECT 1 FROM withdrawn WHERE rawid IN (?,?)",(raw,token)).fetchone())
            require(db.execute("SELECT 1 FROM notes WHERE rawid=? AND talker=? AND timestamp=? AND id>? "
                               "AND length(trim(text))>0",(token,r["room"],ts,ledger["base"])).fetchone())
            target = reader.locate(room,r)
            view = reader.project(room,target,metadata_only=True)
            require(view and view["ref"]==ref and view["time"]==ts)
            text,signature = Pipeline._content(room,target,view)
            require(not Pipeline.recall_message(target,text))
            items[ref] = dict(row=key(r),source=key(state["salt"],signature),batch=unread_batch(state,r))
            require(items[ref]["batch"])
    finally:
        db.close()
        reader.lookup.clear()
    return dict(channel=key(d.destination()),grant=d.options["grant"],time=int(d.clock()),
                binding=d.binding,route=key(conn.tools.personal.saved),items=items)


def inspection_code(proposal):
    return key("unread-review",[(k,proposal[k]) for k in sorted(proposal) if k!="time"])[:20]


def main(args):
    approve = len(args)==2 and args[0]=="--approve"
    if not approve and args!=["--inspect"]:
        print("Use --inspect or --approve CHECK")
        return 2
    clean_environment()
    logging.disable(logging.CRITICAL)
    secure_folder(ROOT)
    client,bot = load_source()
    check_account(client)
    policy = Sealed(ROOT/"policy.dpapi").load()
    scope = Scope(ROOT,policy)
    identity = Sealed(ROOT/"device.dpapi")
    record = device(identity.load())
    verify(policy,record,client,bot)
    journal = Sealed(ROOT/("journal-"+key(policy)[:24]+".dpapi"))
    state = journal.load()
    ledger = Sealed(ROOT/("scheduled-"+policy["account"][:24]+".dpapi"))
    cursor = ledger.load()
    path = PRIVATE/policy["account"][:24]/"digest.db"
    route = Sealed(ROOT/"personal.dpapi")
    consent = Sealed(ROOT/"review-approval.dpapi")
    previous = consent.load()
    if previous:
        require(state.get("review_channel",{}).get("approval")==key(previous)
                or previous["time"]+TTL<=time.time())
    status = Sealed(ROOT/"health.dpapi")

    def valid():
        try:
            scope()
            h = status.load()
            return (device(identity.load())==record and h["grant"]==key(policy)
                    and h["binding"]==state["binding"] and 0<=time.time()-h["time"]<40
                    and h["stage"]=="online" and h["alpha"] and h["muse"] and h["immediate"]
                    and h["scheduled_ready"] and not h["send_unknown"])
        except Exception:
            return False

    require(valid() and not state.get("flight"))
    conn = make(client,bot,policy,record,Snapshot(state),scope)
    try:
        conn.desk.scheduled = True
        conn.tools.enable_personal(route,policy)
        restore_review_channel(conn)
        sid = conn.desk.destination()
        proposal = prepare(conn,path,cursor)
        batches = {item["batch"] for item in proposal["items"].values()}
        count = len(proposal["items"])
        require(restore_review_channel(conn,proposal))  # isolated journal, never registered
        if approve:
            require(args[1]==inspection_code(proposal))
        asyncio.run(inspect_history(record,sid,valid,state["receipts"],batches))
        final = journal.load()
        require(valid() and not final.get("flight") and not final.get("paused") and not final["gaps"]
                and not final["trimmed"] and final["rows"]==state["rows"] and final["binding"]==state["binding"]
                and final["receipts"]==state["receipts"] and final.get("review_channel")==state.get("review_channel")
                and route.load()==conn.tools.personal.saved and ledger.load()==cursor
                and consent.load()==previous and 0<=time.time()-proposal["time"]<TTL-90)
        if approve:
            consent.save(proposal)
            require(consent.load()==proposal)
        else:
            print("CHECK",inspection_code(proposal))
        print("SOURCES_VERIFIED",count,"BATCHES",len(batches),"APPROVAL_SAVED",approve)
        return 0
    finally:
        conn.close()


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:
        print("REVIEW_REQUIRED",type(exc).__name__)
        sys.exit(1)
