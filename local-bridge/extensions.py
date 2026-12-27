"""Read-only compatibility queries using the account-bound Alpha HTTP client.

One page per source. No MCP RPC, arbitrary URL, local file access, or XML parsing.
Let the caller apply MediaBridge.replace() and its normal output paging.
"""
from calendar import monthrange
from collections import Counter
from datetime import date, datetime
import re

from alpha_client import AlphaError, _params, _short
from media_bridge import _ROUTE


_PAGE = "limit offset"
_TIME = "date start_time end_time"
_CHAT = f"username {_PAGE} {_TIME}"
_SEARCH = f"{_CHAT} query cursor sender_id session_type"
_SNS = f"{_CHAT} query usernames"
_MESSAGE = f"{_CHAT} message_id server_id"
_CONTEXT = f"{_CHAT} anchor_id before after media"
_POST = f"{_SNS} post_id idx"
_TOOLS = {}


def _add(group, names, fields, required, description):
    for name in names.split():
        _TOOLS[f"wechat.{group}.{name}"] = (fields.split(), required.split(), description)


_add("mobile", "get_overview get_home_snapshot", _PAGE, "",
     "当前账号会话概览。未读和类型统计限本页，首页快照另含会话预览。")
_add("mobile", "resolve_target", "query limit", "query",
     "同时匹配联系人、会话和朋友圈发布者。每个来源至多取 20 条，公众号依据返回类型识别。")
_add("mobile", "search_context search_chat", _SEARCH, "query",
     "跨会话按 cursor、单会话按 offset 搜索。发送人和类型只过滤本页。search_context 另查命中对象。")
_add("mobile", "get_chat_context", _CONTEXT, "username",
     "读取会话一页或指定日期，可按 anchor_id 截取该页上下文。")
_add("mobile", "get_session_bundle", _CHAT + " media include_stats", "username",
     "会话资料、消息和可选的本页统计。")
_add("mobile", "get_analytics", _CHAT + " metric", "",
     "metric 为 sessions、messages 或 moments。会话和消息只统计单页，消息须指定 username。")
_add("mobile", "search_moments", _SNS, "",
     "按关键词、发布者或日期搜索朋友圈，并请求媒体链接。")
_add("moments", "search_moments", _SNS + " media", "",
     "按关键词、发布者或日期搜索朋友圈。可选 media。")
_add("moments", "get_media_url get_article_thumb_url get_remote_video_url", _POST, "post_id",
     "查指定页 post_id 对应的媒体、文章封面或视频。idx 为媒体索引，缺少 idx 时按数组从 0 编号。")
_add("moments", "get_self_info", "", "",
     "仅返回发布者列表中明确标注本人或 ID 与当前账号相同的条目。")
_add("chat", "search_messages list_search_senders", _SEARCH, "query",
     "搜索单会话或全局。发送人筛选和分布限本页，跨会话用 cursor，指定会话用 offset。")
_add("chat", "get_message_around", _CONTEXT, "username anchor_id",
     "在指定页内定位消息，按前后各 0 至 50 条返回。")
_add("chat", "get_daily_message_counts", "username month limit offset", "username month",
     "按本地日期汇总指定月份中本页可识别时间的消息。月格式 YYYY-MM。")
_add("chat", "get_message_raw", _MESSAGE, "username",
     "按 message_id 或 server_id 匹配页内单条 HTTP 记录，沿用桥接脱敏。")
_add("chat", "resolve_chat_history resolve_app_message", _CHAT + " server_id", "username server_id",
     "只返回该页目标消息已有的结构化转发记录或卡片字段。无结构化字段时无法展开。")
_add("contacts", "get_contact_profile", "username", "username",
     "精确匹配联系人概览，范围限 HTTP contacts 已提供的字段。")
_add("media", "get_avatar_url", "username", "username",
     "仅取该联系人记录已有的头像链接，不代理外部下载。")
