"""Opaque, process-local references for Alpha 0.5.0's read-only media GETs."""
import base64
import binascii
from collections import OrderedDict
import http.client
import io
import re
import secrets
import threading
import time
from urllib.parse import urlencode

from alpha_client import AlphaError


CHUNK = 48 * 1024
MAX_INLINE = 8 * 1024 * 1024
MAX_STREAMS = 3
MAX_REFS = 512
IDLE = 120
_MD5 = re.compile(r"[0-9A-Fa-f]{32}")
_REF = re.compile(r"alpha-media:[a-f0-9]{32}")
_ROUTE = re.compile(
    r"(?:(?i:http://(?:localhost|127\.0\.0\.1):5031))?"
    r"(/api/v1/media/(?:by-md5/[a-fA-F0-9]{32}|(?:proxy/)?"
    r"[A-Za-z0-9_~+\-][A-Za-z0-9_~.+\-=]{0,8191}))"
    r"(?:\?[^#\s]*)?")
_LOCAL = re.compile(r"^(?:[a-zA-Z]:[/\\]|\\\\|file://)", re.I)
_MIME = re.compile(r"[a-z0-9.+_-]{1,40}/[a-z0-9.+_-]{1,80}")


class _Reader:
    def __init__(self, response, mime, total, connection=None):
        self.response, self.connection = response, connection
        self.mime, self.total = mime, total
        self.last = None
        self.ahead = b""
        self.used = time.monotonic()

    def close(self):
        try:
            if self.response:
                self.response.close()
        finally:
            if self.connection:
                self.connection.close()
            self.response = self.connection = None

    def page(self, offset):
        self.used = time.monotonic()
        if self.last and self.last["offset"] == offset:
            return self.last.copy()
        if self.last and (not self.last["hasMore"] or self.last["nextOffset"] != offset):
            raise AlphaError("MEDIA_OFFSET")
        # A one-byte lookahead disambiguates an exact-size final chunk for
        # chunked responses. The same connection stays open across pages.
        buf = self.ahead + self.response.read(CHUNK + 1 - len(self.ahead))
        self.ahead = buf[CHUNK:]
        part = buf[:CHUNK]
        end = offset + len(part)
        if self.total is not None and (end > self.total or bool(self.ahead) != (end < self.total)):
            raise AlphaError("MEDIA_TRUNCATED")
        if not self.ahead:
            self.total = end
            self.close()
        self.last = dict(base64=base64.b64encode(part).decode("ascii"), mime=self.mime,
                         offset=offset, nextOffset=end, hasMore=bool(self.ahead), total=self.total)
        return self.last.copy()


