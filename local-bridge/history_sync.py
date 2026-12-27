"""Opt-in ChatLab pull. Each encrypted page is also its own restart checkpoint."""
import ctypes as ct
from ctypes import wintypes as wt
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import zlib

from alpha_client import AlphaError
from bridge import plain

_FATAL = {"HTTP_401", "HTTP_403", "HTTP_405", "HTTP_423", "HTTP_429",
          "HTTP_503", "ACCOUNT_REQUIRED", "OWNER", "OFFLINE", "HISTORY_CRYPTO"}
_TRANSIENT = {"HTTP_408", "HTTP_429", "HTTP_502", "HTTP_503", "HTTP_504", "TIMEOUT"}
_PAGE_PAUSE = 0.15
_BACKOFF = (1, 2, 4)


class _Blob(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ct.c_void_p)]


def _dpapi(data, entropy, decrypt=False):
    # Bind the page to this Windows login and its account, conversation and offset.
    crypt = ct.WinDLL("crypt32", use_last_error=True)
    kernel = ct.WinDLL("kernel32")
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    ref = ct.POINTER(_Blob)
    fn.argtypes = [ref, ct.c_void_p, ref, ct.c_void_p, ct.c_void_p, wt.DWORD, ref]
    fn.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ct.c_void_p]
    kernel.LocalFree.restype = ct.c_void_p
    source, extra = ct.create_string_buffer(data), ct.create_string_buffer(entropy)
    src = _Blob(len(data), ct.addressof(source))
    salt = _Blob(len(entropy), ct.addressof(extra))
    out = _Blob()
    # CRYPTPROTECT_UI_FORBIDDEN, never CRYPTPROTECT_LOCAL_MACHINE.
    if not fn(ct.byref(src), None, ct.byref(salt), None, None, 1, ct.byref(out)):
        raise AlphaError("HISTORY_CRYPTO")
    try:
        return ct.string_at(out.data, out.size)
    finally:
        if out.data:
            ct.memset(out.data, 0, out.size)
            kernel.LocalFree(out.data)


class _Halt(Exception):
    pass


def _number(value):
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 11:
        raise AlphaError("BAD_RESPONSE")
    return int(value)


def _valid_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip())


