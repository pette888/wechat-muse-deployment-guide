"""Private review worker with optional owner-bound delivery and scheduled recovery."""
import asyncio
import logging
from pathlib import Path
import sys
import threading
import time
import uuid

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from alpha_client import AlphaError
from release_runtime import Sealed, clean_environment, device, exclusive, secure_folder
from v13_connector import Connector
from v13_local import ROOT, PRIVATE, load_source, check_account, check_owner, verify
from v13_review import TTL
from echo_filter import fingerprint
from release_policy import key
from v13_local import room_list, valid
from v14_scope import attach_boundaries, room_start
from v14_pipeline import Pipeline


def make(client, bot, config, record, db, check, clock=time.time):
    verify(config,record,client,bot)
    if config.get("room_since") and db.load() is None:
        raise ValueError("missing migrated journal")
    rooms = dict.fromkeys(config["rooms"],"normal")
    aliases = ["r"+str(i+1) for i in range(len(rooms))]
    # One designated analysis session. Never target main, tests or the WeChat channel.
    options = dict(analysis_only=True,since=config["since"],notify=True,target=record["session"],
                   auto_rooms=aliases,review_trust="muse",recover=config["recover"])
    options["grant"] = key(config)
    conn = Connector(client,check,db,account=client.account,rooms=rooms,bot="excluded:"+bot,
                     enabled=("status",),options=options,clock=clock)
    attach_boundaries(conn.desk,config)
    if config.get("future"):
        expand_scope(conn,bot,set(config["excluded"]))
    return conn


def expand_scope(conn,bot,excluded):
    # Only the bound Alpha stream and the account's own session inventory may
    # supply IDs. Never infer authorization from group names, text or SDK calls.
    d, feed = conn.desk,conn.feed
    def admit(room,restore=False):
        with d.lock:
            if (not valid(room) or room in d.rooms or room in (d.account,d.bot)
                    or fingerprint(room)==bot or fingerprint(room) in excluded):
                return False
            alias = "r"+str(len(d.rooms)+1)
            d.rooms[room] = "normal"
            d.aliases[key(room)] = alias
            d.scope_aliases = d.scope_aliases.union((alias,))
            # Journal.ingest checks auto_rooms before it queues the first event.
            # Share the live review scope without altering the saved grant.
            d.options["auto_rooms"] = d.scope_aliases
            d.by_alias[alias] = room
            conn.tools.reader.rooms[alias] = room
            if not restore:
                d.state.setdefault("new_rooms",[]).append(room)
                d.dirty = True
            return True

    initial = d.scope_aliases
    for room in d.state.get("new_rooms",[]):
        if not admit(room,True):
            raise ValueError("invalid restored room")
    # V18 indexed new rooms but left their changes in manual mode. Recover
    # only never-issued items under the same verified continuous grant.
    restored = d.scope_aliases - initial
    if restored:
        changed = False
        for row in d.state["rows"].values():
            if (row["room"] in restored and row["delivery"]=="manual"
                    and not row.get("attempts") and "attempted" not in row
                    and row["ts"]>=d.options["since"] and d.eligible(row)):
                row["delivery"] = "waiting"
                changed = True
        if changed:
            d.save()
    d.admit_future = admit
    def discover():
        feed.check()
        epoch,activity = feed.epoch,{}
        current = room_list(feed.client,bot,activity=activity)
        feed.check()
        with d.lock:
            if epoch!=feed.epoch or feed.changed or d.failed or feed.stop.is_set() or d.state.get("paused"):
                return
            for room in current:
                admit(room)
            feed.activity = {r:t for r,t in activity.items() if r in d.rooms}
            feed.inventory_at = int(d.clock())
            if d.dirty:
                d.save()
    feed.discover_future = discover


def stamp(path):
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or info.st_nlink!=1:
        raise ValueError("invalid grant")
    return info.st_ino, info.st_mtime_ns, info.st_size


class Scope:
    def __init__(self,root,config):
        self.root = root
        self.policy = Sealed(root/"policy.dpapi")
        self.expected = config
        self.files = (self.policy.path, PRIVATE/"settings.bin",
                      PRIVATE/config["account"][:24]/"liuli-filter.json")
        self.stamps = tuple(map(stamp,self.files))
        self.check()

    def check(self):
        if ((self.root/"disabled").exists() or self.stamps!=tuple(map(stamp,self.files))
                or self.policy.load()!=self.expected):
            raise ValueError("scope changed")
        return True

    def __call__(self):
        self.check()
        check_owner()
        return True