class MediaBridge:
    """One instance per selected Alpha account. No URLs are accepted by fetch()."""

    def __init__(self, client, verify):
        self.client, self.verify = client, verify
        self.account = client.account
        self._refs = OrderedDict()
        self._streams = OrderedDict()
        self._lock = threading.RLock()
        self._bytes = 0
        self._timer = None
        self._closed = False

    def _check(self):
        if self._closed or not self.account or self.account != self.client.account:
            raise AlphaError("ACCOUNT_MISMATCH")

    def _forget_reader(self, key):
        reader = self._streams.pop(key)
        try:
            reader.close()
        except OSError:
            pass

    def _prune(self):
        for key, reader in list(self._streams.items()):
            if time.monotonic() - reader.used >= IDLE:
                self._forget_reader(key)

    def _tick(self):
        with self._lock:
            self._timer = None
            self._prune()
            self._schedule()

    def _schedule(self):
        if self._streams and not self._timer and not self._closed:
            self._timer = threading.Timer(15, self._tick)
            self._timer.daemon = True
            self._timer.start()

    def close(self):
        with self._lock:
            self._closed = True
            if self._timer:
                self._timer.cancel()
                self._timer = None
            for key in list(self._streams):
                self._forget_reader(key)
            self._refs.clear()
            self._bytes = 0

    def _put(self, path, data=b"", mime=""):
        with self._lock:
            self._check()
            while len(self._refs) >= MAX_REFS or self._bytes + len(data) > MAX_INLINE:
                old, (_, buf, _) = self._refs.popitem(last=False)
                self._bytes -= len(buf)
                for key in list(self._streams):
                    if key[0] == old:
                        self._forget_reader(key)
            ref = "alpha-media:" + secrets.token_hex(16)
            self._refs[ref] = path, data, mime
            self._bytes += len(data)
            return ref

    def inline(self, base64_text, mime):
        """For trusted MCP image content only. Never called from a file parameter."""
        if (not isinstance(mime, str) or not mime.startswith("image/") or not _MIME.fullmatch(mime)
                or not isinstance(base64_text, str) or not base64_text
                or len(base64_text) > ((MAX_INLINE + 2) // 3) * 4):
            raise AlphaError("BAD_IMAGE")
        try:
            data = base64.b64decode(base64_text, validate=True)
        except (ValueError, binascii.Error):
            raise AlphaError("BAD_IMAGE") from None
        if not data or len(data) > MAX_INLINE:
            raise AlphaError("BAD_IMAGE")
        return self._put(None, data, mime)

    def replace(self, obj, depth=0):
        if depth > 32:
            raise AlphaError("BAD_RESPONSE")
        if isinstance(obj, dict):
            return {k: self.replace(v, depth + 1) for k, v in obj.items()
                    if re.sub("[^a-z]", "", k.lower()) not in ("localpath", "medialocalpath")}
        if isinstance(obj, list):
            return [self.replace(v, depth + 1) for v in obj]
        if isinstance(obj, str):
            match = _ROUTE.fullmatch(obj)
            if match:
                path = match[1]
                if path.endswith(("/proxy", "/by-md5")) or self.client._token in path:
                    return "[redacted]"
                return self._put(path)
            if obj.startswith("alpha-media:"):
                # MCP image attachments have already passed through inline().
                with self._lock:
                    return obj if obj in self._refs else "[redacted]"
            if "/api/v1/media/" in obj or _LOCAL.match(obj):
                return "[redacted]"
        return obj

    def _open(self, path, wav):
        # Rebuild the URL: discard response-supplied query strings, never follow redirects.
        query = {"account": self.account}
        if wav:
            query["format"] = "wav"
        if self.verify() is False:
            raise AlphaError("ALPHA_UNVERIFIED")
        conn = http.client.HTTPConnection("127.0.0.1", 5031, timeout=25)
        response = None
        try:
            conn.request("GET", path + "?" + urlencode(query), headers={
                "Authorization": "Bearer " + self.client._token,
                "Accept": "*/*", "Accept-Encoding": "identity",
            })
            response = conn.getresponse()
            if response.status != 200:
                raise AlphaError("HTTP_" + str(int(response.status)))
            mime = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if not _MIME.fullmatch(mime) or self.client._token.lower() in mime:
                mime = "application/octet-stream"
            length = response.getheader("Content-Length")
            if length is not None and not re.fullmatch(r"[0-9]{1,19}", length):
                raise AlphaError("BAD_RESPONSE")
            return _Reader(response, mime, int(length) if length else None, conn)
        except Exception:
            if response:
                response.close()
            conn.close()
            raise

    def fetch(self, params):
        if (not isinstance(params, dict) or set(params) - {"ref", "md5", "format", "offset"}
                or ("ref" in params) == ("md5" in params)
                or ("format" in params and params["format"] != "wav")):
            raise AlphaError("BAD_REQUEST")
        offset = params.get("offset", 0)
        wav = "format" in params
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise AlphaError("BAD_REQUEST")
        with self._lock:
            self._check()
            self._prune()
            if "md5" in params:
                md5 = params["md5"]
                if wav or not isinstance(md5, str) or not _MD5.fullmatch(md5):
                    raise AlphaError("BAD_REQUEST")
                path = "/api/v1/media/by-md5/" + md5.lower()
                ref = path
            else:
                ref = params["ref"]
                if not isinstance(ref, str) or not _REF.fullmatch(ref):
                    raise AlphaError("BAD_REQUEST")
                if ref not in self._refs:
                    raise AlphaError("MEDIA_EXPIRED")
                self._refs.move_to_end(ref)
                path, buf, mime = self._refs[ref]
                if wav and (not path or path.count("/") != 4):
                    raise AlphaError("BAD_REQUEST")
            key = (ref, wav)
            reader = self._streams.get(key)
            if reader is None and offset:
                raise AlphaError("MEDIA_OFFSET")
            try:
                if reader is None:
                    while len(self._streams) >= MAX_STREAMS:
                        self._forget_reader(next(iter(self._streams)))
                    reader = self._open(path, wav) if path else _Reader(io.BytesIO(buf), mime, len(buf))
                    self._streams[key] = reader
                    self._schedule()
                self._streams.move_to_end(key)
                return reader.page(offset)
            except AlphaError as exc:
                if str(exc) != "MEDIA_OFFSET" and key in self._streams:
                    self._forget_reader(key)
                raise
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if key in self._streams:
                    self._forget_reader(key)
                raise AlphaError("TIMEOUT" if isinstance(exc, TimeoutError) else "OFFLINE") from None
