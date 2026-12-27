"""Private Linux helper. One fixed Muse-only initialization, no WeChat or device tools."""
import asyncio
import getpass
import hashlib
import importlib.util
import logging
import os
from pathlib import Path
import stat
import sys
import uuid
import warnings


MARK = ".first-chat-v1"
LINK_SHA256 = "dd6bc50f56e563e44f650cd72f4251055f0f07e9d7b883e022ac8ed216412c77"
MESSAGE = "专用旁聊初始化。请只回复“已就绪”，不要调用工具、创建任务或向其他会话发送消息。"


def require(ok):
    if not ok:
        raise ValueError("first chat not confirmed")


def check_empty(state, lock=None):
    def owned(path, folder=False):
        st = path.lstat()
        require(st.st_uid == os.geteuid() and not st.st_mode & 0o077)
        require(stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
        return st

    owned(state, True)
    allowed = {"bridge_ctl.py", "status.py", "first_chat.py", "bridge.lock", "muse", "wechat"}
    for entry in state.iterdir():
        require(entry.name in allowed)
        owned(entry, entry.name in {"muse", "wechat"})
        if entry.name == "wechat":
            require(not any(entry.iterdir()))
    muse = state / "muse"
    owned(muse, True)
    require({p.name for p in muse.iterdir()} == {"identity.json", "pairing.json", "sdk_token"})
    for item in muse.iterdir():
        require(0 < owned(item).st_size <= 1048576)
    if lock is not None:
        require(os.path.samestat(owned(state / "bridge.lock"), os.fstat(lock)))


def reserve(state, sid):
    # A crash, failed fsync, timeout or ambiguous response must never permit another POST.
    with (state / MARK).open("xb") as file:
        file.write(sid.encode("ascii"))
        file.flush()
        os.fsync(file.fileno())
    folder = os.open(state, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def verify_ack(result, sid, acknowledgement):
    def valid(part):
        require(type(part) is dict and not part.get("error") and part.get("ok", True) is True)
        if "status" in part:
            require(type(part["status"]) is int and 200 <= part["status"] < 300)

    ids = {"session_id", "message_id", "is_thread"}
    aliases = {"sessionId", "messageId", "isThread"}
    valid(result)
    require(result.get("ok") is True and "status" in result and not (ids | aliases).intersection(result))
    body = acknowledgement(result)
    valid(body)
    if "result" in body:
        require(not (ids | aliases).intersection(body))
        body = body["result"]
        valid(body)
    require("result" not in body and not aliases.intersection(body))
    require(body.get("session_id") == sid and body.get("is_thread") is True)
    require(type(body.get("message_id")) is str and body["message_id"].strip())


async def initialize(state, backend, select_vm, acknowledgement, guard):
    try:
        guard()
        await backend.start()
        vms = await backend.list_vms()
        preferred = backend.preferred_vm_id
        require(len(vms) == 1 if not preferred else sum(vm.vm_id == preferred for vm in vms) == 1)
        vm = select_vm(vms, forced_vm_id=preferred)
        require(vm.vm_id and (not preferred or vm.vm_id == preferred))
        session = await backend.create_session(vm)
        require(session._register_device is False)
        stop = asyncio.Event()
        task = asyncio.create_task(session.run(stop))
        try:
            await backend.wait_session_ready(session)
            sid = str(uuid.uuid4())
            require(uuid.UUID(sid).version == 4)
            before = await asyncio.wait_for(session.open_side_chat(sid), 15)
            require(before.session_id == sid and before.exists is False)
            require(not task.done() and not session.registered.is_set() and session._register_device is False)
            guard()
            reserve(state, sid)
            result = await asyncio.wait_for(session.send_chat(MESSAGE, session_id=sid), 30)
            verify_ack(result, sid, acknowledgement)
            after = await asyncio.wait_for(session.open_side_chat(sid), 15)
            require(after.session_id == sid and after.exists is True)
            require(not task.done() and not session.registered.is_set())
        finally:
            stop.set()
            await asyncio.wait_for(task, 8)
    finally:
        await backend.close()


def main():
    require(sys.platform == "linux" and sys.argv[1:] == ["--new"])
    require(all(f.isatty() for f in (sys.stdin, sys.stdout, sys.stderr)))
    os.umask(0o077)
    state = Path.home() / "wechat-state"
    require(Path(__file__).absolute() == state / "first_chat.py")
    check_empty(state)
    import fcntl
    lock = os.open(state / "bridge.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_empty(state, lock)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            require(getpass.getpass(
                "确认所有旧桥已停且无待发，仅向新建的本人 Muse 旁聊发送一次下列初始化语。"
                "不发送微信。\n" + MESSAGE + "\n同意请输入 SEND（隐藏） "
            ).strip() == "SEND")
        # Silence third-party diagnostics, including exceptions and low-level writes.
        with open(os.devnull, "wb") as sink:
            for fd in (1, 2):
                os.dup2(sink.fileno(), fd)
        logging.disable(logging.CRITICAL)
        # The no-registration switch is an internal attribute of this exact SDK.
        source = Path(importlib.util.find_spec("musegadget.link_client").origin)
        require(hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == LINK_SHA256)
        from musegadget.link_client import acknowledgement
        from wechat_muse_bridge.muse_client import GadgetMuseBackend, select_vm
        backend = GadgetMuseBackend(state / "muse", device_tools=None)
        asyncio.run(asyncio.wait_for(initialize(
            state, backend, select_vm, acknowledgement, lambda: check_empty(state, lock)
        ), 110))
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        raise SystemExit(1) from None
