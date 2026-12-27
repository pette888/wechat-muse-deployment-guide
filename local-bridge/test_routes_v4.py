"""V3 transport integration, V4 labels and privilege boundaries. All data synthetic."""
import json
import unittest
from unittest.mock import Mock, patch
from test_v3 import VersionThree as _Harness
from test_catalog_v4 import row, response, ACCOUNT
from test_alpha_client import Response, TEST_KEY
from alpha_client import AlphaError, stream_code
from alpha_mcp import EXPORT, EXPORT_INPUT, READ
from routing import ANNUAL

class Routes(unittest.TestCase):
    ask=_Harness.ask

    def setUp(self):
        from test_v3 import VersionThree
        VersionThree.setUp(self)
        self.rows=[row(ACCOUNT,("account","year","report","analysis_id")),
            row(EXPORT,EXPORT_INPUT|{"account_id","destination_path"},readOnlyHint=False)]
        self.catalog.rpc=Mock(return_value={"tools":self.rows})

    def test_protocol(self):
        status=self.ask("ping")["data"]
        self.assertEqual((status["version"],status["bridgeVersion"]),(3,4))
        self.assertFalse(status["exportEnabled"])
        caps=self.ask("capabilities")["data"]
        summary=self.ask("tools")["data"]
        self.assertEqual(summary["nativeCount"],2)
        self.assertEqual(summary["available"],1)
        self.assertEqual(caps["controlled"],[EXPORT])
        self.assertNotIn(EXPORT,caps["mcp"])
        self.assertEqual(set(caps["extensions"])|set(caps["unavailable"]),READ)
        self.assertFalse(set(caps["extensions"])&set(caps["native"]))
        self.assertEqual(self.ask("schema",name=EXPORT)["data"]["bridgeSource"],"controlled")
        self.assertFalse(self.ask("exports-on")["ok"])
        self.assertEqual(self.ask("mcp",name=EXPORT)["error"],"EXPORT_DISABLED")
        self.s.set_export(True)
        self.assertIn(EXPORT,self.ask("capabilities")["data"]["mcp"])
        self.s.set_export(False)
        self.assertNotIn(EXPORT,self.ask("tools")["data"]["availableNames"])
        self.assertEqual(self.catalog.rpc.call_count,1)

    def test_preexisting_export_rejected(self):
        src=self.root/"request-before.json"
        src.write_text(json.dumps({"id":"before","type":"mcp","name":EXPORT}),encoding="utf-8")
        src.with_suffix(".ready").touch()
        with patch("live.time.time",return_value=self.s.started+20):
            self.s.set_export(True)
        self.s.scan()
        self.assertEqual(json.loads((self.root/"result-before.json").read_text())["error"],"EXPORT_DISABLED")
        self.catalog.rpc.assert_not_called()

    def test_router_prefers_native_and_never_masks_failure(self):
        name="wechat.mobile.get_overview"
        self.assertEqual(self.ask("schema",name=name)["data"]["bridgeSource"],"extension")
        self.api.query=Mock(return_value={"sessions":[{"unreadCount":2}]})
        data=self.ask("mcp",name=name)["data"]
        self.assertEqual(data["unreadKnown"],2)
        self.rows.append(row(name))
        self.ask("tools",refresh=True)
        self.assertEqual(self.ask("schema",name=name)["data"]["bridgeSource"],"native")
        self.catalog.rpc.side_effect=AlphaError("HTTP_503")
        self.assertEqual(self.ask("mcp",name=name)["error"],"HTTP_503")
        self.api.query.assert_called_once()

    def test_annual(self):
        self.ask("tools")
        self.catalog.rpc.return_value=response(analysis_id="owned")
        self.assertTrue(self.ask("mcp",name=ANNUAL,arguments={"year":2025})["ok"])
        self.assertEqual(self.catalog.rpc.call_args.args[1]["arguments"],
                         dict(account="selected",report="annual",year=2025))
        self.assertTrue(self.ask("mcp",name=ANNUAL,arguments={"analysis_id":"owned"})["ok"])
        self.assertEqual(self.ask("mcp",name=ANNUAL,arguments={"analysis_id":"other"})["error"],"UNKNOWN_JOB")

    def test_foreground_released_on_error(self):
        self.s.history=Mock()
        self.s.history.read.side_effect=AlphaError("HISTORY_NOT_FOUND")
        self.assertFalse(self.ask("history",talker="x")["ok"])
        self.s.history.foreground.set.assert_called_once()
        self.s.history.foreground.clear.assert_called_once()

    def test_sanitized_stream(self):
        self.assertEqual(stream_code({"code":"server_private"},"FALLBACK"),"FALLBACK")
        for obj,code in [({"error":{"code":"SERVER_BUSY"}},"HTTP_503_SERVER_BUSY"),
                         ({"message":TEST_KEY},"HTTP_503")]:
            r=Response(json.dumps(obj).encode())
            r.status=503
            self.conn.getresponse.return_value=r
            with self.assertRaises(AlphaError) as e:
                list(self.api.stream(self.s.stop))
            self.assertEqual(str(e.exception),code)

del _Harness
