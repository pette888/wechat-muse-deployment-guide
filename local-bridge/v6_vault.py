"""Test-only Windows identity. No V5 paths, no browser cookies, no plaintext vault."""
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import re
import uuid

ROOT = Path(r"D:\MuseBridge\outputs\data\Muse-Alpha-V6-Sim")
PRIVATE = ROOT / "private"
VAULT = PRIVATE / "simulation.dpapi"
API = "https://api.muse.ai"
HOST = "hatch.metaaivm.com"


def private_dir(path=PRIVATE):
    if os.name != "nt" or not path.is_dir():
        raise ValueError("private directory unavailable")
    for p in [path, *path.parents]:
        if p.is_symlink() or p.is_junction():
            raise ValueError("unexpected link")


def clean_environment():
    for k in list(os.environ):
        if k.upper().startswith(("MUSEGADGET_", "SSL_CERT_", "SSLKEYLOG", "WEBSOCKETS_")):
            os.environ.pop(k, None)


def validate(record):
    if type(record) is not dict or set(record) != {"purpose","node","vm","session","access"}:
        raise ValueError("unexpected profile")
    if record["purpose"] != "alpha-v6-simulation":
        raise ValueError("wrong purpose")
    return validate_fields(record)


def validate_fields(record):
    if not re.fullmatch("gadget-[0-9a-f]{6}",record["node"]):
        raise ValueError("invalid node")
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", record["vm"]):
        raise ValueError("invalid VM")
    sid = uuid.UUID(record["session"])
    if sid.version != 4 or str(sid) != record["session"]:
        raise ValueError("invalid session")
    if not re.fullmatch(r"[!-~]{12,16384}", record["access"]):
        raise ValueError("invalid device credential")
    return record


def protect(data, decrypt=False, *, max_size=65536):
    class Blob(ct.Structure):
        _fields_ = [("size",wt.DWORD), ("ptr",ct.c_void_p)]
    if not 0 < len(data) <= max_size <= 8388608:
        raise ValueError("bad size")
    buf = ct.create_string_buffer(data)
    src, dst = Blob(len(data),ct.addressof(buf)), Blob()
    lib = ct.WinDLL("crypt32", use_last_error=True)
    fn = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    fn.argtypes = (ct.POINTER(Blob),ct.c_void_p,ct.c_void_p,ct.c_void_p,ct.c_void_p,
                   wt.DWORD,ct.POINTER(Blob))
    fn.restype = wt.BOOL
    try:
        # Current user, no UI. DPAPI also authenticates the sealed record.
        if not fn(ct.byref(src),None,None,None,None,1,ct.byref(dst)):
            raise ValueError("DPAPI refused")
        return ct.string_at(dst.ptr,dst.size)
    finally:
        ct.memset(src.ptr,0,src.size)
        if dst.ptr:
            ct.memset(dst.ptr,0,dst.size)
            ct.WinDLL("kernel32").LocalFree(ct.c_void_p(dst.ptr))


def save(record, path=VAULT):
    private_dir(path.parent)
    sealed = protect(json.dumps(validate(record)).encode())
    if json.loads(protect(sealed,True)) != record:
        raise ValueError("vault mismatch")
    with path.open("xb") as f:
        f.write(sealed)
        f.flush()
        os.fsync(f.fileno())


def load(path=VAULT):
    private_dir(path.parent)
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("invalid vault")
    with path.open("rb") as f:
        return validate(json.loads(protect(f.read(65537),True)))


def select(vms, preferred, get_id):
    if not preferred and len(vms) != 1:
        raise ValueError("ambiguous VM")
    choices=[v for v in vms if not preferred or get_id(v)==preferred]
    if len(choices) != 1 or not get_id(choices[0]):
        raise ValueError("wrong VM")
    return choices[0]
