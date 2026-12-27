"""Windows to Linux: transfer only the three pairing files over verified SSH."""
from pathlib import Path
import hashlib
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from windows_setup import require, read, safe


def payload(base):
    require(base.is_absolute() and safe(base) and base.is_dir() and not safe(base / "rejected.json"),
            "pairing", "配对目录无效、已被撤销或经过重定向。")
    data = bytearray()
    for name in ("identity.json", "pairing.json", "sdk_token"):
        b = read(base / name, 1048576)
        try:
            item = b.split() if name == "sdk_token" else json.loads(b)
            valid = len(item) == 1 if name == "sdk_token" else type(item) is dict and bool(item)
        except (UnicodeError, ValueError, RecursionError):
            valid = False
        require(valid, "pairing", "所选配对文件不完整。请核对原收发目录，未开始传输。", 3)
        data += len(b).to_bytes(4, "big") + hashlib.sha256(b).digest() + b
    return data


remote = """umask 077
exec /usr/bin/python3 -I -B -c '
import sys, hashlib, stat, os, fcntl
from pathlib import Path
home = Path.home()
fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
if os.fstat(fd).st_uid != os.geteuid() or os.fstat(fd).st_mode & 0o022: raise SystemExit("owner")
data = {}
for name in ("identity.json","pairing.json","sdk_token"):
    n = int.from_bytes(sys.stdin.buffer.read(4),"big")
    if not 0 < n <= 1048576: raise SystemExit("size error")
    digest = sys.stdin.buffer.read(32)
    b = sys.stdin.buffer.read(n)
    if len(b)!=n or hashlib.sha256(b).digest()!=digest: raise SystemExit("transfer error")
    data[name]=b
if sys.stdin.buffer.read(1): raise SystemExit("unexpected data")
root = Path.home()/"wechat-state"
root.mkdir(mode=0o700)
p = root/"muse"
p.mkdir(mode=0o700)
for name,b in data.items():
    f = p/name
    with f.open("xb") as w:
        w.write(b)
    if f.read_bytes()!=b or stat.S_IMODE(f.stat().st_mode)!=0o600:
        raise SystemExit("verify error")
print("3/3 verified")
'"""

def send(base, connection):
    send_prepared(payload(base), connection)


def send_prepared(packet, connection):
    code, result = connection.call(remote, data=packet, timeout=90)
    require(code == 0 and result.strip() == b"3/3 verified", "transfer_review",
            "迁移结果未确认。请先核实远端现有状态，切勿再次配对或覆盖。")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit("Usage: transfer.py STATE_DIR PRIVATE_KEY PORT USER@HOST")
    try:
        from ssh_setup import Remote
        state, key, port, server = sys.argv[1:]
        send(Path(state), Remote(server, int(port), key))
        print("3/3 verified")
    except (Exception, KeyboardInterrupt):
        raise SystemExit("Transfer not confirmed. Check the existing state privately before continuing.") from None
