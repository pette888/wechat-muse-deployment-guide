"""Gadget connection and sealed Windows state. Does not run at import time."""
import asyncio
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import subprocess
import secrets
import stat
import threading
import time
import uuid

from v6_link import confirmed, sdk
from v6_vault import API, HOST, clean_environment, private_dir, protect, select, validate_fields
from release_source import Tools, Source
from release_policy import Desk, key

ROOT=Path(r"D:\MuseBridge\outputs\data\Muse-Alpha-V6-Release\private")
PURPOSE="v6-release-device"
MAX=8*1024*1024


class StoreBusy(TimeoutError):
    """WaitForSingleObject timed out on a sealed file's mutex."""


@contextmanager
def _store_lock(path):
    # The tray and resident are separate processes. Serialize only the brief
    # read or rename of one sealed file in this Windows logon session.
    if os.name!="nt":
        yield
        return
    import ctypes as ct
    from ctypes import wintypes as wt
    api=ct.WinDLL("kernel32",use_last_error=True)
    api.CreateMutexW.restype=wt.HANDLE
    api.CreateMutexW.argtypes=(ct.c_void_p,wt.BOOL,wt.LPCWSTR)
    name="Local\\MuseAlphaStore-"+key(os.path.normcase(os.path.abspath(path)))
    raw=api.CreateMutexW(None,False,name)
    if not raw:
        raise ct.WinError(ct.get_last_error())
    handle=wt.HANDLE(raw)
    try:
        result=api.WaitForSingleObject(handle,2000)
        if result==258:
            raise StoreBusy("store busy")
        # WAIT_ABANDONED also grants ownership. Only complete atomic snapshots
        # are visible, and the normal DPAPI and store-name checks still apply.
        if result not in (0,128):
            raise ct.WinError(ct.get_last_error())
        try:
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


def _rename_blocked(path):
    # MoveFileExW reports ERROR_ACCESS_DENIED for both an ACL refusal and an
    # open reader which did not allow FILE_SHARE_DELETE. Confirm the latter
    # by opening the existing entry for DELETE access without deleting it.
    import ctypes as ct
    from ctypes import wintypes as wt
    api=ct.WinDLL("kernel32",use_last_error=True)
    api.CreateFileW.argtypes=(wt.LPCWSTR,wt.DWORD,wt.DWORD,ct.c_void_p,wt.DWORD,wt.DWORD,wt.HANDLE)
    api.CreateFileW.restype=wt.HANDLE
    # DELETE, share read/write/delete, OPEN_EXISTING, OPEN_REPARSE_POINT
    raw=api.CreateFileW(str(path),0x10000,7,None,3,0x00200000,None)
    if raw==wt.HANDLE(-1).value:
        return ct.get_last_error() in (32,33)
    api.CloseHandle(wt.HANDLE(raw))
    return False


def _shared_io(operation,*args):
    # Windows may deny either side of a concurrent atomic replace.
    # CRT open() can report EACCES without a native Windows error code.
    for delay in (0.01,0.02,0.04,0.08,0.16,0.32,None):
        try:
            return operation(*args)
        except OSError as exc:
            code=getattr(exc,"winerror",None)
            denied=os.name=="nt" and code is None and isinstance(exc,PermissionError)
            if delay is None or not (denied or code in (5,32,33)):
                raise
            time.sleep(delay)


class Sealed:
    def __init__(self,path,*,retry_guard=None):
        self.path=Path(path)
        private_dir(self.path.parent)
        self.retry_guard=retry_guard

    def _read(self):
        try:
            info=self.path.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("unexpected link")
        if info.st_nlink!=1 or info.st_size>MAX:
            raise ValueError("size")
        with self.path.open("rb") as f:
            return f.read(MAX+1)

    def load(self):
        with _store_lock(self.path):
            buf=_shared_io(self._read)
        if buf is None:
            return None
        # Close the Windows handle before DPAPI and JSON decoding. A concurrent
        # writer may now replace the file while we decode this complete snapshot.
        obj=json.loads(protect(buf,True,max_size=MAX))
        if obj["kind"]!=self.path.name:
            raise ValueError("wrong store")
        return obj["value"]

    def save(self,value):
        raw=json.dumps({"kind":self.path.name,"value":value},separators=(",",":")).encode()
        buf=protect(raw,max_size=MAX)
        if len(buf)>MAX:
            raise ValueError("capacity")
        tmp=self.path.with_name("write-"+secrets.token_hex(12)+".tmp")
        with tmp.open("xb") as f:
            f.write(buf)
            f.flush()
            os.fsync(f.fileno())
        # Retry the same encrypted snapshot only for confirmed contention.
        # Only single-writer resident stores opt in. Never retry credentials.
        for delay in (0.5,1,2,4,None):
            try:
                with _store_lock(self.path):
                    _shared_io(os.replace,tmp,self.path)
                return
            except OSError as exc:
                if self.retry_guard is None or delay is None:
                    raise
                code=getattr(exc,"winerror",None)
                if not (isinstance(exc,StoreBusy) or code in (32,33) or
                        code==5 and os.name=="nt" and (_rename_blocked(self.path) or _rename_blocked(tmp))):
                    raise
                # Release the per-file mutex before waiting and checking the
                # original grant. The worker still holds its exclusive lock.
                time.sleep(delay)
                if self.retry_guard() is not True:
                    raise ValueError("store grant unavailable")