def snapshot(conn, now):
    with conn.desk.lock:
        s = conn.desk.state
        rows = list(s["rows"].values())
        model = getattr(conn.desk.pipeline,"model",None)
        guard_stats = getattr(type(model),"guard_stats",None)
        return dict(time=now,stage="online" if conn.tools.online.is_set() and conn.feed.live else "connecting",
                    muse=conn.tools.online.is_set(),alpha=bool(conn.feed.live),gaps=len(s["gaps"]),
                    incomplete=bool(s["trimmed"]),unknown=s["unknown"],total=s["seq"],
                    wake_pending=sum(not r.get("reviewed") and
                                     (r["delivery"]=="unknown" or bool(r.get("rechecking_wake"))) for r in rows),
                    review_handoffs=s.get("review_channel",{}).get("generation",0),
                    last_wake_http=getattr(conn.desk,"last_wake_http",0),
                    auto_added=len(s.get("new_rooms",())),
                    analyzed=sum(bool(r.get("reviewed")) for r in rows),
                    candidates=sum(bool(r.get("candidate")) for r in rows),
                    waiting=sum(not r.get("reviewed") for r in rows),
                    accepted=sum(bool(r.get("ack")) for r in s["receipts"]),
                    analysis_only=True, scheduled_ready=bool(getattr(conn.desk,"scheduled",False)),
                    codex_mail="alpha.codex" in conn.tools.names,
                    immediate=getattr(conn.tools,"personal",None) is not None,
                    route_unavailable=getattr(conn.tools,"route_unavailable",False),
                    **(conn.desk.pipeline.stats() if conn.desk.pipeline is not None else {}),
                    **(guard_stats(model) if guard_stats is not None else {}),
                    muse_submitted=sum(r.get("notice",{}).get("state")=="muse_ack" for r in rows),
                    send_unknown=sum(r.get("notice",{}).get("state")=="unknown" for r in rows),
                    grant=conn.desk.options["grant"], binding=conn.desk.binding)


def recover_review(d):
    # Only an acknowledged analysis without a completed decision can be reissued.
    # Not a WeChat retry. Ambiguous wakes require inspection.
    with d.lock:
        now = int(d.clock())
        if (d.failed or d.state.get("paused") or not d.options.get("analysis_only")
                or d.state.get("flight") or d.lease and now<d.lease["start"]+TTL):
            return
        changed = False
        for row in d.state["rows"].values():
            if (row["delivery"]=="ack" and d.unfinished(row) and row.get("attempts",0)<2
                    and now>=max(row.get("retry",0),row.get("attempted",now)+TTL)):
                row["delivery"] = "waiting"
                changed = True
        if changed:
            d.save()


async def supervise(conn, identity, owner, scope, status):
    # Poll from the main event loop. Missing heartbeat is never shown as live.
    job = asyncio.create_task(conn.serve(identity,owner=owner))
    last = 0
    try:
        while not job.done():
            scope.check()
            if conn.feed.changed or conn.desk.failed:
                raise ValueError("review required")
            if any(not w.is_alive() for w in getattr(conn,"workers",())):
                raise RuntimeError("worker ended")
            if hasattr(conn,"privacy_worker") and not conn.privacy_worker.is_alive():
                raise RuntimeError("privacy worker ended")
            now = int(time.time())
            if now-last>=8 or now<last:
                recover_review(conn.desk)
                status.save(snapshot(conn,now))
                last = now
            await asyncio.wait({job},timeout=2)
        await job
        raise RuntimeError("unexpected exit")
    finally:
        conn.feed.stop.set()
        conn.tools.online.clear()
        if not job.done():
            # Let a possible credential rotation finish; do not cancel its thread.
            await asyncio.wait({job},timeout=40)
        if not job.done():
            job.cancel()
        await asyncio.gather(job,return_exceptions=True)
        conn.close()


def configure_personal(tools,route,config):
    # A missing or stale optional route cannot disable the existing scheduled reader.
    try:
        if route.path.exists():
            tools.enable_personal(route,config)
    except (ValueError,KeyError,TypeError,OSError):
        tools.route_unavailable = True


def unread_batch(state,row):
    # Older V14 journals did not store a batch on each row. Never guess when
    # more than one receipt was recorded during the same second.
    batch = row.get("wake_batch")
    found = [r for r in state["receipts"]
             if (batch==r.get("batch") if batch else r.get("time")==row.get("attempted"))]
    if len(found)!=1 or found[0].get("ack") is not None or not found[0].get("batch"):
        return None
    return key(found[0])


