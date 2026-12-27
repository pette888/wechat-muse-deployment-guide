"""Read-only client for Alpha Desktop 0.5.0. Only the local UI chooses an account.

https://github.com/Alpha-zua/alpha-releases/blob/v0.5.0/docs/api/http-api.md
"""
import datetime
import html
import http.client
import json
import re
from contextlib import contextmanager
from urllib.parse import quote, unquote, urlencode


class AlphaError(Exception):
    """A fixed diagnostic code only. Do not expose HTTP bodies or exception text."""


def stream_code(obj, fallback):
    if not isinstance(obj,dict):
        return fallback
    error=obj.get("error")
    val=obj.get("code") or (error.get("code") if isinstance(error,dict) else None)
    if not val and obj.get("event") in ("push.filter_changed","push.session_limit"):
        val=obj["event"]
    if not isinstance(val,str):
        return fallback
    code=val.upper().replace(".","_")
    return code if code in {"PUSH_FILTER_CHANGED","PUSH_SESSION_LIMIT","PUSH_DISABLED",
        "PUSH_NOT_READY","PUSH_UNAVAILABLE","SERVER_BUSY","SERVICE_UNAVAILABLE",
        "BACKEND_UNAVAILABLE","ENGINE_NOT_READY","DATA_NOT_READY","QUERY_TIMEOUT"} else fallback


_FIELDS = {
    "health": set(),
    "sessions": {"keyword", "limit", "offset", "order"},
    "messages": {"talker", "keyword", "limit", "offset", "start", "end", "media"},
    "search": {"keyword", "limit", "cursor", "start", "end", "group_by_conversation"},
    "contacts": {"keyword", "limit", "offset", "usernames"},
    "members": {"talker", "limit", "offset", "includeMessageCounts"},
    "chatlab_sessions": {"cursor", "limit"},
    "chatlab_messages": {"talker", "since", "end", "limit"},
    "sns_timeline": {"usernames", "keyword", "start", "end", "media", "limit", "offset"},
    "sns_usernames": set(),
    "sns_stats": {"usernames", "keyword", "start", "end"},
    "push_status": set(),
    "export_formats": set(),
}
HTTP_OPS = set(_FIELDS)
_ROUTES = {"members": "group-members", "chatlab_sessions": "sessions",
           "sns_timeline": "sns/timeline", "sns_usernames": "sns/usernames",
           "sns_stats": "sns/export/stats", "push_status": "push/status",
           "export_formats": "exports/formats"}
_LIMITS = {"sessions": 200, "messages": 10000, "chatlab_sessions": 10000,
           "chatlab_messages": 5000, "sns_timeline": 200}
_MAX_BODY = 32 * 1024 * 1024
_MAX_EVENT = 256 * 1024
_ALLOWED_EVENTS = {"stream.ready", "stream.error", "message.new", "message.revoke",
                   "push.session_limit", "push.filter_changed"}
_PRIVATE = re.compile(
    r"token|secret|passw(?:or)?d|credential|authorization|cookie|bearer|signature|"
    r"^(?:auth|loginpass|headers?|apikey|sign|sig|passwd|key|skey|pwd|pass|passticket)$|"
    r"(?:aes|access|api|private|cipher|media|auth|cdn|db|database|encrypt|decrypt|"
    r"file|image|session|download|thumb|voice|video|client|app|secure|enc|dec|sns|wx)key", re.I)
_QUERY = re.compile(r"\?([^#\s<>\"'?\u3000]+)")
_CREDENTIAL_PAIR = re.compile(
    r"""(?i)(?:^|[^\w])["']?([a-z][\w.-]{0,64})["']?\s*[:=]\s*"""
    r"""(?:"[^"]*"|'[^']*'|[^\s,;&<>]+)""")
_XML_NAME = re.compile(r"<\s*/?\s*(?:[\w.-]+:)?([\w.-]+)|\s([\w.-]+)\s*=", re.I)
_BEARER = re.compile(r"(?i)\bbearer\s+\S+")
_HEADER = re.compile(r"(?i)\b(?:authorization|set-cookie|cookie)\s*[:=][^\r\n]*")