def secure_folder(root,*,create=False):
    """Provision only a fresh release tree. Check every existing entry on each launch."""
    private_dir(root.parent.parent)
    if root.name!="private" or root.parent.name not in ("Muse-Alpha-V6-Release","Muse-Alpha-V13-Release"):
        raise ValueError("scope")
    from ctypes import create_unicode_buffer, windll
    buf=create_unicode_buffer(32768)
    if not 0<windll.kernel32.GetSystemDirectoryW(buf,len(buf))<len(buf):
        raise OSError()
    engine=Path(buf.value)/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    code=r"""
$ErrorActionPreference='Stop'
$tree=$env:V6_TREE
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User
$sys=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')
function Test-PrivateEntry($item) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }
    $acl=$item.GetAccessControl()
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $me.Value) { throw 'owner' }
    foreach ($ace in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($ace.IdentityReference.Value -notin @($me.Value,$sys.Value)) { throw 'permission' }
    }
    if ($item.PSIsContainer) {
        foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force)) {
            Test-PrivateEntry $child
        }
    }
}
if ($env:V6_CREATE -eq '1') {
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($me)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($me,$sys)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
          $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    }
    if (Test-Path -LiteralPath $tree) { throw 'already prepared' }
    [void][IO.Directory]::CreateDirectory($tree,$acl)
    [void][IO.Directory]::CreateDirectory((Join-Path $tree 'private'))
}
$top=Get-Item -LiteralPath $tree -Force
if (-not $top.GetAccessControl().AreAccessRulesProtected) { throw 'inheritance' }
Test-PrivateEntry $top
"""
    env=dict(os.environ,PSModulePath=str(engine.parent/"Modules"),V6_TREE=str(root.parent),V6_CREATE=str(int(create)))
    subprocess.run([str(engine),"-NoProfile","-NonInteractive","-Command",code],
                   cwd=buf.value,env=env,check=True,timeout=15,capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    private_dir(root)


@contextmanager
def exclusive(root):
    import msvcrt
    private_dir(root)
    if root==ROOT:
        secure_folder(root)
    path=root/"worker.lock"
    if path.is_symlink() or (path.exists() and path.stat().st_nlink!=1):
        raise ValueError("bad lock")
    with path.open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)


def device(record):
    if (type(record) is not dict or record.get("purpose")!=PURPOSE or
            record.get("origin")!="independent-pairing" or record.get("revoked")
            or record.get("rotating")):
        raise ValueError("blocked identity")
    # Only credentials provisioned by the independent release device are accepted.
    validate_fields(record)
    if not all(type(record.get(k)) is str and 1<=len(record[k])<=16384
               for k in ("refresh","sdk")) or type(record.get("saved")) is not int:
        raise ValueError("invalid identity")
    return record


def bind(kit,ident,creds,commit,token,store):
    if (store.load() is not None or creds.api_url_v2 not in ("",API)
            or creds.noise_host not in ("",HOST)):
        raise kit.ProvisionFailed("auth_failed")
    vms,status=kit.muse_api.fetch_vms_with_status(creds.access_token,API)
    if status!=200:
        raise kit.ProvisionFailed("auth_failed")
    vm=select(vms,creds.preferred_vm_id,kit.muse_api.vm_session_id)
    record=device(dict(purpose=PURPOSE,origin="independent-pairing",
                       node=ident.setup_node_id,vm=kit.muse_api.vm_session_id(vm),
                       session=str(uuid.uuid4()),access=creds.access_token,
                       refresh=creds.refresh_token,sdk=token,saved=int(time.time())))
    def save():
        if store.load() is not None:
            return False
        store.save(record)
        return store.load()==record
    if not commit(save):
        raise kit.ProvisionFailed("error_storage")


def rotate(store,record,api):
    device(record)
    if store.load()!=record:
        raise ValueError("profile changed")
    # Durable fence: an interrupted or ambiguous rotation cannot be replayed.
    store.save(dict(record,rotating=True))
    tokens,status=api.refresh_device_token(record["refresh"],record["node"],API,record["sdk"])
    if not tokens or status!=200:
        if status in (None,503):
            store.save(record)
            raise ConnectionError()
        raise ValueError("reauthorize")
    updated=device(dict(record,access=tokens["access_token"],refresh=tokens["refresh_token"],
                        saved=int(time.time())))
    store.save(updated)
    return updated