def restore_review_channel(conn, approval=None):
    """Called under the exclusive worker lock, before any worker or SDK connection starts.

    An operator may approve one exact set of expired, never-read items after
    inspecting the failed channel. No caller, file or message chooses the new
    destination. The resident creates it locally and keeps the pairing intact.
    """
    d = conn.desk
    s = d.state
    current = s.get("review_channel")
    if not current and not approval:
        return False
    if (not d.options.get("analysis_only") or not getattr(d,"scheduled",False) or d.review_trust!="muse"
            or d.options.get("review_targets") or s.get("analysis_index") or d.lease
            or s.get("flight") or d.failed or s.get("paused") or conn.feed.live
            or conn.tools.online.is_set() or d.pipeline is not None):
        raise ValueError("review channel busy")
    original = d.options["target"]
    personal = conn.tools.personal
    def activate(record):
        sid = record["session"]
        if (record["binding"]!=d.binding or record["grant"]!=d.options["grant"]
                or type(record["generation"]) is not int
                or record["generation"]<1 or type(sid) is not str or str(uuid.UUID(sid))!=sid
                or uuid.UUID(sid).version!=4 or sid==original or record["recipient"]==key(sid)
                or personal and sid==personal.sid):
            raise ValueError("invalid review channel")
        # The original session remains the paired device identity used by
        # dispatch. Personal was already verified against that identity.
        d.targets = (sid,)
    if current:
        activate(current)
    if type(approval) is not dict or not approval or current and current["approval"]==key(approval):
        return False
    now = int(d.clock())
    if (set(approval)!={"binding","grant","channel","time","route","items"}
            or approval.get("binding")!=d.binding or approval.get("grant")!=d.options.get("grant")
            or approval.get("channel")!=key(d.destination()) or type(approval.get("time")) is not int
            or not approval["time"]<=now<approval["time"]+TTL or s["gaps"] or s["trimmed"]
            or not personal or personal.route.load()!=personal.saved or approval["route"]!=key(personal.saved)):
        return False
    wanted = approval.get("items")
    if type(wanted) is not dict or not 1<=len(wanted)<=48:
        return False
    pending = []
    for ref,item in wanted.items():
        row = s["rows"].get(ref)
        if (not row or set(row)-{"wake_batch"}!={"room","op","raw","seq","ts","delivery","attempted","attempts"}
                or type(item) is not dict or set(item)!={"row","source","batch"}
                or not item["batch"] or item["batch"]!=unread_batch(s,row)
                or row["op"]!="message.new" or row["delivery"]!="unknown" or row["attempts"]!=1
                or not d.eligible(row) or d.quiet(row) or key(row)!=item.get("row")
                or not 0<row["attempted"]<=now-TTL or not isinstance(item.get("source"),str)
                or len(item["source"])!=64 or any(c not in "0123456789abcdef" for c in item["source"])):
            return False
        room = d.by_alias[row["room"]]
        if (key(s["salt"],room,row["raw"])[:32]!=ref
                or not max(room_start(d.options,room),now-86400)<=row["ts"]<=now):
            return False
        pending.append((row,item["source"]))
    if conn.feed.check() is False:  # Normal return is None. A changed scope raises.
        return False
    # The sole writer publishes the new target and the exact row transitions
    # together. Never reset attempts, old receipts, counters or delivery state.
    sid = str(uuid.uuid4())
    if sid==d.destination():
        raise ValueError("unchanged target")
    record = dict(session=sid,binding=d.binding,grant=d.options["grant"],recipient=key(personal.sid),
                  approval=key(approval),
                  generation=(current or {}).get("generation",0)+1,time=now)
    activate(record)
    for row,proof in pending:
        row.update(delivery="waiting",rechecking_wake=proof)
    s["review_channel"] = record
    d.save()
    return True


