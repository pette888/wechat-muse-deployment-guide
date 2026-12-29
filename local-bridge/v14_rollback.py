"""Prepare a V20/V21 rollback from stopped, authenticated V14 snapshots.

No file access, credentials storage, database writes, task control or network.
Inputs and outputs are private. See ROLLBACK.md for the caller's obligations.
"""
from copy import deepcopy
from dataclasses import dataclass
import re

from digest import Digest
from echo_filter import fingerprint
from release_policy import DAY, key
from v14_scope import _validate, migrate_all


# Query a consistent, account-bound copy. Do not log the returned rows.
READ_NOTES = ("SELECT id,talker,rawid,timestamp,category, "
              "CASE WHEN rawid LIKE '~%' THEN name END, "
              "CASE WHEN rawid LIKE '~%' THEN sender END, "
              "CASE WHEN rawid LIKE '~%' THEN text END FROM main.notes")
RESTORE_ANCHOR = ("UPDATE main.notes SET talker=?,rawid=?,name=? "
                  "WHERE id=? AND talker=? AND rawid=? AND timestamp=? AND name=? "
                  "AND NOT EXISTS(SELECT 1 FROM withdrawn WHERE rawid=?)")


@dataclass(repr=False, frozen=True)
class Rollback:
    policy: dict
    journal: dict
    ledger: dict
    anchors: tuple
    held_rooms: int
    held_rows: int
    suppressed: int


def _ledger(snapshot, account, now):
    if (type(snapshot) is not dict or snapshot.get("account")!=account
            or any(type(snapshot.get(k)) is not int for k in ("base","start","high"))
            or not 0<=snapshot["base"]<=snapshot["high"]<2**53
            or not 0<snapshot["start"]<=now or type(snapshot.get("issued")) is not dict):
        raise ValueError("invalid scheduled ledger")
    used = set()
    for token,pair in snapshot["issued"].items():
        if (type(token) is not str or not re.fullmatch("[0-9a-f]{64}",token)
                or type(pair) is not list or len(pair)!=2 or any(type(x) is not int for x in pair)
                or not 0<pair[1]<=now+60):
            raise ValueError("invalid scheduled entry")
        if pair[0]==0:
            continue  # A previous rollback can leave a zero tombstone for seven days.
        if not snapshot["base"]<pair[0]<=snapshot["high"] or pair[0] in used:
            raise ValueError("invalid scheduled cursor")
        used.add(pair[0])


def _checkpoint(state, now):
    if (type(state.get("floor")) is not int or not 0<=state["floor"]<=state["seq"]
            or len(state["gaps"])!=len(state["water"])
            or state.get("analysis_index",0)!=0 or state.get("flight") is not None
            or state.get("pending") is not None):
        raise ValueError("invalid checkpoint")
    for token,start in state["water"].items():
        end,offset = state["pages"].get(token,(now,0))
        if (any(type(x) is not int for x in (start,end,offset))
                or not 0<=start<=end<=now or not 0<=offset<=10_000_000):
            raise ValueError("invalid repair page")


def _suppress(row, now):
    if "notice" not in row:
        return False
    notice = row["notice"]
    if type(notice) is not dict or row["op"]!="message.new":
        raise ValueError("invalid handoff")
    state = notice.get("state")
    if state in ("accepted","muse_ack","unknown"):
        return True
    if state=="claimed":
        if type(notice.get("time")) is not int or not 0<notice["time"]<=now-60:
            raise ValueError("active handoff")
        # A claim precedes the durable 'unknown' barrier and cannot be sent
        # by a stopped worker. Transfer only this timed-out claim to fallback.
        notice["state"] = "fallback"
    elif state!="fallback":
        raise ValueError("unrecognized handoff")
    return False


def _check_notes(notes, journal, ledger, aliases, by_alias, now):
    """Verify sealed excerpts before downgrading to a reader without this check."""
    tokens = {}
    pending = set()
    for ref,row in journal["rows"].items():
        if (type(row.get("raw")) is not str or not re.fullmatch("[a-zA-Z0-9_-]{1,128}",row["raw"])
                or row["ts"]>now+60):
            raise ValueError("invalid source identifier")
        if row["op"]!="message.new" or row["room"] not in aliases:
            continue
        if ("excerpt" in row and row.get("reviewed") and not row.get("redacted")
                and row["ts"]>now-7*DAY):
            pending.add(ref)
        room = by_alias[row["room"]]
        tokens[Digest._review_id(room,row["raw"])] = ref
    anchors = []
    raw_ids = set()
    for idx,talker,raw,ts,category,name,sender,text in notes:
        if not raw.startswith("~"):
            raw_ids.add(raw)
            ref = key(journal["salt"],talker,raw)[:32]
            row = journal["rows"].get(ref)
            if not row or row["room"] not in aliases or row["op"]!="message.new":
                continue
            if "excerpt" in row:
                raise ValueError("unexpected plain anchor")
            if idx<=ledger["base"] and "notice" in row:
                # V20 uses the pre-upgrade category and bypasses issued[].
                raise ValueError("legacy history overlaps a new decision")
            continue
        if idx<=ledger["base"]:
            raise ValueError("legacy history overlaps a new decision")
        if raw not in tokens:
            continue  # Never unmask excluded rooms, evicted rows or revokes.
        ref = tokens[raw]
        row = journal["rows"][ref]
        old = row["room"]
        if not row.get("reviewed"):
            # A pending replacement may already have changed the stored excerpt.
            # Wait until review finalizes rather than restoring an unsealed note.
            raise ValueError("pending excerpt")
        if (ts!=row["ts"] or category or name!=old or talker!=old or row.get("redacted")
                or ref not in pending or type(text) is not str or row.get("excerpt_id",idx)!=idx
                or row.get("excerpt")!=key(journal["salt"],ref,ts,name,sender,text)):
            raise ValueError("changed excerpt")
        pending.discard(ref)
        # V20/V21 only match an actual (talker, rawid, timestamp) tuple.
        # These are private parameters, never to be written to an audit log.
        anchors.append((by_alias[old],row["raw"],aliases[old],idx,talker,raw,ts,old,row["raw"]))
        # The old reader has no excerpt seal. Re-upgrade by a fresh migration.
        del row["excerpt"]
        row.pop("excerpt_id",None)
        row.pop("excerpt_source",None)
        row.pop("excerpt_via",None)
    if pending:
        raise ValueError("missing excerpt")
    for anchor in anchors:
        if anchor[1] in raw_ids:
            raise ValueError("legacy rawid collision")
        raw_ids.add(anchor[1])
    return tuple(anchors)


