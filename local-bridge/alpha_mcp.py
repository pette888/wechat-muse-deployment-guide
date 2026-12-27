"""Local Alpha tool catalog with per-account query ownership and opt-in exports."""
import hashlib
import http.client
import json
import os
import re
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit
from alpha_client import AlphaError, _clean, _private_key, _short
from bridge import plain

GROUPS = {
    "wechat.core": "get_status list_tools list_accounts get_account_info",
    "wechat.contacts": "list_contacts resolve_contact get_contact_profile get_group_members",
    "wechat.chat": "list_sessions resolve_session get_messages search_messages list_search_senders get_message_around get_message_anchor get_daily_message_counts get_message_raw resolve_chat_history resolve_app_message",
    "alpha.messages": "search_page resolve_search_hit",
    "wechat.moments": "get_self_info list_timeline search_moments list_users get_media_url get_article_thumb_url get_remote_video_url get_local_video_url",
    "wechat.biz": "list_accounts get_messages get_pay_records get_proxy_image_url",
    "wechat.analytics": "get_wrapped_meta get_wrapped_card get_wrapped_annual",
    "wechat.media": "get_avatar_url get_chat_image_url get_chat_emoji_url get_chat_video_thumb_url get_chat_video_url get_chat_voice_url get_decrypted_resource_url get_proxy_image_url get_favicon_url",
    "wechat.mobile": "get_overview get_home_snapshot resolve_target search_context search_chat get_chat_context get_session_bundle search_moments get_media_links get_message_media_bundle get_analytics",
    "wechat.favorites": "list_items",
    "wechat.forensics": "list_records",
}
READ = frozenset(pkg+"."+name for pkg, names in GROUPS.items() for name in names.split())
REPORTS = {"wechat.analytics.get_account_report","wechat.analytics.get_chat_report"}
START = "alpha.tools.start_query"
GET = "alpha.tools.get_query"
CANCEL = "alpha.tools.cancel_query"
JOBS = {START,GET,CANCEL}
EXPORT = "alpha.exports.start"
KNOWN = READ | REPORTS | JOBS | {EXPORT}
EXPORT_ROOT = Path(r"D:\MuseBridge\outputs\data\Muse-Alpha-V3\private\exports")
EXTENSIONS = {"json":"json","markdown":"md","chatlab-json":"json","chatlab-jsonl":"jsonl",
              "html":"html","txt":"txt","xlsx":"xlsx","arkme-json":"json","sql":"sql","weclone":"json"}
TIMES = {"start_time_unix_ms","end_time_unix_ms"}
EXPORT_INPUT = {"conversation_id","format","include_media"} | TIMES
GLOBAL = {"wechat.core.get_status", "wechat.core.list_tools", "wechat.core.list_accounts"}
CONTROL = {"account","accountid","accounts","accountids","token","accesstoken","apikey",
           "headers","authorization","outputdir","destinationpath","command","key","password",
           "filenamepath","localpath","filepath","sql"}
MAX_BYTES = 32 * 1024 * 1024
ACCOUNT_FIELDS = ("account","account_id","accountId")
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_DYNAMIC = re.compile(r"(get|list|search|resolve|count|find|read)_[a-z0-9_]+")
_RISK = re.compile(r"send|delete|destroy|write|update|create|save|remove|drop|edit|cancel|"
                   r"export|upload|download|execute|script|shell|command|tool|method|rpc|"
                   r"argument|payload|proxy|request|webhook|endpoint|header|auth|url|uri|"
                   r"domain|host|href|file|path|folder|directory|output|destination|sql|"
                   r"analysisid|runid|account|cache|sync|forward|publish|invoke|callback")


def normalized(key):
    return re.sub("[^a-z0-9]", "", key.lower())