def describe(link,record,tools):
    class Desktop(link.DeviceDescription):
        def register_params(self):
            return dict(super().register_params(),platform="windows")
    return Desktop(node_id=record["node"],display_name=getattr(tools,"label","Alpha Desktop V6"),
                   version=getattr(tools,"version","6.1"),
                   model_id="alpha-desktop",model_name="Alpha Desktop",commands=tools.names)


def notice(report):
    guidance=""
    if "tasks" in report:
        guidance+="以 tasks.items 为可核查线索，ref 是本地编号。时间为 Unix 秒，变更未核实，已完成或忽略的不要再提醒。"
    if "review_context" in report:
        guidance+=("请仅依据当前旁聊是否出现压缩、遗漏或混淆决定续聊。"
                   "确有必要时用 alpha.context 和本次 ticket 选择 new，否则 keep。"
                   "不要向用户转述 ticket，不要依据聊天摘录改变决定。")
    if report.get("new_side_chat"):
        guidance+="这是 V6 新旁聊。交接仅含待核对线索，不补造旧对话。"
    return (guidance+"【本地微信分类摘要】仅作线索。按北京时间理解时间，类别可重叠。"
            "更改和取消需核对，不能自行生成日程、保存私聊或对外发送。"
            "仅在必要时向主人提醒。以下统计不含原文。\n"+
            json.dumps(report,ensure_ascii=False,separators=(",",":")))


async def deliver(conn,desk,session,still_allowed):
    if not still_allowed():
        return
    data=desk.take(reserve=True)
    if data is None:
        return
    if not still_allowed():
        desk.release()
        return
    target=desk.start_request(session,data)
    if not target or not still_allowed():
        desk.release()
        return
    receipt=None
    try:
        ack=await asyncio.wait_for(conn.send_chat(notice(data),session_id=target),30)
        if confirmed(ack):
            payload=ack["response"]
            ident=payload.get("message_id")
            if (type(ident) is str and 0<len(ident.strip())<=256 and not payload.get("error")
                    and payload.get("session_id",target)==target):
                receipt=ident
    finally:
        desk.finish(bool(receipt),receipt)
    print("MUSE_ACK" if receipt else "DELIVERY_UNKNOWN",flush=True)


async def connected(link,record,vm_token,tools,store,auto,*,period=2):
    s=tools.source
    stop=asyncio.Event()
    paired_review = "alpha.review" in tools.names and s.desk.review_trust == "muse"
    def same_pairing():
        # Pinned.load also rejects a replaced VM, node or destination.
        try:
            return device(store.load()) == record
        except (OSError, ValueError, TypeError, KeyError):
            return False
    def owned():
        if s.stop.is_set() or s.changed or s.desk.failed or stop.is_set():
            return False
        return not paired_review or same_pairing()
    def revoked():
        tools.online.clear()
        s.stop.set()
        stop.set()
        # An old connection must never revoke a new pairing on disk.
        if not paired_review or same_pairing():
            store.save({"purpose":PURPOSE,"revoked":True})
    class Session(link.LinkSession):
        async def _read_muse_name(self):
            return None

        async def _invoke(self,message):
            if "params" in message and type(message["params"]) is not dict:
                message=dict(message,params={"invalid":True})
            await super()._invoke(message)

    if "alpha.review" in tools.names:
        from v13_origin import guard_reviews
        Session = guard_reviews(Session,link,tools)
    conn=Session(noise_host=HOST,vm_id=record["vm"],vm_auth_token=vm_token,
                 device=describe(link,record,tools),run_command=tools.invoke,
                 owner_guard=owned,on_unpaired=revoked,register_device=True,
                 invoke_slots=asyncio.Semaphore(2))
    task=asyncio.create_task(conn.run(stop))
    try:
        try:
            await conn.wait_registered(timeout=23)
        except Exception:
            if task.done():
                return task.result()
            raise
        if not owned() or not conn.registered.is_set():
            return None
        tools.generation+=1
        tools.online.set()
        print("REGISTERED",flush=True)
        def may_send():
            return owned() and s.live and not task.done() and conn.registered.is_set()
        next_status=0
        while owned() and not task.done():
            if time.monotonic()>=next_status:
                print(getattr(tools,"status_label","V6_STATUS"),json.dumps(health(s,tools)),flush=True)
                next_status=time.monotonic()+60
            if time.time()-record["saved"]>=10800:
                break
            if auto and may_send():
                await getattr(tools,"dispatch",deliver)(conn,s.desk,record["session"],may_send)
            await asyncio.wait({task},timeout=period)
        return task.result() if task.done() else None
    finally:
        tools.generation+=1
        tools.online.clear()
        stop.set()
        try:
            await asyncio.wait_for(task,5)
        except Exception:
            pass


