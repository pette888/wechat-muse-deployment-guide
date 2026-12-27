"""One user-approved run. No automatic start, MCP registration, or outside listener."""
import asyncio
from contextlib import contextmanager
import ctypes
import json
import logging
import os
from pathlib import Path
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path[:0] = [str(HERE), str(HERE.parent)]
from channel import ASK, READ, STATUS, Blocked, Channel, check, initial, parse, require
import v6_vault as vault
from v6_link import sdk

HOME = vault.PRIVATE / "ruri-tech"
STATE = HOME / "room.dpapi"
LOCK = HOME / "session.lock"


def print_json(obj):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), flush=True)


def safe_acl():
    # Only the V6 simulation record, its private directory and this experiment's files.
    vault.private_dir()
    buf = ctypes.create_unicode_buffer(32768)
    require(0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf))
    shell = Path(buf.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    code = r"""
$ErrorActionPreference='Stop'
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach($path in (ConvertFrom-Json $env:CHECK_PATHS)){
    if(!(Test-Path -LiteralPath $path)){continue}
    $obj=Get-Item -LiteralPath $path -Force
    if($obj.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'link'}
    $acl=$obj.GetAccessControl()
    if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me){throw 'owner'}
    $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
    if(!$rules.Count){throw 'acl'}
    foreach($ace in $rules){
        if($ace.IdentityReference.Value -notin @($me,'S-1-5-18')){throw 'acl'}
    }
}
"""
    paths = json.dumps(list(map(str, [vault.PRIVATE, vault.VAULT, HOME, LOCK, STATE])))
    env = dict(os.environ, PSModulePath=str(shell.parent/"Modules"), CHECK_PATHS=paths)
    subprocess.run([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", code],
                   env=env, cwd=buf.value, timeout=12, capture_output=True, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def pairing_ok():
    return ((vault.PRIVATE / "notice.once").is_file() and not (vault.PRIVATE / "revoked.flag").exists()
            and vault.VAULT.is_file() and not vault.VAULT.is_symlink() and vault.VAULT.stat().st_nlink == 1)


@contextmanager
def exclusive(create):
    import msvcrt
    safe_acl()
    require(pairing_ok(), "simulation_not_available")
    if create:
        HOME.mkdir(exist_ok=True)
    require(HOME.exists(), "not_initialized")
    vault.private_dir(HOME)
    for f in (STATE, LOCK):
        require(not f.is_symlink() and (not f.exists() or (f.is_file() and f.stat().st_nlink == 1)), "bad_path")
    with LOCK.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Blocked("busy") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def save(state):
    # Bound metadata only, no chat text, remote credentials, or raw event IDs.
    vault.private_dir(HOME)
    blob = vault.protect(json.dumps(state, separators=(",", ":")).encode())
    require(json.loads(vault.protect(blob, True)) == state, "store_failure")
    tmp = HOME / (secrets.token_hex(12) + ".write")
    with tmp.open("xb") as dest:
        dest.write(blob)
        dest.flush()
        os.fsync(dest.fileno())
    os.replace(tmp, STATE)


def load_state(record, create):
    if not STATE.exists():
        require(create, "not_initialized")
        state = initial(record)
        check(state, record)
        save(state)
    else:
        with STATE.open("rb") as f:
            state = json.loads(vault.protect(f.read(65537), True))
        check(state, record)
    if create:
        require(state["phase"] == "new", "already_reserved")
    else:
        require(state["phase"] in ("ready", "creating"), "check_binding")
    return state


def connect(link, record, token, owned):
    # Never send link.register or expose any command, guide, file tool or executor.
    return link.LinkSession(
        noise_host=vault.HOST, vm_id=record["vm"], vm_auth_token=token, register_device=False,
        owner_guard=owned, device=link.DeviceDescription(record["node"], "Technical Lab", "1", {}),
        run_command=lambda *_: {"ok": False, "error": "disabled"})


async def exchange(link, conn, state, store, turn_type, ops, create, emit=print_json, timeout=90,
                   owned=lambda: True):
    stop = asyncio.Event()
    task = asyncio.create_task(conn.run(stop))
    chan = Channel(link, conn, state, store, turn_type, timeout=timeout)
    label = "transport"
    ok = False
    try:
        await conn.wait_transport_ready(timeout=25)
        require(not conn.registered.is_set() and not task.done(), "unexpected_transport")
        label = "target"
        side = await asyncio.wait_for(conn.open_side_chat(state["sid"]), 18)
        require(side.session_id == state["sid"], "wrong_route")
        if create:
            require(not side.exists and state["phase"] == "new", "room_collision")
            ops = [{"op": ASK, "test": "welcome"}]
        else:
            require(side.exists, "missing_room")
            if state["phase"] == "creating":
                # A previous acknowledgement may have been lost. Never send the creation again.
                require(ops == [{"op": STATUS}], "need_readonly_status")
                state["phase"] = "ready"
                store(state)
        for cmd in ops:
            label = cmd["op"]
            require(owned() and not task.done() and not conn.registered.is_set(), "connection_changed")
            if label == STATUS:
                row = dict(status="connected", room=True, device_registered=False)
            elif label == READ:
                row = await chan.receive(cmd.get("seconds", 60))
            else:
                row = await chan.ask(cmd, create=create)
            require(owned() and not conn.registered.is_set(), "connection_changed")
            emit({"op": label, **row})
            if row["status"] in ("reply_unconfirmed", "no_event", "single_only"):
                return False
        ok = True
        return True
    except Exception as exc:
        outcome = None
        if task.done() and not task.cancelled() and not task.exception():
            outcome = getattr(task.result(), "value", None)
        problem = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        detail = getattr(exc, "status", None)
        emit(dict(status="unconfirmed", at=label, error=problem, http=detail if type(detail) is int else None,
                  transport=outcome if outcome in {"auth_rejected","forbidden","unreachable","closed"} else None))
        return False
    finally:
        await chan.close()
        stop.set()
        try:
            await asyncio.wait_for(task, 5)
        except Exception:
            if ok:
                emit(dict(status="close_unconfirmed"))
        emit(dict(counts=dict(chan.stats), registration=conn.registered.is_set()))


def run(create, ops):
    logging.disable(logging.CRITICAL)
    with exclusive(create):
        link, api = sdk()
        from musegadget.muse_turn import MuseTurn
        require(api.FETCH_PATH == "/fetch_vms" and vault.API == "https://api.muse.ai"
                and vault.HOST == "hatch.metaaivm.com", "unexpected_endpoint")
        record = vault.load()
        stamp = vault.VAULT.stat().st_mtime_ns
        state = load_state(record, create)
        vms, status = api.fetch_vms_with_status(record["access"], vault.API)
        if status != 200:
            print_json(dict(status="auth_unconfirmed", http=status))
            return False
        target = vault.select(vms, record["vm"], api.vm_session_id)
        token = target.get("vm_auth_token")
        require(type(token) is str and bool(token), "missing_route")
        def owned():
            return pairing_ok() and stamp == vault.VAULT.stat().st_mtime_ns
        async def start():
            conn = connect(link, record, token, owned)
            return await exchange(link, conn, state, save, MuseTurn, ops, create, owned=owned)
        return asyncio.run(start())


def main(argv):
    if argv not in (["--create"], ["--live"]):
        print_json(dict(status="offline", options=["--create", "--live"]))
        return 0
    try:
        require(sys.flags.isolated and sys.dont_write_bytecode and sys.flags.utf8_mode and os.name == "nt",
                "use_isolated_windows_python")
        create = argv == ["--create"]
        ops = [] if create else parse(sys.stdin.buffer.read())
        return 0 if run(create, ops) else 2
    except (Exception, KeyboardInterrupt) as exc:
        print_json(dict(status="stopped", reason=str(exc) if isinstance(exc, Blocked) else type(exc).__name__))
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