def _private_key(key):
    return _PRIVATE.search(re.sub(r"[^a-zA-Z]", "", unquote(key)))


def _filter_query(match):
    pairs = match[1].split("&")
    safe = [p for p in pairs if not _private_key(p.partition("=")[0].removeprefix("amp;"))]
    if len(safe) == len(pairs):
        return match[0]
    filtered = "&".join(p for p in safe if p)
    return "?" + filtered if filtered else ""


def _clean_text(s, secret):
    if secret:
        s = s.replace(secret, "[redacted]")
        if not secret.isalnum() and "%" in s:
            s = s.replace(quote(secret, safe=""), "[redacted]")
    if any(c in s for c in "?&=:<>% \r\n\t"):
        # Attribute names such as cdnthumbAesKey also occur in escaped quoted XML.
        if "<" in s or "&lt;" in s or "&#" in s or "%3c" in s.lower():
            xml = html.unescape(unquote(s))
            if any(_private_key(a or b) for a, b in _XML_NAME.findall(xml)):
                return "[redacted]"
        if "?" in s and "=" in s:
            s = _QUERY.sub(_filter_query, s)
        if "bearer" in s.lower():
            s = _BEARER.sub("[redacted]", s)
        if "=" in s or ":" in s:
            s = _HEADER.sub("[redacted]", s)
            s = _CREDENTIAL_PAIR.sub(
                lambda m: "[redacted]" if _private_key(m[1]) else m[0], s)
    return s


def _short(value, size=256):
    return (isinstance(value, str) and 0 < len(value) <= size and value.strip() == value
            and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value))


def _time_ms(value, end):
    if type(value) not in (str, int) or not re.fullmatch(r"[0-9]{1,13}", str(value)):
        raise AlphaError("BAD_REQUEST")
    s = str(value)
    if len(s) == 8:
        try:
            dt = datetime.datetime.strptime(s, "%Y%m%d")
            return int((dt + datetime.timedelta(days=int(end))).timestamp() * 1000) - int(end)
        except (ValueError, OSError, OverflowError):
            raise AlphaError("BAD_REQUEST") from None
    return int(s) * (1000 if len(s) <= 10 else 1)


def _params(op, params):
    if (not isinstance(op, str) or op not in _FIELDS or not isinstance(params, dict)
            or not all(isinstance(k, str) for k in params)):
        raise AlphaError("BAD_REQUEST")
    p = {}
    aliases = {"username": "talker", "session_id": "talker", "conversation_id": "talker",
               "query": "keyword"}
    if op == "members":
        aliases["chatroomId"] = "talker"
    for k, v in params.items():
        key = aliases.get(k, k)
        if key in p or key not in _FIELDS[op]:
            raise AlphaError("BAD_REQUEST")
        p[key] = v
    if "limit" in _FIELDS[op]:
        p.setdefault("limit", 100 if op == "chatlab_sessions" else 20)
    if op in ("messages", "members", "chatlab_messages") and "talker" not in p:
        raise AlphaError("BAD_REQUEST")
    if op == "search" and "keyword" not in p:
        raise AlphaError("BAD_REQUEST")
    for key, value in p.items():
        if key in ("offset", "limit"):
            valid = type(value) is int and (
                1 <= value <= _LIMITS.get(op, 10000) if key == "limit" else 0 <= value <= 10_000_000)
        elif op == "chatlab_messages" and key in ("since", "end"):
            valid = (type(value) in (str, int) and re.fullmatch(r"[0-9]{1,11}", str(value)))
        elif key == "usernames":
            names = value.split(",") if isinstance(value, str) else value
            cap = 2000 if op == "contacts" else 100
            valid = (isinstance(names, list) and 1 <= len(names) <= cap and all(
                _short(x) and "," not in x for x in names))
            if valid:
                p[key] = ",".join(names)
        elif key in ("start", "end"):
            _time_ms(value, key == "end")
            continue
        elif key == "order":
            valid = value in ("asc", "desc")
        elif key in ("group_by_conversation", "media", "includeMessageCounts"):
            valid = type(value) in (bool, int) and value in (0, 1)
            if op == "sns_timeline":
                p[key] = "1" if value else "0"
            else:
                p[key] = "true" if value else "false"
        elif op == "chatlab_messages" and key == "talker":
            valid = (_short(value) and value not in (".", "..")
                     and not re.search(r"[/\\?#%]", value))
        else:
            valid = _short(value, 4096 if key == "cursor" else 256)
        if not valid:
            raise AlphaError("BAD_REQUEST")
    if "start" in p and "end" in p and _time_ms(p["start"], False) > _time_ms(p["end"], True):
        raise AlphaError("BAD_REQUEST")
    if "since" in p and "end" in p and int(p["since"]) > int(p["end"]):
        raise AlphaError("BAD_REQUEST")
    if op == "messages" and p.get("media") == "true" and "keyword" in p and p["limit"] > 128:
        raise AlphaError("BAD_REQUEST")
    return p


