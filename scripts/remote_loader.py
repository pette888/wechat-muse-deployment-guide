"""Bootstrap for an explicitly selected Linux account. Invoked by ssh_setup.py only."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid

NAMES = ("linux_setup.py", "bridge_ctl.py", "status.py", "first_chat.py", "reply_recovery.py")
# The client uses this fixed list. No unrestricted paths or commands are accepted.


def require(condition):
    if not condition:
        raise ValueError("setup package or owner mismatch")


def safe(path, *, folder=False, home=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    require(info.st_uid == os.geteuid() and not info.st_mode & (0o022 if home else 0o077))
    return path


def contents(path, limit=256 * 1024):
    require(0 < safe(path).stat().st_size <= limit)
    return path.read_bytes()


def packet(files):
    require(type(files) is dict and set(files) == set(NAMES))
    require(all(isinstance(s, str) and 0 < len(s) < 131072 for s in files.values()))
    return json.dumps(files, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def bundle_home(home, tag, data=None):
    """Only add missing public files. Check every byte again before execution."""
    require(re.fullmatch("[0-9a-f]{64}", tag))
    top = safe(home, folder=True, home=True) / ".wechat-muse-setup"
    folder = top / tag
    if data is not None:
        require(hashlib.sha256(data).hexdigest() == tag)
        files = json.loads(data)
        require(data == packet(files))
    for p in (top, folder):
        if data is not None:
            p.mkdir(mode=0o700, exist_ok=True)
        safe(p, folder=True)
    if data is not None:
        for name, value in files.items():
            p = folder / name
            # Interrupted writes cannot leave a partial file in the executable bundle.
            with tempfile.NamedTemporaryFile(dir=top, prefix=".part-", delete=False) as out:
                out.write(value.encode("utf-8"))
                out.flush()
                os.fsync(out.fileno())
            try:
                os.link(out.name, p)
            except FileExistsError:
                pass
            finally:
                os.unlink(out.name)
    require({p.name for p in folder.iterdir()} == set(NAMES))
    actual = {name: contents(folder / name).decode("utf-8") for name in NAMES}
    require(hashlib.sha256(packet(actual)).hexdigest() == tag)
    return folder / "linux_setup.py"


def private_route(home):
    """Return the single validated side-chat ID through the private SSH pipe."""
    root = safe(home, folder=True, home=True) / "wechat-state"
    safe(root, folder=True)
    safe(root / "wechat", folder=True)
    safe(root / "wechat/session.json")
    raw_owner = contents(root / "owner.id", 1024)
    owner = raw_owner.decode().strip()
    require(owner and "," not in owner and not any(c.isspace() for c in owner))
    data = contents(root / "bridge.env", 4096)
    lines = data.decode("utf-8").splitlines()
    settings = dict(s.split("=", 1) for s in lines)
    require(len(settings) == len(lines) == 6)
    sid = settings.pop("MUSE_SESSION_ID")
    require(settings == {"MUSE_BACKEND": "gadget", "DEVICE_TOOLS": "off", "MCP_ENABLED": "off",
                         "BRIDGE_DEBUG": "0", "PUSH_PORT": "0"})
    require(str(uuid.UUID(sid)) == sid and uuid.UUID(sid).version == 4)
    flag = root / ".linux-start-v1"
    if flag.is_symlink() or flag.exists():
        require(contents(flag, 32) == hashlib.sha256(data + b"\0" + raw_owner).digest())
    return sid.encode("ascii")


def main(args):
    require(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode)
    os.umask(0o077)
    home = Path.home()
    if args == ["route"]:
        require(not sys.stdout.isatty() and not sys.stdin.isatty())
        sys.stdout.buffer.write(private_route(home))
        return
    mode, tag = args
    require(mode in ("stage", "apply", "private"))
    source = sys.stdin.buffer.read(512 * 1024) if mode == "stage" else None
    entry = bundle_home(home, tag, source)
    if mode == "stage":
        print("verified")
        return
    opt = "--interactive" if mode == "private" else "--json"
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "utf8", str(entry), "--apply", opt])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt):
        raise SystemExit(4) from None
