import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock
from alpha_mcp import Catalog, READ
from alpha_client import Alpha, AlphaError, HTTP_OPS
from test_alpha_client import TEST_KEY, Response
from live import Service, Digest
from pages import Pages

def table(name,props=("account","username"),required=()):
    return {"name":name,"inputSchema":{"type":"object","properties":
        {k:{"type":"string"} for k in props},"required":list(required)}}

def reply(result):
    return Response(json.dumps(dict(jsonrpc="2.0",id=1,result=result)).encode())

class VersionThree(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.api=Alpha(TEST_KEY)
        self.api.account="selected"
        self.s=Service(self.api,Digest(self.root/"d.db"),self.root,Mock(),Mock())
        self.s.started-=2
        self.addCleanup(self.s.media.close)
        self.catalog=self.s.catalog
        mock=patch("http.client.HTTPConnection")
        self.factory=mock.start()
        self.addCleanup(mock.stop)
        self.conn=self.factory.return_value
        self.count=0

    def ask(self,op,**args):
        self.count+=1
        rid="a"+str(self.count)
        name=self.root/("request-"+rid+".json")
        name.write_text(json.dumps({"type":op,"id":rid,**args},ensure_ascii=False),encoding="utf-8-sig")
        name.with_suffix(".ready").touch()
        self.s.scan()
        return json.loads((self.root/("result-"+rid+".json")).read_text(encoding="utf-8"))

    def test_catalog_matches_published_groups(self):
        self.assertEqual(len(READ),58)
        self.assertEqual(len(HTTP_OPS),13)
        self.assertFalse(any("send" in n.split(".")[-1] and "senders" not in n for n in READ))
        tools=[table(name) for name in sorted(READ)]
        self.conn.getresponse.side_effect=[
            reply({"tools":tools[:30],"nextCursor":"second"}),
            reply({"tools":tools[30:]+[table("wechat.chat.send_text"),table("new.plugin")]}),
            *[reply({"structuredContent":{"name":row["name"]}}) for row in tools]]
        summary=self.ask("tools")["data"]
        self.assertEqual(summary["available"],58)
        for row in tools:
            name=row["name"]
            result=self.ask("mcp",name=name,arguments={"username":"fixture"})
            self.assertEqual(result["data"]["name"],name)
            args,kw=self.conn.request.call_args
            self.assertEqual(args,("POST","/mcp"))
            self.factory.assert_called_with("127.0.0.1",5031,timeout=155)
            doc=json.loads(kw["body"])
            self.assertEqual(doc["params"],dict(name=name,arguments={"username":"fixture","account":"selected"}))
            self.assertNotIn(TEST_KEY,str(doc))
        self.assertEqual(self.conn.request.call_count,60)
        self.assertEqual(self.s.verify.call_count,60)

    def test_no_write_or_override(self):
        n="wechat.chat.get_messages"
        self.catalog.tools={n:table(n,("account","username","nested"))}
        self.catalog.expires=float("inf")
        for name in ["wechat.chat.send_text","wechat.chat.get_send_status","bad","tools/call"]:
            self.assertEqual(self.ask("mcp",name=name)["error"],"UNSUPPORTED")
        for args in [{"account":"x"},{"nested":[{"account_id":"a"}]},{"outputDir":"x"},
                     {"unknown":"a"},{"nested":{"token":"x"}}]:
            self.assertFalse(self.ask("mcp",name=n,arguments=args)["ok"])
        self.assertFalse(self.ask("mcp",name=n,method="anything")["ok"])
        self.assertEqual(self.ask("history",talker="group")["error"],"SYNC_DISABLED")
        self.factory.assert_not_called()

    def test_missing_schema_multiaccount(self):
        name="wechat.biz.get_messages"
        self.conn.getresponse.return_value=reply({"tools":[table(name,("username",))]})
        self.assertIn(name,self.ask("tools")["data"]["unscoped"])
        self.assertFalse(self.ask("schema",name=name)["data"]["available"])
        self.assertEqual(self.ask("mcp",name=name)["error"],"ACCOUNT_REQUIRED")
        self.assertEqual(self.ask("mcp",name="wechat.biz.get_pay_records")["error"],"TOOL_UNAVAILABLE")
        self.assertEqual(self.conn.request.call_count,1)

    def test_media_and_secrets(self):
        name="wechat.media.get_chat_image_url"
        self.conn.getresponse.side_effect=[
            reply({"tools":[table(name)]}),
            reply({"structuredContent":{"description":"picture","local_path":"secret path",
                "url":"/api/v1/media/image72?access_token=hello","aesKey":"bad-secret","remark":TEST_KEY},
                "content":[{"type":"image","mimeType":"image/png","data":"YWJj"}]})]
        data=self.ask("mcp",name=name)["data"]
        for secret in ("secret path",TEST_KEY,"hello","image72","bad-secret"):
            self.assertNotIn(secret,str(data))
        self.assertTrue(data["structuredContent"]["url"].startswith("alpha-media:"))
        asset=self.ask("media",ref=data["images"][0])["data"]
        self.assertEqual(base64.b64decode(asset["base64"]),b"abc")

    def test_large_json_roundtrip(self):
        text="测试🙂"*45000
        self.conn.getresponse.return_value=Response(json.dumps({"items":[text]}).encode())
        page=self.ask("messages",talker="t",chunked=True)["data"]
        self.assertEqual(page["encoding"],"json-part")
        parts=[page["text"]]
        while page["hasMore"]:
            page=self.ask("chunk",ref=page["ref"],offset=page["nextOffset"])["data"]
            parts.append(page["text"])
        self.assertEqual(json.loads("".join(parts)),{"items":[text]})
        with patch("pages.time.monotonic",return_value=1e20):
            self.assertEqual(self.ask("chunk",ref=page["ref"])["error"],"PAGE_EXPIRED")

    def test_errors(self):
        name="wechat.favorites.list_items"
        self.conn.getresponse.side_effect=[reply({"tools":[table(name)]}),
            reply({"isError":True,"content":[{"text":json.dumps({"code":"BAD_FILTER","secret":TEST_KEY})}]}),
            Response(b"bad json")]
        self.assertEqual(self.ask("mcp",name=name)["error"],"MCP_BAD_FILTER")
        self.assertEqual(self.ask("mcp",name=name)["error"],"BAD_RESPONSE")
        self.assertNotIn(TEST_KEY,str(self.ask("ping")))

    def test_proxy_not_arbitrary(self):
        name="wechat.media.get_proxy_image_url"
        self.conn.getresponse.side_effect=[reply({"tools":[table(name,("url","account"),("url",))]}),
            reply({"structuredContent":{"url":"/api/v1/media/fake"}})]
        for url in ("http://localhost/abc","https://127.0.0.1/x","https://example.org/a"):
            self.assertEqual(self.ask("mcp",name=name,arguments={"url":url})["error"],"LINK_REQUIRED")
        self.catalog.observe({"url":"https://example.org/a"})
        self.assertTrue(self.ask("mcp",name=name,arguments={"url":"https://example.org/a"})["ok"])

    def test_history_reads(self):
        h=self.s.history=Mock()
        h.status.return_value={"state":"done","pages":3,"sessions":1,"errors":0}
        h.read.return_value={"data":{"items":["data"]},"hasMore":False}
        self.assertEqual(self.ask("ping")["data"]["history"]["pages"],3)
        self.assertTrue(self.ask("history",talker="room",offset=1)["ok"])
        h.read.assert_called_once_with({"talker":"room","offset":1})