def _clean(obj, secret, depth=0):
    if depth > 48:
        raise AlphaError("BAD_RESPONSE")
    if isinstance(obj, dict):
        # A profile's personal motto is commonly called signature. Continue
        # stripping URL signatures and signed query parameters.
        profile=bool(obj.keys() & {"username","nickName","nickname","wxid","displayName","gender","region"})
        return {k: _clean(v, secret, depth + 1) for k, v in obj.items()
                if (not _private_key(k) or (profile and k.lower()=="signature"))
                and _clean_text(k, secret) == k}
    if isinstance(obj, list):
        return [_clean(v, secret, depth + 1) for v in obj]
    if isinstance(obj, str):
        return _clean_text(obj, secret)
    return obj


def _decode(raw, secret):
    try:
        obj = json.loads(raw.decode("utf-8-sig"), parse_constant=lambda _: None)
        if not isinstance(obj, (dict, list)):
            raise AlphaError("BAD_RESPONSE")
        clean = _clean(obj, secret)
        json.dumps(clean, ensure_ascii=False, allow_nan=False).encode()
        return clean
    except (ValueError, RecursionError):
        raise AlphaError("BAD_RESPONSE") from None


def _events(response, stop):
    event, lines, size = "", [], 0
    while not stop.is_set():
        raw = response.readline(_MAX_EVENT + 1)
        if stop.is_set():
            break
        if not raw:
            raise AlphaError("DISCONNECTED")
        size += len(raw)
        if size > _MAX_EVENT:
            raise AlphaError("TOO_LARGE")
        line = raw.rstrip(b"\r\n")
        if not line:
            if lines or event:
                yield event, b"\n".join(lines)
            event, lines, size = "", [], 0
        elif line.startswith(b"event:"):
            event = line[6:].strip().decode("ascii", "replace")
        elif line.startswith(b"data:"):
            lines.append(line[5:].lstrip(b" "))