def dynamic_read(row):
    """New tools must declare safe hints, a known package and a simple scoped schema."""
    package, _, short = row["name"].rpartition(".")
    hints = row.get("annotations",{})
    if (package not in GROUPS or not _DYNAMIC.fullmatch(short) or _RISK.search(normalized(short))
            or hints.get("readOnlyHint") is not True or hints.get("destructiveHint") is not False
            or hints.get("openWorldHint") is True):
        return False
    schema = row["inputSchema"]
    props = schema.get("properties",{})
    if (schema.get("type") != "object" or len(set(props).intersection(ACCOUNT_FIELDS)) != 1
            or schema.get("additionalProperties",False) is not False
            or schema.keys() & {"$ref","$defs","anyOf","oneOf","allOf","patternProperties"}):
        return False
    for key,spec in props.items():
        if not isinstance(spec,dict) or spec.get("type") not in ("integer","boolean","number","string"):
            return False
        if key in ACCOUNT_FIELDS:
            if spec.get("type")!="string":
                return False
        elif (normalized(key) in CONTROL or _private_key(key) or _RISK.search(normalized(key))
              or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}",key)):
            return False
    return True


def eligible(row):
    name = row["name"]
    schema = row.get("inputSchema")
    hints = row.get("annotations",{})
    if (not isinstance(schema,dict) or not isinstance(schema.get("properties",{}),dict)
            or not isinstance(hints,dict) or hints.get("destructiveHint",False) is not False
            or (name != EXPORT and hints.get("readOnlyHint",True) is not True)):
        return False
    props = schema.get("properties",{})
    required = schema.get("required",[])
    if not isinstance(required,list) or not all(isinstance(k,str) and k in props for k in required):
        return False
    if name in REPORTS:
        return "account" in props
    if name in JOBS:
        return ({"tool","arguments"} if name==START else {"run_id"}) <= props.keys()
    if name==EXPORT:
        return {"account_id","destination_path","conversation_id","format"} <= props.keys()
    return name in READ or dynamic_read(row)


def export_destination(fmt):
    # Private already exists when the bridge starts. Never follow a reparse point.
    try:
        base = EXPORT_ROOT
        if not base.is_absolute() or any(not plain(p) or not p.is_dir() for p in base.parents):
            raise AlphaError("EXPORT_LOCATION")
        base.mkdir(mode=0o700,exist_ok=True)
        if not plain(base) or base.resolve(strict=True)!=base:
            raise AlphaError("EXPORT_LOCATION")
        directory = base / secrets.token_hex(16)
        directory.mkdir(mode=0o700)
        dest = directory / ("chat."+EXTENSIONS[fmt])
        if (not plain(directory) or directory.resolve(strict=True)!=directory
                or os.path.lexists(dest)):
            raise AlphaError("EXPORT_LOCATION")
        return dest
    except (OSError,RuntimeError):
        raise AlphaError("EXPORT_LOCATION") from None


def result_field(data,key):
    for row in (data,data.get("data") if isinstance(data,dict) else None):
        if isinstance(row,dict) and _short(row.get(key),512):
            return row[key]
    return None