_add("media", "get_chat_emoji_url get_chat_video_thumb_url", _MESSAGE, "username",
     "按 message_id 或 server_id 匹配本页已有的表情或视频封面链接。")
_add("mobile", "get_message_media_bundle", _MESSAGE, "username",
     "按 message_id 或 server_id 匹配消息中已有的 Alpha 媒体链接。")
_add("mobile", "get_media_links", _MESSAGE + " post_id idx", "",
     "按 post_id 取本页朋友圈媒体，按 username 与消息 ID 取本页聊天媒体，仅 username 取头像。")

_NUM = {"limit": (1, 200), "offset": (0, 10_000_000), "before": (0, 50), "after": (0, 50),
        "idx": (0, 999), "start_time": (0, 9_999_999_999), "end_time": (0, 9_999_999_999)}
_ENUM = {"metric": ["sessions", "messages", "moments"], "session_type": ["group", "private"]}
_BOOL = {"media", "include_stats"}
_IDS = {"message_id", "anchor_id", "server_id", "post_id"}
_ID_FIELDS = ("username", "userName", "wxid", "session_id", "conversation_id", "conversationId", "talker")
_SERVER = ("server_id", "serverId", "msgSvrId", "msg_svr_id")
_MID = ("id", "messageId", "message_id", "localId", "local_id", "rawid")
_SENDER = ("sender_id", "senderId", "senderUsername", "sender_username", "sourceId")
_ALIASES = {"keyword": "query", "session_id": "username", "conversation_id": "username"}


def _prop(k):
    if k in _NUM:
        lo, hi = _NUM[k]
        prop = dict(type="integer", minimum=lo, maximum=hi)
        if k in ("start_time", "end_time"):
            prop["description"] = "Unix 秒，不能与 date 同时指定。"
        if k == "limit":
            prop["default"] = 20
        return prop
    if k in _ENUM:
        return dict(type="string", enum=_ENUM[k][:])
    if k in _BOOL:
        return dict(type="boolean")
    if k == "usernames":
        return dict(type="array", minItems=1, maxItems=100, items=_prop("username"))
    if k in _IDS:
        return dict(anyOf=[_prop("username"), dict(type="integer", minimum=0, maximum=2**64-1)])
    if k in ("date", "month"):
        return dict(type="string", pattern=r"^[0-9]{4}-[0-9]{2}" + ("-[0-9]{2}$" if k == "date" else "$"))
    return dict(type="string", minLength=1, maxLength=4096 if k == "cursor" else 256)


def _bad():
    raise AlphaError("BAD_REQUEST")


def _identifier(v):
    return _short(v) and not re.search(r"[/\\,:?#%]", v) and v not in (".", "..")


def _validate(fields, required, args):
    if not isinstance(args, dict):
        _bad()
    p = {}
    for key, v in args.items():
        k = _ALIASES.get(key, key)
        if k not in fields or k in p:
            _bad()
        if k in _NUM:
            if type(v) is not int or not _NUM[k][0] <= v <= _NUM[k][1]:
                _bad()
        elif k in _BOOL:
            if type(v) is not bool:
                _bad()
        elif k in _ENUM:
            if v not in _ENUM[k]:
                _bad()
        elif k == "usernames":
            if not isinstance(v, list) or not 1 <= len(v) <= 100 or not all(map(_identifier, v)):
                _bad()
        elif k in ("month", "date"):
            try:
                if not isinstance(v, str) or not re.fullmatch(_prop(k)["pattern"], v):
                    _bad()
                dt = date.fromisoformat(v + ("-01" if k == "month" else ""))
                if dt.year < 1970:
                    _bad()
            except ValueError:
                _bad()
        elif k in _IDS and type(v) is int and 0 <= v < 2**64:
            v = str(v)
        elif k in ("query", "cursor"):
            if not _short(v, _prop(k)["maxLength"]):
                _bad()
        elif not _identifier(v):
            _bad()
        p[k] = v
    if (set(required) - p.keys() or ("date" in p and p.keys() & {"start_time", "end_time"})
            or ("username" in p and "usernames" in p)
            or len({"message_id", "server_id", "post_id"} & p.keys()) > 1
            or p.get("start_time", 0) > p.get("end_time", 9_999_999_999)):
        _bad()
    return p