class Alpha:
    def __init__(self, token):
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{32,256}", token):
            raise AlphaError("INVALID_TOKEN")
        self._token = token
        self.account = ""
        self.timeout = 155

    def _selected(self):
        if not _short(self.account):
            raise AlphaError("ACCOUNT_REQUIRED")
        return self.account

    @contextmanager
    def _request(self, route, params, stream=False):
        # Direct socket, no environment proxies, cookies, redirects or URL credentials.
        conn = http.client.HTTPConnection("127.0.0.1", 5031, timeout=45 if stream else self.timeout)
        try:
            path = "/api/v1/" + route
            headers = {"Accept": "text/event-stream" if stream else "application/json"}
            if route != "health":
                headers["Authorization"] = "Bearer " + self._token
            query = urlencode(params)
            if route == "contacts" and len(query) > 6000:
                # Same strictly read-only operation, using JSON to avoid a long request line.
                payload = {**params, "usernames":params["usernames"].split(",")}
                body = json.dumps(payload, ensure_ascii=False).encode()
                if len(body) > 1024 * 1024:
                    raise AlphaError("TOO_LARGE")
                headers["Content-Type"] = "application/json"
                conn.request("POST", path, body=body, headers=headers)
            else:
                conn.request("GET", path + ("?" + query if query else ""), headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    if stream and response.status==503:
                        try:
                            detail=json.loads(response.read(8192))
                        except (ValueError,OSError,http.client.HTTPException):
                            detail={}
                        code=stream_code(detail,"")
                        if code and self._token not in code:
                            raise AlphaError("HTTP_503_"+code[:35])
                    raise AlphaError("HTTP_" + str(int(response.status)))
                if stream and response.getheader("Content-Type", "").split(";")[0].strip().lower() != "text/event-stream":
                    raise AlphaError("BAD_RESPONSE")
                yield response
        except TimeoutError:
            raise AlphaError("TIMEOUT") from None
        except (OSError, http.client.HTTPException):
            raise AlphaError("OFFLINE") from None
        finally:
            conn.close()

    def _json(self, route, params):
        with self._request(route, params) as resp:
            raw = resp.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            raise AlphaError("TOO_LARGE")
        obj = _decode(raw, self._token)
        if isinstance(obj, dict):
            if obj.get("error") or obj.get("ok") is False or obj.get("success") is False:
                raise AlphaError("BAD_RESPONSE")
            if isinstance(obj.get("data"), dict):
                obj = {**{k: v for k, v in obj.items() if k != "data"}, **obj["data"]}
        return obj

    def accounts(self):
        obj = self._json("accounts", {})
        if isinstance(obj, dict):
            obj = next((obj[k] for k in ("accounts", "items", "list", "data")
                        if isinstance(obj.get(k), list)), None)
        if not isinstance(obj, list):
            raise AlphaError("BAD_RESPONSE")
        result, seen = [], set()
        for row in obj:
            if isinstance(row, str):
                row = {"id": row}
            if not isinstance(row, dict):
                raise AlphaError("BAD_RESPONSE")
            ident = next((row[k] for k in ("account_id", "accountId", "id", "wxid", "username")
                          if _short(row.get(k))), None)
            if not ident or ident in seen:
                raise AlphaError("BAD_RESPONSE")
            seen.add(ident)
            name = next((row[k] for k in ("displayName", "display_name", "nickname", "nickName",
                                          "name", "username") if _short(row.get(k))), ident)
            result.append({"id": ident, "name": name})
        return result

    def query(self, op, params):
        p = _params(op, params)
        route = _ROUTES.get(op, op)
        if op == "push_status":
            p["accountId"] = self._selected()
        elif op not in ("health", "export_formats"):
            p["account"] = self._selected()
        if op == "members":
            # WeFlow-compatible group-member listing need not expose offset pagination.
            p["chatroomId"] = p.pop("talker")
            limit, offset = p.pop("limit"), p.pop("offset", 0)
        elif op == "chatlab_sessions":
            p["format"] = "chatlab"
        elif op == "chatlab_messages":
            route = "sessions/" + quote(p.pop("talker"), safe="") + "/messages"
        obj = self._json(route, p)
        if isinstance(obj, list):
            obj = {"items": obj}
        if op == "members":
            for k in ("members", "items", "data", "groupMembers", "list"):
                if isinstance(obj.get(k), list):
                    rows = obj[k]
                    obj[k] = rows[offset:offset + limit]
                    more = offset + limit < len(rows)
                    obj.update(total=len(rows), count=len(obj[k]), hasMore=more,
                               nextOffset=offset + limit if more else None)
        return obj

    def stream(self, stop_event):
        account = self._selected()
        with self._request("push/messages", {"accountId": account}, stream=True) as resp:
            for header, raw in _events(resp, stop_event):
                if header and header not in _ALLOWED_EVENTS and header != "message":
                    continue
                data = _decode(raw, self._token) if raw else {}
                if not isinstance(data, dict):
                    raise AlphaError("BAD_RESPONSE")
                name = data.get("event") or header
                if not isinstance(name, str) or name not in _ALLOWED_EVENTS:
                    continue
                if data.get("accountId", account) != account:
                    raise AlphaError("ACCOUNT_MISMATCH")
                data["event"] = name
                yield data
                if name in ("stream.error", "push.filter_changed", "push.session_limit"):
                    raise AlphaError("STREAM_ERROR")
