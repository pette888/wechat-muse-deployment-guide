"""Check the active V14 identity and route. No posting, enrollment or history."""
import time
import uuid

from release_policy import key
from release_runtime import Sealed,device
from v13_local import ROOT,check_account,load_source,verify
from v13_resident import Scope


def binding(allowed=lambda:True):
    p=Sealed(ROOT/"policy.dpapi").load()
    sc=Scope(ROOT,p)
    sc()
    c,bot=load_source()
    check_account(c)
    record=device(Sealed(ROOT/"device.dpapi").load())
    verify(p,record,c,bot)
    journal_store=Sealed(ROOT/("journal-"+key(p)[:24]+".dpapi"))
    journal=journal_store.load()
    route=Sealed(ROOT/"personal.dpapi")
    saved=route.load()
    sid=saved["session"]
    if (type(sid) is not str or str(uuid.UUID(sid))!=sid or uuid.UUID(sid).version!=4
            or sid in (record["session"],journal.get("review_channel",{}).get("session"))
            or saved!=dict(owner=p["owner"],account=p["account"],bot=bot,session=sid) or journal.get("paused")):
        raise ValueError("wrong route")
    def valid_now():
        try:
            sc()
            if not allowed():
                return False
            h=Sealed(ROOT/"health.dpapi").load()
            latest=journal_store.load()
            return (h["grant"]==key(p) and h["binding"]==journal["binding"] and 0<=time.time()-h["time"]<40
                    and h["stage"]=="online" and all(h[k] is True for k in ("alpha","muse","scheduled_ready","immediate"))
                    and latest["binding"]==journal["binding"] and not latest.get("paused")
                    and sid!=latest.get("review_channel",{}).get("session")
                    and not h.get("route_unavailable") and not latest.get("flight")
                    and route.load()==saved and device(Sealed(ROOT/"device.dpapi").load())==record)
        except Exception:
            return False
    def guard():
        if not valid_now():
            raise ValueError("route changed")
    return c,bot,guard,record,sid,valid_now