def prepare_rollback(before, current, cutover, now, *, client, bot, record, notes):
    """Return a private plan. Each snapshot is a (policy, journal, ledger) tuple.

    Use the original, unmodified V20 snapshot and the latest V14 snapshot.
    cutover is the same integer passed to migrate_all. Supply the current
    verified device record, not a backed-up refresh token.
    """
    prior,base,start = before
    config,state,schedule = current
    if (type(now) is not int or type(cutover) is not int or now<cutover
            or "room_since" in prior or "excluded:"+bot in prior["rooms"]):
        raise ValueError("invalid rollback baseline")
    expected,_ = migrate_all(prior,base,[],cutover,client=client,bot=bot,record=record)
    if key(expected)!=key(config):
        raise ValueError("changed grant")
    rooms = _validate(config,state,client,bot,record,now)
    original = prior["rooms"]+base.get("new_rooms",[])
    if (rooms[:len(original)]!=original or "excluded:"+bot in rooms
            or base["salt"]!=state["salt"] or base["scope"]!=state["scope"]
            or any(state[k]<base[k] for k in ("seq","floor","cursor"))):
        raise ValueError("unrelated journal")
    _checkpoint(base,cutover)
    _checkpoint(state,now)
    _ledger(start,prior["account"],cutover)
    _ledger(schedule,prior["account"],now)
    if (start["base"]!=schedule["base"] or start["start"]!=schedule["start"]
            or start["high"]>schedule["high"]
            or any(pair[1]>=now-7*DAY and schedule["issued"].get(token)!=pair
                   for token,pair in start["issued"].items())):
        raise ValueError("stale ledger")

    journal,ledger = deepcopy(state),deepcopy(schedule)
    excluded = set(prior["excluded"])
    live = [room for room in rooms if fingerprint(room) not in excluded]
    retained = set(live)
    names = {room:"r"+str(i) for i,room in enumerate(live,1)}
    by_alias = {"r"+str(i):room for i,room in enumerate(rooms,1)}
    aliases = {old:names[room] for old,room in by_alias.items() if room in retained}
    anchors = _check_notes(notes,journal,ledger,aliases,by_alias,now)

    floors = journal.get("review_floors",{})
    if any((alias!="legacy" and alias not in by_alias) or
           type(seq) is not int or not 0<=seq<=state["seq"] for alias,seq in floors.items()):
        raise ValueError("invalid per-room watermark")
    if "review_floors" in journal:
        journal["review_floors"] = {aliases.get(k,k):v for k,v in floors.items()
                                    if k=="legacy" or k in aliases}
    suppressed = 0
    for ref,row in list(journal["rows"].items()):
        room = by_alias[row["room"]]
        if _suppress(row,now):
            token = key(room,row["raw"],row["ts"])
            # V20/V21 issue a new positive ID only for *absent* keys and
            # alerts requires id > after >= 0. Zero cannot reach the wire.
            # Daily/recent use the SQLite id and retain the original decision.
            pair = [0,row["ts"]]
            if ledger["issued"].setdefault(token,pair)!=pair:
                raise ValueError("conflicting handoff and scheduled ID")
            suppressed += 1
        if room in retained:
            row["room"] = aliases[row["room"]]
        else:
            # A discontinuity in changes() must not block unrelated rechecks.
            journal.setdefault("review_floors",{}).setdefault("legacy",state["floor"])
            journal["floor"] = max(journal["floor"],row["seq"])
            del journal["rows"][ref]

    if "new_rooms" in journal:
        journal["new_rooms"] = live[len(prior["rooms"]):]
    allowed = set(map(key,live))
    for k in ("water","pages"):
        journal[k] = {t:v for t,v in journal[k].items() if t in allowed}
    journal["gaps"] = [t for t in journal["gaps"] if t in allowed]
    journal["binding"] = base["binding"]
    _validate(prior,journal,client,bot,record,now)
    _ledger(ledger,prior["account"],now)
    return Rollback(deepcopy(prior),journal,ledger,anchors,len(rooms)-len(live),
                    len(state["rows"])-len(journal["rows"]),suppressed)