class Catalog:
    def __init__(self, client, verify, media, single=False):
        self.client, self.verify, self.media = client, verify, media
        self.single = single
        self.tools = None
        self.expires = 0
        self.links = OrderedDict()
        self.native = set()
        self.export_enabled = False
        self.runs = OrderedDict()
        self.analyses = OrderedDict()
        self.instance = secrets.token_hex(16)

    def observe(self, obj):
        # No arbitrary proxy requests. Only reuse public HTTPS links returned by Alpha.
        if isinstance(obj, dict):
            for val in obj.values():
                self.observe(val)
        elif isinstance(obj, list):
            for val in obj:
                self.observe(val)
        elif isinstance(obj, str) and len(obj) <= 4096 and obj.startswith("https://"):
            try:
                u = urlsplit(obj)
                host = u.hostname or ""
                if (u.username is None and u.port in (None,443) and
                    re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}",host)
                    and not host.lower().endswith((".local",".internal",".localhost",".lan"))
                    and not re.search(r"[\s\\]",obj)):
                    self.links[obj] = time.monotonic() + 900
                    self.links.move_to_end(obj)
                    if len(self.links)>2048:
                        self.links.popitem(last=False)
            except ValueError:
                pass

    def rpc(self, method, params):
        # Alpha's documented stateless endpoint accepts tools/list and tools/call directly.
        if method not in ("tools/list","tools/call"):
            raise AlphaError("UNSUPPORTED")
        self.verify()
        token = self.client._token
        body = json.dumps(dict(jsonrpc="2.0",id=1,method=method,params=params),
                          ensure_ascii=False,allow_nan=False).encode()
        if len(body)>1048576:
            raise AlphaError("TOO_LARGE")
        conn = http.client.HTTPConnection("127.0.0.1",5031,timeout=155)
        try:
            conn.request("POST","/mcp",body=body,headers={
                "Content-Type":"application/json","Accept":"application/json, text/event-stream",
                "Authorization":"Bearer "+token})
            with conn.getresponse() as r:
                if r.status != 200:
                    raise AlphaError("HTTP_"+str(r.status))
                raw=r.read(MAX_BYTES+1)
        except TimeoutError:
            raise AlphaError("TIMEOUT") from None
        except (OSError,http.client.HTTPException):
            raise AlphaError("OFFLINE") from None
        finally:
            conn.close()
        if len(raw)>MAX_BYTES:
            raise AlphaError("TOO_LARGE")
        try:
            obj=json.loads(raw.decode("utf-8-sig"))
        except (ValueError,RecursionError):
            raise AlphaError("BAD_RESPONSE") from None
        if not isinstance(obj,dict) or obj.get("jsonrpc")!="2.0" or obj.get("id")!=1:
            raise AlphaError("BAD_RESPONSE")
        if obj.get("error"):
            raise AlphaError("MCP_RPC_ERROR")
        result=obj.get("result")
        if not isinstance(result,dict):
            raise AlphaError("BAD_RESPONSE")
        if result.get("isError"):
            code="TOOL_ERROR"
            try:
                msg=json.loads(result["content"][0]["text"].splitlines()[0])
                val=msg.get("code") or msg.get("error",{}).get("code")
                if isinstance(val,str) and re.fullmatch("[A-Za-z][A-Za-z0-9_.-]{1,35}",val) and token not in val:
                    code=re.sub("[.-]","_",val.upper())
            except (TypeError,ValueError,AttributeError,KeyError,IndexError):
                pass
            raise AlphaError("MCP_"+code)
        return result

    def discover(self, refresh=False):
        if not refresh and self.tools is not None and time.monotonic()<self.expires:
            return self.tools
        found, cursors, native={},set(),set()
        params={}
        for _ in range(24):
            result=self.rpc("tools/list",params)
            if not isinstance(result.get("tools"),list):
                raise AlphaError("BAD_RESPONSE")
            for row in result["tools"]:
                name = row.get("name") if isinstance(row,dict) else None
                if not isinstance(name,str) or not _NAME.fullmatch(name) or self.client._token in name:
                    continue
                if name in native:
                    found.pop(name,None)
                    continue
                native.add(name)
                if eligible(row):
                    found[name]=row
            cursor=result.get("nextCursor")
            if not cursor:
                self.tools=found
                self.native=native
                self.expires=time.monotonic()+300
                return found
            if not isinstance(cursor,str) or cursor in cursors:
                break
            cursors.add(cursor)
            params={"cursor":cursor}
        raise AlphaError("BAD_RESPONSE")

    def scope(self,row):
        props=row["inputSchema"].get("properties",{})
        return next((k for k in ACCOUNT_FIELDS if k in props),None)

    def permitted(self,row):
        if row["name"]==EXPORT:
            return self.export_enabled is True
        if row["name"] in JOBS:
            return True
        return bool(self.scope(row) or row["name"] in GLOBAL or self.single)

    def summary(self, refresh=False):
        tools=self.discover(refresh)
        names=sorted(k for k,row in tools.items() if self.permitted(row))
        native=self.native | tools.keys()
        controlled=sorted({EXPORT} & tools.keys())
        return dict(documented=len(READ),available=len(names),tools=names,
                    missing=sorted(READ-tools.keys()),unscoped=sorted(tools.keys()-set(names)-{EXPORT}),
                    nativeCount=len(native),native=sorted(native),controlled=controlled,
                    exportEnabled=self.export_enabled is True,blocked=sorted(native-tools.keys()),
                    dynamic=sorted(tools.keys()-KNOWN))

    def lookup(self,name):
        if not isinstance(name,str) or not _NAME.fullmatch(name):
            raise AlphaError("UNSUPPORTED")
        row=self.discover().get(name)
        if row is None:
            if name not in KNOWN or name in self.native:
                raise AlphaError("UNSUPPORTED")
            raise AlphaError("TOOL_UNAVAILABLE")
        return row

    def schema(self,name):
        row=self.lookup(name)
        data={k:row[k] for k in ("name","description","inputSchema","outputSchema") if k in row}
        data["autoAccount"]=self.scope(row)
        data["available"]=self.permitted(row)
        if name==EXPORT:
            data.update(controlled=True,autoDestination="destination_path",manualFields=sorted(EXPORT_INPUT))
        elif name==START:
            data["autoAccount"]="arguments"
        # Schema property names, including media fields, are part of the public API.
        def redact(obj):
            if isinstance(obj,dict):
                return {redact(k):redact(v) for k,v in obj.items()}
            if isinstance(obj,list):
                return [redact(v) for v in obj]
            if isinstance(obj,str):
                return obj.replace(self.client._token,"[redacted]")
            return obj
        return redact(data)

    def validate(self,value,key="",depth=0):
        if (depth>14 or not isinstance(key,str)
                or normalized(key) in CONTROL | {"analysisid","runid"}):
            raise AlphaError("BAD_REQUEST")
        if isinstance(value,dict):
            for k,v in value.items():
                self.validate(v,k,depth+1)
        elif isinstance(value,list):
            for entry in value:
                self.validate(entry,key,depth+1)
        elif isinstance(value,str):
            if "\x00" in value or self.client._token in value:
                raise AlphaError("BAD_REQUEST")
            if (normalized(key).endswith(("url","uri","src","domain","host","href"))
                    or (value.lower().startswith(("http:","https:","file:","//","ftp:")) and
                        normalized(key) not in ("query","keyword","text"))):
                if self.links.get(value,0)<=time.monotonic():
                    raise AlphaError("LINK_REQUIRED")

    def owned(self,registry,ident,target=None):
        item = registry.get(ident) if _short(ident,512) else None
        if not item or item[0]!=self.client._selected() or (target and item[1]!=target):
            raise AlphaError("UNKNOWN_JOB")
        registry.move_to_end(ident)
        return item[1]

    def remember(self,registry,ident,target):
        if not ident:
            return
        item=(self.client._selected(),target)
        if registry.get(ident,item)!=item:
            raise AlphaError("BAD_RESPONSE")
        registry[ident]=item
        registry.move_to_end(ident)
        if len(registry)>2048:
            registry.popitem(last=False)

    def prepare(self,name,args,nested=False):
        if nested and (not isinstance(name,str) or name in JOBS or name==EXPORT):
            raise AlphaError("UNSUPPORTED")
        row=self.lookup(name)
        if not self.permitted(row):
            raise AlphaError("EXPORT_DISABLED" if name==EXPORT else "ACCOUNT_REQUIRED")
        schema=row["inputSchema"]
        props=schema.get("properties",{})
        if not isinstance(args,dict) or args.keys()-props.keys():
            raise AlphaError("BAD_REQUEST")
        values=args.copy()
        if name in REPORTS and "analysis_id" in args:
            if set(args)!={"analysis_id"}:
                raise AlphaError("BAD_REQUEST")
            self.owned(self.analyses,args["analysis_id"],name)
            return values
        if name in (GET,CANCEL):
            if set(args)!={"run_id"}:
                raise AlphaError("BAD_REQUEST")
            self.owned(self.runs,args["run_id"])
        elif name==START:
            if args.keys()-{"tool","arguments","idempotency_key"} or not isinstance(args.get("tool"),str):
                raise AlphaError("BAD_REQUEST")
            values["arguments"]=self.prepare(args["tool"],args.get("arguments",{}),True)
            if "idempotency_key" in args:
                if not _short(args["idempotency_key"]) or self.client._token in args["idempotency_key"]:
                    raise AlphaError("BAD_REQUEST")
                # Avoid collisions with runs created by other clients or previous sessions.
                material=json.dumps([self.instance,self.client._selected(),values],sort_keys=True)
                values["idempotency_key"]=hashlib.sha256(material.encode()).hexdigest()[:32]
        elif name==EXPORT:
            self.validate(args)
            fmt=args.get("format")
            if (args.keys()-EXPORT_INPUT or not _short(args.get("conversation_id"))
                    or not isinstance(fmt,str) or fmt not in EXTENSIONS
                    or type(args.get("include_media",False)) is not bool):
                raise AlphaError("BAD_REQUEST")
            for key in TIMES & args.keys():
                v=args[key]
                if type(v) not in (int,str) or not re.fullmatch(r"[0-9]{1,13}",str(v)):
                    raise AlphaError("BAD_REQUEST")
                values[key]=str(v)
            if int(values.get("start_time_unix_ms",0))>int(values.get("end_time_unix_ms",9999999999999)):
                raise AlphaError("BAD_REQUEST")
            values["account_id"]=self.client._selected()
            if set(schema.get("required",[]))-values.keys()-{"destination_path"}:
                raise AlphaError("BAD_REQUEST")
            values["destination_path"]=str(export_destination(fmt))
        else:
            self.validate(args)
            if name not in KNOWN:
                for key,value in args.items():
                    types={"string":(str,), "integer":(int,), "number":(int,float), "boolean":(bool,)}
                    if (type(value) not in types[props[key]["type"]] or
                            isinstance(value,str) and re.search(r"(?i)://|[/\\]{2}|[A-Z]:[/\\]|^[/\\]|(?:^|[/\\])\.\.[/\\]",value)):
                        raise AlphaError("BAD_REQUEST")
            account=self.scope(row)
            if account:
                values[account]=self.client._selected()
        if set(schema.get("required",[]))-values.keys():
            raise AlphaError("BAD_REQUEST")
        return values

    def call(self,name,args):
        values=self.prepare(name,args)
        result=self.rpc("tools/call",{"name":name,"arguments":values})
        content=result.get("structuredContent")
        attachments=[]
        for part in result.get("content",[]):
            if not isinstance(part,dict):
                continue
            if part.get("type")=="image" and len(attachments)<4:
                ref=self.media.inline(part.get("data"),part.get("mimeType"))
                attachments.append(ref)
            elif part.get("type")=="text" and content is None and isinstance(part.get("text"),str):
                try:
                    content=json.loads(part["text"])
                except ValueError:
                    content={"text":part["text"]}
        if content is None and not attachments:
            raise AlphaError("BAD_RESPONSE")
        data=_clean(content,self.client._token)
        if name==EXPORT:
            path=Path(values["destination_path"])
            response={"exportRef":path.relative_to(EXPORT_ROOT).as_posix(),"format":values["format"]}
            for key in ("run_id","status"):
                value=result_field(data,key)
                if value and re.fullmatch(r"[A-Za-z0-9._-]{1,128}",value):
                    response[key]=value
            return response
        if name==START:
            ident=result_field(data,"run_id")
            if not ident:
                raise AlphaError("BAD_RESPONSE")
            self.remember(self.runs,ident,values["tool"])
        elif name in (GET,CANCEL):
            if result_field(data,"run_id") not in (None,values["run_id"]):
                raise AlphaError("BAD_RESPONSE")
        if name in REPORTS or name in (GET,START):
            target=(name if name in REPORTS else values["tool"] if name==START
                    else self.owned(self.runs,values["run_id"]))
            if target in REPORTS:
                self.remember(self.analyses,result_field(data,"analysis_id"),target)
        return {"structuredContent":data,"images":attachments} if attachments else data
