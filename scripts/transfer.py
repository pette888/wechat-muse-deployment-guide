"""Windows to Linux: transfer only the three pairing files over verified SSH."""
from pathlib import Path
import hashlib
import os
import re
import subprocess
import sys

if len(sys.argv) != 5:
    raise SystemExit("Usage: transfer.py STATE_DIR PRIVATE_KEY PORT USER@HOST")
state, key, port, server = sys.argv[1:]
if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*", server):
    raise SystemExit("Expected USER@HOST")
if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
    raise SystemExit("Invalid SSH port")
if not Path(key).is_file():
    raise SystemExit("Missing SSH key")
ssh = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh.exe"
base = Path(state)
if base.is_symlink() or base.is_junction() or (base/'rejected.json').exists():
    raise SystemExit('Refusing a redirected or rejected pairing directory')
payload = bytearray()
for name in ('identity.json', 'pairing.json', 'sdk_token'):
    p = base / name
    if not p.is_file() or p.is_symlink() or not 0 < p.stat().st_size <= 1048576:
        raise SystemExit('Bad local file')
    b = p.read_bytes()
    payload += len(b).to_bytes(4,'big') + hashlib.sha256(b).digest() + b
remote = """umask 077
exec python3 -I -B -c '
import sys, hashlib, stat
from pathlib import Path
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
subprocess.run([str(ssh),'-T','-o','ForwardAgent=no','-o','ConnectTimeout=15','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes',
                '-i',key,'-p',port,server,remote],input=payload,check=True)
