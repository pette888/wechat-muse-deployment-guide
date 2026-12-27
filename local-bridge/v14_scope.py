"""Offline expansion of a verified V13 resident grant. No storage or transport."""
from copy import deepcopy
import re

from echo_filter import fingerprint
from release_policy import key


def base_policy(config):
    """Validate the V14 extension before passing the base to v13_local.verify."""
    if type(config) is not dict or "room_since" not in config:
        return config
    base = config.copy()
    starts = base.pop("room_since")
    # Only a former exclusion can acquire a later boundary. Never change the
    # meaning of an original room, an active exclusion or a reserved identity.
    if (base.get("future") is not True or type(starts) is not dict or not starts
            or type(base.get("since")) is not int or type(base.get("rooms")) is not list):
        raise ValueError("invalid room boundaries")
    reserved = {base["account"],base["bot"],*base["excluded"],*map(fingerprint,base["rooms"])}
    if any(type(tag) is not str or not re.fullmatch("[0-9a-f]{64}",tag) or tag in reserved
           or type(start) is not int or start<base["since"] for tag,start in starts.items()):
        raise ValueError("invalid room boundary")
    return base


def room_start(policy, room, *, context=False):
    """For nearby context and legacy excerpts, only impose the newly added limits."""
    starts = policy.get("room_since")
    minimum = 0 if context else policy.get("since",0)
    return max(minimum,starts.get(fingerprint(room),0)) if starts else minimum


def attach_boundaries(desk, config):
    """Call in resident.make after constructing the connector, before expand_scope."""
    if "room_since" in config:
        base_policy(config)
        if desk.options.get("grant")!=key(config):
            raise ValueError("unbound room boundaries")
        # The grant fingerprint in the existing journal binding already covers
        # every boundary. Do not change the original ordered constructor options.
        desk.options["room_since"] = config["room_since"].copy()


def _binding(config, account, session):
    # v13_resident.make -> ReviewJournal -> Journal. The ordered options are
    # part of the existing identity. Automatic additions never renumber them.
    rooms = [(room,"normal") for room in config["rooms"]]
    options = dict(analysis_only=True,since=config["since"],notify=True,target=session,
                   auto_rooms=["r"+str(i+1) for i in range(len(rooms))],
                   review_trust="muse",recover=config["recover"],grant=key(config),review_targets=[])
    bot = "excluded:"+config["bot"]
    return key(account,sorted(rooms),bot),key("v13",account,rooms,bot,options)


def _validate(config, state, client, bot, record, cutover):
    from v13_local import valid, verify
    verify(base_policy(config),record,client,bot)
    if (config.get("future") is not True or type(cutover) is not int
            or cutover<config["since"] or any(t>cutover for t in config.get("room_since",{}).values())):
        raise ValueError("invalid expansion")
    scope,binding = _binding(config,client.account,record["session"])
    if (type(state) is not dict or state.get("scope")!=scope or state.get("binding")!=binding
            or state.get("paused") or state.get("pending") or state.get("flight")):
        raise ValueError("unbound or busy journal")
    if (type(state.get("rows")) is not dict or type(state.get("new_rooms",[])) is not list
            or type(state.get("cursor")) is not int or not 0<=state["cursor"]<=cutover
            or type(state.get("seq")) is not int or state["seq"]<0
            or not re.fullmatch("[0-9a-f]{64}",state.get("salt",""))):
        raise ValueError("invalid journal")
    rooms = config["rooms"] + state.get("new_rooms",[])
    reserved = {config["account"],bot,*config["excluded"]}
    if (any(not valid(r) or fingerprint(r) in reserved for r in rooms)
            or len(set(rooms))!=len(rooms)):
        raise ValueError("invalid room order")
    aliases = {"r"+str(i+1):room for i,room in enumerate(rooms)}
    seen = set()
    for ref,row in state["rows"].items():
        room = aliases.get(row["room"])
        if (not room or key(state["salt"],room,row["raw"])[:32]!=ref
                or type(row["seq"]) is not int or not 0<row["seq"]<=state["seq"]
                or row["seq"] in seen or row["op"] not in ("message.new","message.revoke")
                or type(row["ts"]) is not int or row["ts"]<room_start(config,room)):
            raise ValueError("invalid indexed entry")
        seen.add(row["seq"])
    if (set(state["water"])!=set(state["gaps"]) or not set(state["pages"])<=set(state["water"])
            or not set(state["water"])<=set(map(key,rooms))):
        raise ValueError("invalid recovery scope")
    return rooms


def migrate_all(config, state, inventory, cutover, *, client, bot, record):
    """Return (new policy, new journal) without mutating the supplied snapshots.

    inventory is the bound account's verified Alpha room_list output or its IDs.
    cutover is the first eligible whole Unix second for former exclusions.
    Use only while paused under the exclusive worker lock. The caller must
    validate the new application, seal and reread the new journal BEFORE the
    policy, and leave the old journal, personal route and scheduled ledger alone.
    """
    from v13_local import valid
    rooms = _validate(config,state,client,bot,record,cutover)
    if not isinstance(inventory,(dict,list,tuple)) or any(not valid(r) for r in inventory):
        raise ValueError("invalid inventory")
    new, journal = deepcopy(config),deepcopy(state)
    protected = {config["account"],bot}
    released = set(config["excluded"])-protected
    if released:
        new["excluded"] = sorted(set(config["excluded"]) & protected)
        # Keep limits even for hidden rooms. A later session discovery or delayed
        # SSE event must never grant access to pre-expansion content.
        starts = new.setdefault("room_since",{})
        for tag in sorted(released):
            starts[tag] = cutover
    existing = set(rooms)
    for room in inventory:
        if room in existing or fingerprint(room) in protected:
            continue
        if room=="excluded:"+bot:
            raise ValueError("reserved alias")
        journal.setdefault("new_rooms",[]).append(room)
        existing.add(room)
        if new["recover"] and fingerprint(room) in released:
            token = key(room)
            journal["water"][token] = cutover
            journal["gaps"].append(token)
    _,journal["binding"] = _binding(new,client.account,record["session"])
    _validate(new,journal,client,bot,record,cutover)
    return new,journal