def _time(p):
    if "month" in p:
        d = date.fromisoformat(p["month"] + "-01")
        last = d.replace(day=monthrange(d.year, d.month)[1])
        return dict(start=d.strftime("%Y%m%d"), end=last.strftime("%Y%m%d"))
    if "date" in p:
        day = p["date"].replace("-", "")
        return dict(start=day, end=day)
    return {k: p[k + "_time"] for k in ("start", "end") if k + "_time" in p}


def _get(row, keys):
    if isinstance(row, dict):
        for k in keys:
            v = row.get(k)
            if type(v) in (int, str) and v != "":
                return str(v)
    return None


def _rows(result, *keys):
    for k in (*keys, "items", "data", "list", "results"):
        if isinstance(result.get(k), list):
            return result[k]
    raise AlphaError("BAD_RESPONSE")


def _page(result, rows):
    keys = ("next_cursor", "nextCursor", "hasMore", "has_more", "nextOffset", "total")
    return {"sampleSize": len(rows), "upstream": {k: result[k] for k in keys if k in result}}


def _stamp(row):
    raw = _get(row, ("sent_at_unix_ms", "sentAtUnixMs", "timestamp", "createTime",
                     "create_time", "time", "timestampMs"))
    if raw and re.fullmatch("[0-9]{1,13}", raw):
        return int(raw) * (1000 if len(raw) <= 10 else 1)
    return None


def _stats(rows):
    days, senders = Counter(), Counter()
    for r in rows:
        t, sender = _stamp(r), _get(r, _SENDER)
        if sender is not None:
            senders[sender] += 1
        if t is not None:
            try:
                days[datetime.fromtimestamp(t / 1000).date().isoformat()] += 1
            except (ValueError, OverflowError, OSError):
                continue
    return dict(byDay=dict(sorted(days.items())), unknownTime=len(rows)-days.total(),
                bySender=dict(senders.most_common()), unknownSender=len(rows)-senders.total())


def _one(rows, keys, ident):
    hits = [r for r in rows if _get(r, keys) == ident]
    if len(hits) > 1:
        raise AlphaError("AMBIGUOUS_MATCH")
    return hits[0] if hits else None


def _links(value, hint="", prefix="", depth=0):
    """Reuse links, never mint new routes from user-provided identifiers."""
    if depth > 12:
        return []
    if isinstance(value, dict) and hint == "video|live":
        if (_get(value, ("type", "mediaType", "media_type")) or "").lower() in ("video", "live"):
            prefix += ".video"
    if isinstance(value, str):
        if hint and not re.search(hint, prefix, re.I):
            return []
        if _ROUTE.fullmatch(value):
            return [value]
        if hint == "avatar|headimg" and re.fullmatch(r"https://[A-Za-z0-9.-]+/[^\s\\]{1,4096}", value):
            return [value]
        return []
    if isinstance(value, dict):
        # Never interpret plaintext message bodies as resource references.
        pairs = ((k, v) for k, v in value.items()
                 if re.search(r"media|image|url|voice|video|thumb|avatar|headimg|emoji|audio|photo|file|sticker|cover|article|live", k, re.I))
    elif isinstance(value, list):
        pairs = (("", v) for v in value)
    else:
        return []
    return [url for k, v in pairs for url in _links(v, hint, prefix+"."+k, depth+1)]