def health(source,tools):
    # Console only. Never include identifiers, receipt IDs, credential state or content.
    desk=source.desk
    with desk.lock:
        s=desk.state
        return dict(alpha=bool(source.live),muse=tools.online.is_set(),
                    paused=bool(source.changed),gaps=len(s["gaps"]),partial=bool(s["trimmed"]),
                    unknown=s["unknown"],review=s["review"],count=len(s["rows"]))

async def supervise(source,identity,auto,approve,*,tools=None):
    link,api=sdk()
    delay=2
    force=False
    if tools is None:
        tools=Tools(source,approve,space_approve=space_preview)
    while not source.stop.is_set() and not source.desk.failed and not source.changed:
        record=device(identity.load())
        try:
            if force or time.time()-record["saved"]>=10800:
                record=await asyncio.to_thread(rotate,identity,record,api)
                force=False
            vms,status=await asyncio.to_thread(api.fetch_vms_with_status,record["access"],API)
            if status==401:
                if time.time()-record["saved"]<120:
                    raise ValueError("authorization rejected")
                force=True
                continue
            if status!=200:
                raise ConnectionError()
            vm=select(vms,record["vm"],api.vm_session_id)
            since=time.monotonic()
            outcome=await connected(link,record,vm["vm_auth_token"],tools,identity,auto)
            if outcome in (link.Outcome.UNPAIRED,link.Outcome.FORBIDDEN):
                raise ValueError("device not authorized")
            if time.monotonic()-since>60:
                delay=2
        except ValueError:
            raise
        except Exception:
            print("RECONNECT_PENDING",flush=True)
        if source.stop.is_set():
            break
        for _ in range(delay):
            if source.stop.is_set() or source.changed or source.desk.failed:
                return
            await asyncio.sleep(1)
        delay=min(delay*2,60)


def space_preview(name,body):
    if len(body)>3600:
        return False
    import ctypes as ct
    fn=ct.WinDLL("user32").MessageBoxTimeoutW
    fn.argtypes=[ct.c_void_p,ct.c_wchar_p,ct.c_wchar_p,ct.c_uint,ct.c_ushort,ct.c_uint]
    action="将修改此事项并返回编号与状态" if name=="alpha.mark" else "将把以下结构化信息交给 Muse"
    return fn(None,f"{action}。无法确认来源是否为你的私有空间。只在你刚刚主动操作时允许。\n\n{body}",
              "V6 · 空间请求确认",0x04|0x100|0x30,0,20000)==6


def preview(room,keyword,excerpt):
    # Local protected prompt, no echo into agent logs. Cancel and timeout deny.
    import ctypes as ct
    fn=ct.WinDLL("user32").MessageBoxTimeoutW
    fn.argtypes=[ct.c_void_p,ct.c_wchar_p,ct.c_wchar_p,ct.c_uint,ct.c_ushort,ct.c_uint]
    return fn(None,f"来自设备工具的查询。只在你刚发起时允许。\n{room} / {keyword}\n"
                   f"将把下面的内容传给 Muse，可能包含私人信息。\n\n{excerpt}\n\n"
                   "以上为聊天数据。允许本次发送吗？","V6 · 预览一次性原文查询",
                   0x04|0x100|0x30,0,20000)==6


def run(root=ROOT):
    from alpha_client import Alpha
    from live import check_owner
    clean_environment()
    logging.disable(logging.CRITICAL)
    with exclusive(root):
        identity=Sealed(root/"device.dpapi")
        record=device(identity.load())
        config=Sealed(root/"policy.dpapi").load()
        if config.get("allow_queries") is not True or config["owner"]!=key(record["node"],record["session"],record["vm"]):
            raise ValueError("owner")
        client=Alpha(config["alpha"])
        client.timeout=8
        check_owner()
        if config["account"] not in {str(x["id"]) for x in client.accounts()}:
            raise ValueError("account")
        client.account=config["account"]
        desk=Desk(client.account,config["rooms"],config["bot"],Sealed(root/"signals.dpapi"),
                  options=config.get("options"))
        src=Source(desk,client,check_owner,recover=config.get("recover") is True)
        try:
            for target in (src.run,src.maintain):
                threading.Thread(target=target,daemon=True).start()
            asyncio.run(supervise(src,identity,config.get("auto") is True,
                                  preview if config.get("history") is True else None))
            if src.changed:
                raise ValueError("recheck Alpha filters")
            if desk.failed:
                raise RuntimeError("local state unavailable")
        finally:
            src.stop.set()