async def worker(root,status):
    identity = Sealed(root/"device.dpapi")
    record = device(identity.load())
    config = Sealed(root/"policy.dpapi").load()
    scope = Scope(root,config)
    client,bot = load_source()
    verify(config,record,client,bot)
    delay = 2
    while scope.check():
        try:
            check_account(client)
            break
        except (AlphaError,OSError) as exc:
            if str(exc) in ("OWNER","HTTP_401","HTTP_403","ACCOUNT_MISMATCH"):
                raise ValueError("unavailable grant") from None
            status.save(dict(stage="waiting_alpha",time=int(time.time())))
            await asyncio.sleep(delay)
            delay = min(30,2*delay)
    def still_bound():
        scope.check()
        verify(config,device(identity.load()),client,bot)
        return True

    journal = root/("journal-"+key(config)[:24]+".dpapi")
    conn = make(client,bot,config,record,Sealed(journal,retry_guard=still_bound),scope)
    conn.desk.scheduled = True
    configure_personal(conn.tools,Sealed(root/"personal.dpapi"),config)
    try:
        consent = Sealed(root/"review-approval.dpapi").load()
    except (OSError,ValueError,KeyError,TypeError):
        # An absent or unreadable optional recovery record grants nothing.
        consent = None
    restore_review_channel(conn,consent)
    mail_file = root/"codex-mail.dpapi"
    if mail_file.exists() and conn.tools.personal:
        try:
            from v14_mailbox import Mailbox, attach, signature
            pin = signature(config,conn.desk.binding,conn.tools.personal.saved)
            def allow_mail():
                return not (root/"maintenance.off").exists() and still_bound()
            attach(conn.tools,Mailbox(Sealed(mail_file),pin,allow_mail))
        except (OSError,ValueError,KeyError,TypeError,ImportError):
            # A disabled or unusable mailbox may not suppress ordinary review.
            print("MAIL_DISABLED",flush=True)
    pipeline = Pipeline(conn.feed,config,PRIVATE/config["account"][:24]/"digest.db",still_bound)
    conn.desk.pipeline = pipeline
    conn.desk.guidance += (" 上下文 pending 表示部分资料正在本机处理，可以稍后用新票再核对同一 ref。"
                           "缺失或已遮盖的部分请勿推断。")
    conn.privacy_worker = threading.Thread(target=pipeline.run,name="review-privacy",daemon=True)
    status.retry_guard = still_bound
    try:
        conn.privacy_worker.start()
        await supervise(conn,identity,config["owner"],scope,status)
    finally:
        conn.feed.stop.set()
        if conn.privacy_worker.ident is not None:
            await asyncio.to_thread(conn.privacy_worker.join)
        status.retry_guard = None


def main(args):
    clean_environment()
    logging.disable(logging.CRITICAL)
    secure_folder(ROOT)
    status = Sealed(ROOT/"health.dpapi")
    if args==["--check"]:
        client, bot = load_source()
        record = device(Sealed(ROOT/"device.dpapi").load())
        config = Sealed(ROOT/"policy.dpapi").load()
        verify(config,record,client,bot)
        print("SCOPE_OK",len(config["rooms"]), "auto_join="+str(bool(config.get("future"))),
              "repair="+str(config["recover"]))
        return 0
    if args==["--status"]:
        pulse = status.load() or {}
        if not 0<=time.time()-pulse.get("time",0)<45:
            print("NO_FRESH_HEARTBEAT")
            return 1
        if pulse.get("stage") in ("online","connecting","waiting_alpha","review_required","interrupted","stopped"):
            print(pulse["stage"],*(k+"="+str(pulse[k]) for k in
                ("alpha","muse","auto_added","total","analyzed","candidates","waiting","accepted","gaps",
                 "incomplete","unknown","analysis_only","scheduled_ready","immediate","route_unavailable",
                 "muse_submitted","send_unknown","privacy_ready","privacy_retry","privacy_busy",
                 "privacy_processed","privacy_errors","npu_online","wake_pending","review_handoffs",
                 "guard_online","guard_npu_ready","guard_cpu","guard_npu","guard_errors","guard_hits",
                 "last_wake_http","codex_mail") if type(pulse.get(k)) in (int,bool)))
            return 0
        return 1
    if args!=["--run"]:
        return 2
    with exclusive(ROOT):
        if (ROOT/"disabled").exists():
            return 0
        try:
            asyncio.run(worker(ROOT,status))
        except Exception as exc:
            disabled = (ROOT/"disabled").exists()
            stage = "stopped" if disabled else ("review_required" if isinstance(exc,ValueError) else "interrupted")
            status.save(dict(stage=stage,time=int(time.time())))
            return 0 if disabled else 3
    return 0


if __name__=="__main__":
    try:
        result = main(sys.argv[1:])
    except Exception:
        result = 2
    sys.exit(result)
