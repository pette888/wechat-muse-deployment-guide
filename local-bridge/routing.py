"""Route each name to exactly one source. Never retry failed native calls as another tool."""
from alpha_client import AlphaError
from alpha_mcp import READ
from extensions import Extensions

ANNUAL="wechat.analytics.get_wrapped_annual"
REPORT="wechat.analytics.get_account_report"
CORE={"wechat.core.list_tools","wechat.core.get_status"}
EXPORT="alpha.exports.start"

class Router:
    def __init__(self,service):
        self.service=service
        self.catalog=service.catalog
        self.extensions=Extensions(service.client,service.verify)
        self.summary=None

    def refresh(self,force=False):
        raw=self.catalog.summary(force)
        all_names=set(raw["native"])
        permitted=set(raw["tools"])
        fallback=(set(self.extensions.names())|CORE)-all_names
        if REPORT in permitted and ANNUAL not in all_names:
            fallback.add(ANNUAL)
        # Extensions are optional replacements, never counted as native.
        missing=READ-permitted-fallback
        self.summary=dict(raw,extensions=sorted(fallback),extensionCount=len(fallback),
                          unavailable=sorted(missing),availableNames=sorted(permitted|fallback),
                          nativeEnabled=len(permitted),legacyMatched=len(READ&permitted),
                          exportEnabled=self.catalog.export_enabled)
        return self.summary

    def source(self,name):
        if not isinstance(name,str):
            raise AlphaError("BAD_REQUEST")
        if name in self.refresh()["extensions"]:
            return "extension"
        return "controlled" if name==EXPORT else "native"

    def schema(self,name):
        source=self.source(name)
        if source!="extension":
            return dict(self.catalog.schema(name),bridgeSource=source)
        if name in CORE or name==ANNUAL:
            if name==ANNUAL:
                props={"year":{"type":"integer"},"analysis_id":{"type":"string"}}
                desc="年度报告来自新版账号统计。首次给 year，轮询时只给 analysis_id。"
            elif name.endswith("list_tools"):
                props={"package":{"type":"string"}}
                desc="列出桥接服务支持的查询和来源，可按包名筛选。"
            else:
                props={}
                desc="读取本机桥状态与订阅、同步进度。"
            obj=dict(name=name,description=desc,inputSchema=dict(type="object",properties=props,
                    additionalProperties=False))
        else:
            obj=self.extensions.schema(name)
        return dict(obj,bridgeSource="extension",available=True)

    def call(self,name,args):
        if not isinstance(args,dict):
            raise AlphaError("BAD_REQUEST")
        if self.source(name)!="extension":
            return self.catalog.call(name,args)
        if name in CORE or name==ANNUAL:
            if args.keys()-self.schema(name)["inputSchema"]["properties"].keys():
                raise AlphaError("BAD_REQUEST")
            if name==ANNUAL:
                if set(args)=={"year"} and type(args["year"]) is int:
                    params={"report":"annual","year":args["year"]}
                elif set(args)=={"analysis_id"}:
                    params=args
                else:
                    raise AlphaError("BAD_REQUEST")
                return dict(source="report_extension",data=self.catalog.call(REPORT,params))
            if name.endswith("get_status"):
                return dict(source="bridge",data=self.service.status())
            package=args.get("package","")
            if not isinstance(package,str):
                raise AlphaError("BAD_REQUEST")
            names=self.summary["availableNames"]
            return dict(source="bridge",tools=[{"name":n,"source":("extension" if n in self.summary["extensions"] else "native")}
                for n in names if n!=EXPORT and (not package or n.startswith(package+"."))])
        return self.extensions.call(name,args)