class Extensions:
    def __init__(self, client, verify):
        self.client, self.verify = client, verify
        self.account = client.account

    @staticmethod
    def names():
        return set(_TOOLS)

    @staticmethod
    def schema(name):
        if not isinstance(name, str) or name not in _TOOLS:
            raise AlphaError("UNSUPPORTED")
        fields, required, desc = _TOOLS[name]
        schema = dict(type="object", properties={k: _prop(k) for k in fields},
                      required=required[:], additionalProperties=False)
        if "message_id" in fields and "post_id" not in fields:
            schema["oneOf"] = [{"required": ["message_id"]}, {"required": ["server_id"]}]
        if name.endswith(".search_moments"):
            schema["anyOf"] = [{"required": [k]} for k in (
                "username", "usernames", "query", "date", "start_time", "end_time")]
        if name.endswith(".get_media_links"):
            schema["anyOf"] = [{"required": ["post_id"]}, {"required": ["username"]}]
        if name.endswith(".resolve_target"):
            schema["properties"]["limit"]["maximum"] = 20
        return dict(name=name, description=desc, available=True, source="http_extension", inputSchema=schema)

    def _query(self, op, **p):
        _params(op, p)
        if self.verify() is False:
            raise AlphaError("VERIFY_FAILED")
        if not self.account or self.client.account != self.account:
            raise AlphaError("ACCOUNT_MISMATCH")
        result = self.client.query(op, p)
        if self.client.account != self.account:
            raise AlphaError("ACCOUNT_MISMATCH")
        if (not isinstance(result, dict) or result.get("error") or result.get("ok") is False
                or result.get("success") is False):
            raise AlphaError("BAD_RESPONSE")
        return result

    def call(self, name, args):
        if not isinstance(name, str) or name not in _TOOLS:
            raise AlphaError("UNSUPPORTED")
        fields, required, desc = _TOOLS[name]
        p = _validate(fields, required, args)
        tool = name.rsplit(".", 1)[1]
        data = self._dispatch(tool, p)
        return {"source": "http_extension", "scope": desc, **data}

    def _dispatch(self, tool, p):
        user = p.get("username")
        page = dict(limit=p.get("limit", 20), offset=p.get("offset", 0))
        if tool == "get_analytics":
            metric = p.get("metric", "messages" if user else "sessions")
            if metric == "moments":
                if p.keys() & {"limit", "offset"}:
                    _bad()
                opts = {"usernames": [user]} if user else {}
                return dict(metric=metric, stats=self._query("sns_stats", **opts, **_time(p)))
            if metric == "messages" and not user:
                _bad()
            if metric == "sessions":
                if user or _time(p):
                    _bad()
                tool = "get_overview"
        if tool in ("get_home_snapshot", "get_overview"):
            res = self._query("sessions", order="desc", **page)
            rows = _rows(res, "sessions")
            types = Counter(_get(r, ("sessionType", "session_type")) or "unknown" for r in rows)
            counts = [r["unreadCount"] for r in rows if isinstance(r, dict)
                      and type(r.get("unreadCount")) is int and r["unreadCount"] >= 0]
            data = dict(metric="sessions", accountId=self.account, byType=dict(types),
                        unreadKnown=sum(counts), unreadUnknown=len(rows)-len(counts), **_page(res, rows))
            if tool == "get_home_snapshot":
                data["sessions"] = rows
            return data
        if tool == "resolve_target":
            if page["limit"] > 20:
                _bad()
            return self._targets(p["query"], page["limit"])
        if tool == "get_self_info":
            rows = _rows(self._query("sns_usernames"), "users", "usernames", "publishers")
            hits = [r for r in rows if (isinstance(r, dict) and
                    (r.get("isSelf") is True or r.get("is_self") is True or _get(r, _ID_FIELDS) == self.account))
                    or r == self.account]
            return dict(found=len(hits) == 1, profile=hits[0] if len(hits) == 1 else None)
        if tool in ("search_chat", "search_context", "search_messages", "list_search_senders"):
            return self._search(tool, p)
        if tool == "search_moments" or "post_id" in p:
            return self._moments(tool, p, page)
        if "idx" in p:
            _bad()
        if tool == "get_media_links" and not p.keys() & {"message_id", "server_id"}:
            if set(p) != {"username"}:
                _bad()
            tool = "get_avatar_url"
        if tool in ("get_avatar_url", "get_contact_profile"):
            profile = self._profile(user)
            if tool == "get_avatar_url":
                links = _links(profile, "avatar|headimg")
                return dict(found=bool(links), links=links)
            return dict(found=profile is not None, profile=profile)
        return self._messages(tool, p, page)

    def _profile(self, user):
        rows = _rows(self._query("contacts", usernames=[user], limit=1), "contacts")
        return _one(rows, _ID_FIELDS, user)

    def _targets(self, query, limit):
        contacts = _rows(self._query("contacts", keyword=query, limit=limit), "contacts")
        sessions = _rows(self._query("sessions", keyword=query, limit=limit), "sessions")
        users = _rows(self._query("sns_usernames"), "users", "usernames", "publishers")
        fields = _ID_FIELDS + ("name", "displayName", "nickName", "nickname", "remark")
        authors = [r for r in users if any(query.casefold() in x.casefold() for x in (
            [r] if isinstance(r, str) else [_get(r, (k,)) or "" for k in fields]))]
        officials = [r for r in contacts + sessions
                     if _get(r, ("sessionType", "contactType", "type")) == "official"]
        return dict(contacts=contacts[:limit], sessions=sessions[:limit], publishers=authors[:limit],
                    officials=officials[:limit], perSourceLimit=limit)

    def _search(self, tool, p):
        user = p.get("username")
        opts = dict(keyword=p["query"], limit=p.get("limit", 20), **_time(p))
        if user:
            if "cursor" in p:
                _bad()
            res = self._query("messages", talker=user, offset=p.get("offset", 0), **opts)
        else:
            if "offset" in p:
                _bad()
            if "cursor" in p:
                opts["cursor"] = p["cursor"]
            res = self._query("search", **opts)
        rows = _rows(res, "hits", "messages")
        meta = _page(res, rows)
        if "sender_id" in p:
            rows = [r for r in rows if _get(r, _SENDER) == p["sender_id"]]
        sessions = []
        if rows and ("session_type" in p or tool == "search_context"):
            sessions = _rows(self._query("sessions", limit=200, order="desc"), "sessions")
        if "session_type" in p:
            known = {_get(r, _ID_FIELDS): _get(r, ("sessionType", "session_type")) for r in sessions
                     if _get(r, _ID_FIELDS)}
            def matches(r):
                session = user or _get(r, _ID_FIELDS) or ""
                kind = _get(r, ("sessionType", "session_type")) or known.get(session)
                if kind is None and session.endswith("@chatroom"):
                    kind = "group"
                return kind == p["session_type"]
            rows = [r for r in rows if matches(r)]
            meta["typeScope"] = "按命中记录、最近 200 个会话及 @chatroom 标识识别，排除未知类型。"
        if tool == "list_search_senders":
            stats = _stats(rows)
            return dict(bySender=stats["bySender"], unknownSender=stats["unknownSender"], **meta)
        data = dict(items=rows, count=len(rows), **meta)
        if tool == "search_context":
            ids = list(dict.fromkeys(v for r in rows for v in
                        (user or _get(r, _ID_FIELDS), _get(r, _SENDER)) if _identifier(v)))[:20]
            contacts = []
            if ids:
                contacts = _rows(self._query("contacts", usernames=ids, limit=len(ids)), "contacts")
            data.update(contacts=[r for r in contacts if _get(r, _ID_FIELDS) in ids],
                        sessions=[r for r in sessions if _get(r, _ID_FIELDS) in ids],
                        contextScope="前 20 个命中对象，限最近 200 个会话内的匹配记录。")
        return data

    def _moments(self, tool, p, page):
        opts = _time(p)
        if "query" in p:
            opts["keyword"] = p["query"]
        if "username" in p or "usernames" in p:
            opts["usernames"] = p["usernames"] if "usernames" in p else [p["username"]]
        if tool == "search_moments" and not opts:
            _bad()
        res = self._query("sns_timeline", media=p.get("media", True), **opts, **page)
        rows = _rows(res, "posts", "moments", "timeline")
        meta = _page(res, rows)
        if tool == "search_moments":
            return dict(items=rows, **meta)
        post = _one(rows, ("post_id", "postId", "id", "snsId", "sns_id"), p["post_id"])
        target = post
        if "idx" in p and post:
            media = post.get("media")
            if not isinstance(media, list):
                media = []
            target = next((r for i, r in enumerate(media)
                           if (_get(r, ("idx", "index")) or str(i)) == str(p["idx"])), None)
        hint = {"get_article_thumb_url": "thumb|cover", "get_remote_video_url": "video|live"}.get(tool, "")
        links = list(dict.fromkeys(_links(target, hint)))
        return dict(found=bool(links), postMatched=post is not None, links=links, **meta)

    def _messages(self, tool, p, page):
        user = p.get("username")
        specific = tool not in {"get_chat_context", "get_message_around", "get_session_bundle",
                                "get_daily_message_counts", "get_analytics"}
        if not user or (specific and not p.keys() & {"message_id", "server_id"}):
            _bad()
        if p.keys() & {"before", "after"} and "anchor_id" not in p:
            _bad()
        want_links = tool in {"get_media_links", "get_message_media_bundle", "get_chat_emoji_url",
                              "get_chat_video_thumb_url"}
        res = self._query("messages", talker=user, media=p.get("media", want_links), **_time(p), **page)
        rows = _rows(res, "messages")
        meta = _page(res, rows)
        if specific:
            keys, ident = (_SERVER, p["server_id"]) if "server_id" in p else (_MID, p["message_id"])
            msg = _one(rows, keys, ident)
            if want_links:
                hint = {"get_chat_emoji_url": "emoji|sticker", "get_chat_video_thumb_url": "thumb|cover"}.get(tool, "")
                if hint == "emoji|sticker" and _get(msg, ("type", "localType", "local_type")) in ("47", "emoji"):
                    hint = ""
                links = list(dict.fromkeys(_links(msg, hint)))
                return dict(found=bool(links), messageMatched=msg is not None, links=links, **meta)
            if tool == "get_message_raw":
                return dict(found=msg is not None, message=msg, **meta)
            fields = (("chatHistory", "chat_history", "recordItems", "record_items", "forwardedMessages")
                      if tool == "resolve_chat_history" else ("appMessage", "app_message", "appMsg", "card", "link"))
            parts = {k: msg[k] for k in fields if msg and isinstance(msg.get(k), (dict, list)) and msg[k]}
            return dict(found=bool(parts), messageMatched=msg is not None, structured=parts, **meta)
        if tool in ("get_daily_message_counts", "get_analytics"):
            stats = _stats(rows)
            if tool == "get_daily_message_counts":
                stats = {k: stats[k] for k in ("byDay", "unknownTime")}
            return dict(metric="messages", stats=stats, **meta)
        if "anchor_id" in p:
            anchor = _one(rows, _MID, p["anchor_id"])
            if anchor is None:
                return dict(found=False, items=[], **meta)
            if any(_stamp(r) is None for r in rows):
                return dict(found=True, items=[anchor], contextScope="时间字段不全，仅返回锚点。", **meta)
            ordered = sorted(rows, key=_stamp)
            i = ordered.index(anchor)
            return dict(found=True, items=ordered[max(0, i-p.get("before", 5)):i+1+p.get("after", 5)],
                        contextScope="按本页时间升序，同时间保持原相对顺序。", **meta)
        data = dict(items=rows, **meta)
        if tool == "get_session_bundle":
            sessions = _rows(self._query("sessions", keyword=user, limit=20), "sessions")
            data.update(session=_one(sessions, _ID_FIELDS, user), profile=self._profile(user))
            if p.get("include_stats", False):
                data["stats"] = _stats(rows)
        return data