class HistorySync:
    def __init__(self, client, verify, folder, stop, *, codec=_dpapi):
        self.client, self.verify, self.stop, self.codec = client, verify, stop, codec
        self.account = getattr(client, "account", None)
        self.path = Path(folder) / "history.sqlite3"
        self._guard = threading.Lock()
        self._job = threading.Lock()
        self.foreground = threading.Event()
        self.last_error = None
        self._status = dict(state="idle", sessions=0, pages=0, errors=0)
        if self.path.exists():
            try:
                with closing(self._open()) as db:
                    self._count(db)
            except Exception:
                self._update(state="error", errors=1)

    def _update(self, **fields):
        with self._guard:
            self._status.update(fields)

    def status(self):
        with self._guard:
            return self._status.copy()

    def _count(self, db):
        self._update(pages=db.execute("SELECT count(*) FROM pages").fetchone()[0])

    def _open(self):
        if not plain(self.path.parent) or (self.path.exists() and not plain(self.path)):
            raise AlphaError("HISTORY_PATH")
        return sqlite3.connect(self.path, timeout=5)

    def _key(self, talker):
        return hashlib.sha256(json.dumps([self.account, talker]).encode()).digest()

    def _check(self):
        if self.stop.is_set():
            raise _Halt("stopped")
        if getattr(self.client, "account", None) != self.account:
            raise _Halt("error")

    def _verify(self):
        self._check()
        try:
            if self.verify() is False:
                raise _Halt("error")
        except Exception:
            raise _Halt("error") from None
        self._check()

    def _space(self, size=0):
        if shutil.disk_usage(self.path.parent).free < (512 << 20) + 2 * size + (1 << 20):
            raise _Halt("low_disk")

    def _yield_to_foreground(self, delay):
        # No SQLite transaction is open here. Pause only the background reader.
        self._check()
        if self.stop.wait(delay):
            raise _Halt("stopped")
        while True:
            while self.foreground.is_set():
                self._check()
                if self.stop.wait(0.1):
                    raise _Halt("stopped")
            self._verify()
            if not self.foreground.is_set():
                return

    def _query(self, op, *, adapt=False, **params):
        # Only the two paginated GETs pass here. Keep the same offset or since
        # until a successful response reaches the existing checkpoint logic.
        for attempt, delay in enumerate((_PAGE_PAUSE, *_BACKOFF)):
            self._yield_to_foreground(delay)
            try:
                obj = self.client.query(op, params.copy())
                break
            except AlphaError as exc:
                self._check()
                if str(exc) not in _TRANSIENT or attempt == len(_BACKOFF):
                    raise
                if adapt and str(exc) == "HTTP_503" and op == "chatlab_messages":
                    params["limit"] = max(1, params["limit"] // 4)
        self._check()
        if (not isinstance(obj, dict) or obj.get("error") or obj.get("ok") is False
                or obj.get("success") is False):
            raise AlphaError("BAD_RESPONSE")
        return obj

    def _sessions(self):
        offset, seen = 0, set()
        while True:
            res = self._query("sessions", limit=200, offset=offset, order="desc")
            rows = res.get("sessions") or res.get("items", res.get("sessions"))
            if not isinstance(rows, list):
                raise AlphaError("BAD_RESPONSE")
            before = len(seen)
            for row in rows:
                self._check()
                if isinstance(row, dict):
                    row = next((row.get(k) for k in ("username", "talker", "session_id",
                                "conversation_id", "sessionId", "conversationId", "id")
                                if _valid_id(row.get(k))), None)
                if not _valid_id(row):
                    self._update(errors=self.status()["errors"] + 1)
                elif row not in seen:
                    seen.add(row)
                    yield row
            more = res.get("hasMore", res.get("nextOffset") is not None or len(rows) == 200)
            if more is False:
                return
            nxt = _number(res.get("nextOffset", offset + len(rows)))
            if more is not True or nxt <= offset or len(seen) == before:
                raise AlphaError("BAD_RESPONSE")
            offset = nxt

    def _pull(self, db, talker, adapt=False):
        key = self._key(talker)
        last = db.execute("SELECT number,cursor FROM pages WHERE room=? "
                          "ORDER BY number DESC LIMIT 1", (key,)).fetchone()
        page, since = (last[0] + 1, last[1]) if last else (0, 0)
        limit = 500
        while True:
            self._space()
            try:
                doc = self._query("chatlab_messages", adapt=adapt, talker=talker, since=since, limit=limit)
            except AlphaError as exc:
                if str(exc) != "TOO_LARGE" or limit == 1:
                    raise
                limit //= 2
                continue
            sync, messages = doc.get("sync"), doc.get("messages")
            if (not isinstance(sync, dict) or type(sync.get("hasMore")) is not bool
                    or not isinstance(messages, list)):
                raise AlphaError("BAD_RESPONSE")
            if not messages and not sync["hasMore"]:
                return  # No new messages. Never advance the cursor for an empty batch.
            cursor = _number(sync.get("nextSince"))
            if not messages or cursor <= since:
                raise AlphaError("BAD_RESPONSE")
            raw = json.dumps(doc, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode()
            packed = self.codec(zlib.compress(raw), key + page.to_bytes(8, "big"), False)
            if not packed:
                raise _Halt("error")
            self._space(len(packed))
            self._check()
            with db:
                db.execute("INSERT INTO pages VALUES (?,?,?,?)", (key, page, cursor, packed))
                self._check()
            self._update(pages=self.status()["pages"] + 1)
            if not sync["hasMore"]:
                return
            since, page = cursor, page + 1

    def run(self):
        if not self._job.acquire(blocking=False):
            return self.status()
        try:
            self.last_error = None
            self._update(state="running", sessions=0, errors=0)
            self._verify()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._space()
            with closing(self._open()) as db:
                db.execute("CREATE TABLE IF NOT EXISTS pages (room BLOB, number INTEGER, "
                           "cursor INTEGER NOT NULL, encrypted BLOB NOT NULL, "
                           "PRIMARY KEY(room,number)) WITHOUT ROWID")
                self._count(db)
                # Snapshot the active list before a lengthy sync changes its ordering.
                talkers = list(self._sessions())
                previous_busy = False
                for talker in talkers:
                    try:
                        self._pull(db, talker, adapt=len(talkers)>1)
                    except (_Halt, sqlite3.Error, OSError):
                        raise
                    except Exception as exc:
                        self.last_error = exc_code(exc)
                        # One unavailable room must not block every later checkpoint.
                        # Two consecutive failures indicate wider service trouble.
                        if self.last_error == "HTTP_503" and len(talkers)>1 and not previous_busy:
                            previous_busy = True
                            self._update(errors=self.status()["errors"] + 1)
                            continue
                        if isinstance(exc, AlphaError) and str(exc) in _FATAL:
                            raise
                        previous_busy = False
                        self._update(errors=self.status()["errors"] + 1)
                    else:
                        previous_busy = False
                        self._update(sessions=self.status()["sessions"] + 1)
                self._check()
                self._update(state="partial" if self.status()["errors"] else "done")
        except _Halt as exc:
            self.last_error = "HISTORY_" + str(exc).upper()
            self._update(state=str(exc), errors=self.status()["errors"] + int(str(exc) != "stopped"))
        except Exception as exc:
            self.last_error = exc_code(exc)
            self._update(state="error", errors=self.status()["errors"] + 1)
        finally:
            self._job.release()
        return self.status()

    def read(self, params):
        if not isinstance(params, dict) or set(params) - {"talker", "offset"}:
            raise AlphaError("BAD_REQUEST")
        talker, page = params.get("talker"), params.get("offset", 0)
        if not _valid_id(talker) or type(page) is not int or not 0 <= page < 2**63 - 1:
            raise AlphaError("BAD_REQUEST")
        try:
            self._verify()
            key = self._key(talker)
            if not self.path.is_file():
                raise AlphaError("HISTORY_NOT_FOUND")
            with closing(self._open()) as db:
                row = db.execute("SELECT encrypted, EXISTS(SELECT 1 FROM pages WHERE room=? "
                                 "AND number=?) FROM pages WHERE room=? AND number=?",
                                 (key, page + 1, key, page)).fetchone()
            if row is None:
                raise AlphaError("HISTORY_NOT_FOUND")
            packed = self.codec(row[0], key + page.to_bytes(8, "big"), True)
            data = json.loads(zlib.decompress(packed))
            self._check()
            return dict(nextOffset=page + 1 if row[1] else None, hasMore=bool(row[1]), data=data)
        except AlphaError:
            raise
        except Exception:
            raise AlphaError("HISTORY_READ_FAILED") from None


def exc_code(exc):
    if isinstance(exc, AlphaError) and str(exc) in _TRANSIENT | _FATAL | {"TOO_LARGE","BAD_RESPONSE","HISTORY_PATH","BAD_REQUEST"}:
        return str(exc)
    return "HISTORY_DB" if isinstance(exc,sqlite3.Error) else "HISTORY_ERROR"
