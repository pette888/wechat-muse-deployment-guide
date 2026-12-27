"""Offline tests for catalog changes, local job ownership, and opt-in exports."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from alpha_client import Alpha, AlphaError
from alpha_mcp import Catalog, READ, EXPORT, EXPORT_INPUT, START, GET, CANCEL
from test_alpha_client import TEST_KEY

CHAT="wechat.analytics.get_chat_report"
ACCOUNT="wechat.analytics.get_account_report"
READ_CHAT="wechat.chat.get_messages"
EXTRA="wechat.chat.list_recent_chats"


def row(name,props=("account","keyword"),req=(),**hints):
    return {"name":name,"annotations":hints,"inputSchema":{
        "type":"object","properties":{k:{"type":"string"} for k in props},
        "required":list(req)}}


def response(**fields):
    return {"structuredContent":fields}


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.api=Alpha(TEST_KEY)
        self.api.account="fixture"
        self.catalog=Catalog(self.api,Mock(),Mock())
        self.rows=[
            row(READ_CHAT,("account","talker"),("account","talker")),
            row(CHAT,("account","analysis_id","talker"),("account",)),
            row(ACCOUNT,("account","analysis_id","year"),("account",)),
            row(START,("tool","arguments","idempotency_key"),("tool","arguments"),readOnlyHint=True),
            row(GET,("run_id",),("run_id",),readOnlyHint=True),
            row(CANCEL,("run_id",),("run_id",),readOnlyHint=True),
            row(EXPORT,EXPORT_INPUT | {"account_id","destination_path"},
                ("conversation_id","format","destination_path","account_id"),readOnlyHint=False)]
        self.catalog.rpc=Mock(return_value={"tools":self.rows})
        self.catalog.discover()
        self.catalog.rpc.reset_mock()

    def test_catalog(self):
        self.assertEqual(len(READ),58)
        hints=dict(readOnlyHint=True,destructiveHint=False)
        unsafe=[
            row("wechat.chat.get_send_status",**hints),
            row("wechat.chat.send_text",**hints),
            row("wechat.other.get_recent",**hints),
            row("wechat.chat.get_delete_queue",**hints),
            row("wechat.chat.list_external",openWorldHint=True,**hints),
            row("wechat.chat.list_unscoped",("keyword",),**hints),
            row("wechat.chat.resolve_info",destructiveHint=True,readOnlyHint=True),
            row("wechat.chat.list_unsafe",readOnlyHint=True),
            row("wechat.chat.get_untrusted"),
            row("wechat.chat.list_new",("account","arguments"),**hints),
            row("wechat.media.get_avatar_url",readOnlyHint=False),
            row("wechat.contacts.list_contacts",destructiveHint=True)]
        for field in ("url","filePath","command","access_token","sql","tool","local_path"):
            unsafe.append(row("wechat.chat.get_extra_"+str(len(unsafe)),("account",field),**hints))
        self.catalog.rpc.side_effect=[{"tools":self.rows,"nextCursor":"p"},
                                      {"tools":unsafe+[row(EXTRA,**hints)]},
                                      response(ok=True)]
        summary=self.catalog.summary(True)
        self.assertEqual(summary["nativeCount"],len(self.rows)+len(unsafe)+1)
        self.assertEqual(summary["available"],len(self.rows))
        self.assertEqual(set(summary["blocked"]),{x["name"] for x in unsafe})
        self.assertEqual(summary["dynamic"],[EXTRA])
        self.assertNotIn(EXPORT,summary["tools"])
        self.assertIn(EXPORT,summary["controlled"])
        self.assertFalse(self.catalog.schema(EXPORT)["available"])
        for r in unsafe:
            with self.assertRaisesRegex(AlphaError,"UNSUPPORTED"):
                self.catalog.call(r["name"],{})
        for value in ({"tool":"send"},["x"],"D:/secret","../private","https://example.test/"):
            with self.assertRaises(AlphaError):
                self.catalog.call(EXTRA,{"keyword":value})
        self.assertTrue(self.catalog.call(EXTRA,{"keyword":"text"})["ok"])
        self.assertEqual(self.catalog.rpc.call_args.args[1]["arguments"]["account"],"fixture")

    def test_reports(self):
        self.catalog.rpc.side_effect=[response(data={"analysis_id":"analysis-1"}),response(done=True)]
        self.catalog.call(CHAT,{"talker":"room"})
        self.assertEqual(self.catalog.rpc.call_args.args[1]["arguments"]["account"],"fixture")
        for tool,params in [(CHAT,{"analysis_id":"no"}),(ACCOUNT,{"analysis_id":"analysis-1"}),
                            (CHAT,{"analysis_id":"analysis-1","talker":"room"})]:
            with self.assertRaises(AlphaError):
                self.catalog.call(tool,params)
        self.api.account="other"
        with self.assertRaisesRegex(AlphaError,"UNKNOWN_JOB"):
            self.catalog.call(CHAT,{"analysis_id":"analysis-1"})
        self.api.account="fixture"
        self.assertTrue(self.catalog.call(CHAT,{"analysis_id":"analysis-1"})["done"])
        self.assertEqual(self.catalog.rpc.call_args.args[1]["arguments"],{"analysis_id":"analysis-1"})

    def test_background(self):
        args=dict(tool=READ_CHAT,arguments={"talker":"room"},idempotency_key="once")
        self.catalog.rpc.side_effect=[response(data={"run_id":"own"}),response(run_id="own"),
                                     AlphaError("TIMEOUT"),response(run_id="unrelated"),
                                     response(run_id="own",state="running"),response(status="ok")]
        self.catalog.call(START,args)
        params=self.catalog.rpc.call_args.args[1]["arguments"]
        self.assertEqual(params["arguments"],{"talker":"room","account":"fixture"})
        self.assertNotIn("account",params)
        self.assertNotIn("account",args["arguments"])
        self.assertNotEqual(params["idempotency_key"],"once")
        self.catalog.call(START,args)
        self.assertEqual(self.catalog.rpc.call_args.args[1]["arguments"],params)
        for code in ("TIMEOUT","BAD_RESPONSE"):
            with self.assertRaisesRegex(AlphaError,code):
                self.catalog.call(GET,{"run_id":"own"})
        self.assertEqual(self.catalog.call(GET,{"run_id":"own"})["state"],"running")
        self.api.account="another"
        with self.assertRaisesRegex(AlphaError,"UNKNOWN_JOB"):
            self.catalog.call(CANCEL,{"run_id":"own"})
        self.api.account="fixture"
        self.assertEqual(self.catalog.call(CANCEL,{"run_id":"own"})["status"],"ok")
        self.assertEqual(self.catalog.rpc.call_count,6)

    def test_no_nested_control(self):
        self.catalog.export_enabled=True
        for tool,kwargs in [(START,{}),(GET,{}),(CANCEL,{}),(EXPORT,{}),("wechat.chat.send_text",{}),
                            (READ_CHAT,{}),(READ_CHAT,{"talker":"x","account":"other"}),
                            (READ_CHAT,{"talker":{"account_id":"wrong"}}),
                            (CHAT,{"analysis_id":"another"})]:
            with self.assertRaises(AlphaError):
                self.catalog.call(START,{"tool":tool,"arguments":kwargs})
        for name in (GET,CANCEL):
            with self.assertRaisesRegex(AlphaError,"UNKNOWN_JOB"):
                self.catalog.call(name,{"run_id":"not-ours"})
        self.catalog.rpc.assert_not_called()

    def test_export(self):
        args=dict(conversation_id="room@chatroom",format="markdown",include_media=True,
                  start_time_unix_ms=1,end_time_unix_ms="100")
        with self.assertRaisesRegex(AlphaError,"EXPORT_DISABLED"):
            self.catalog.call(EXPORT,args)
        self.catalog.export_enabled=True
        self.assertIn(EXPORT,self.catalog.summary()["tools"])
        with TemporaryDirectory() as tmp, patch("alpha_mcp.EXPORT_ROOT",Path(tmp)/"exports"):
            base=Path(tmp)/"exports"
            for invalid in (dict(destination_path="other"),dict(account_id="a"),
                            dict(format="../md"),dict(include_media=1),
                            dict(start_time_unix_ms="101"),dict(end_time_unix_ms=-1),
                            dict(outputDir="."),dict(format=[])):
                with self.assertRaises(AlphaError):
                    self.catalog.call(EXPORT,{**args,**invalid})
            self.assertFalse(base.exists())
            self.catalog.rpc.assert_not_called()
            self.catalog.rpc.return_value=response(run_id="export-1",status="queued",private=str(base))
            result=self.catalog.call(EXPORT,args)
            self.assertNotIn(str(base),str(result))
            values=self.catalog.rpc.call_args.args[1]["arguments"]
            self.assertEqual(values["account_id"],"fixture")
            self.assertEqual(values["start_time_unix_ms"],"1")
            path=Path(values["destination_path"])
            self.assertEqual(path,base / result["exportRef"])
            self.assertEqual(path.parent.parent,base)
            self.assertEqual(path.name,"chat.md")
            self.assertTrue(path.parent.is_dir())
            self.assertNotEqual(result,self.catalog.call(EXPORT,args))
            with self.assertRaisesRegex(AlphaError,"UNKNOWN_JOB"):
                self.catalog.call(GET,{"run_id":"export-1"})

    def test_export_location_and_collision(self):
        self.catalog.export_enabled=True
        with TemporaryDirectory() as tmp, patch("alpha_mcp.EXPORT_ROOT",Path(tmp)/"exports"):
            args=dict(conversation_id="room",format="json")
            with patch("alpha_mcp.plain",return_value=False):
                with self.assertRaisesRegex(AlphaError,"EXPORT_LOCATION"):
                    self.catalog.call(EXPORT,args)
            (Path(tmp)/"exports"/"same").mkdir(parents=True)
            with patch("alpha_mcp.secrets.token_hex",return_value="same"):
                with self.assertRaisesRegex(AlphaError,"EXPORT_LOCATION"):
                    self.catalog.call(EXPORT,args)
            self.catalog.rpc.assert_not_called()


if __name__=="__main__":
    unittest.main()
