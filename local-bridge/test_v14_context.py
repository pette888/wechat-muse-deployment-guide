"""Synthetic V5 wire calls and local reviewed context. No live client or gateway."""
from datetime import datetime
import json
import os
import unittest
from unittest.mock import Mock, patch

from alpha_client import AlphaError
from digest import Digest
from live import Service
from test_v13 import ROOM, NOW, event
import test_v14_pipeline as pipeline

NAME = "wechat.chat.get_message_around"


class ReviewContext(unittest.TestCase):
    def setUp(self):
        self.f = f = pipeline.TestPrivacyWorker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.model.side_effect = lambda text:text.split("，密码")[0]
        self.refs = [f.queue(i,room,text+"，密码是654321") for i,(room,text) in enumerate((
            (ROOM,"先定时间"),(ROOM,"明早去1203"),(ROOM,"时间改到下午"),("other","别的会话")),1)]
        for _ in self.refs:
            self.assertTrue(f.p.step())
        f.finish(f.ask(f.wake()),self.refs[1])
        self.verify = Mock(return_value=True)
        self.s = Service(f.client,f.tray,f.root,verify=self.verify,send=Mock())
        self.addCleanup(self.s.media.close)
        self.s.catalog.rpc = Mock(side_effect=AssertionError("unexpected Alpha call"))
        alert = self.s.answer("alerts",dict(id="alerts",type="alerts"))["items"][0]
        self.args = dict(username=alert["talker"],anchor_id=alert["rawid"])
        self.assertEqual(self.args,dict(username="r1",anchor_id=self.refs[1]))
        f.client.calls.clear()

    def call(self,**changes):
        return self.s.answer("case",dict(id="case",type="mcp",name=NAME,
                             arguments=dict(self.args,**changes),chunked=True))

    def wire(self,rid,**changes):
        root = self.f.root
        doc = dict(id=rid,type="mcp",name=NAME,arguments=dict(self.args,**changes))
        request = root/("request-"+rid+".json")
        request.write_text(json.dumps(doc),encoding="utf-8-sig")
        marker = root/("request-"+rid+".ready")
        marker.write_text("1")
        for path in (request,marker):
            os.utime(path,(NOW,NOW))
        self.assertTrue(self.s.handle(marker))
        self.assertFalse(self.s.handle(marker))
        return json.loads((root/("result-"+rid+".json")).read_text(encoding="utf8"))

    def test_v5_wire_only_same_verified_room_no_ledger_change(self):
        state,ledger = self.f.db.load(),self.f.ledger.load()
        Digest(self.f.path).ingest(event(80,content="未审历史"))
        result = self.wire("context",before=0,after=1,media=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["run"],self.s.run_id)
        data = result["data"]
        self.assertTrue(data["found"] and data["partial"])
        self.assertEqual(data["source"],"review")
        self.assertEqual([i["rawid"] for i in data["items"]],self.refs[1:3])
        self.assertEqual([i["text"] for i in data["items"]],["明早去1203","时间改到下午"])
        for hidden in (ROOM,"654321","未审历史","别的会话","真实姓名","群原名","~"):
            self.assertNotIn(hidden,str(result))
        self.assertEqual(self.verify.call_count,2)
        self.assertEqual(self.f.db.load(),state)
        self.assertEqual(self.f.ledger.load(),ledger)
        self.assertFalse(self.f.client.calls)
        self.s.catalog.rpc.assert_not_called()

    def test_reject_wrong_alias_missing_ref_and_invalid_arguments(self):
        for i,changes in enumerate((dict(username="r2"),dict(anchor_id=self.refs[3]),
                dict(anchor_id="f"*32),dict(before=True),dict(after=-1),dict(after=51),
                dict(media=True),dict(account_id="other"),dict(verified=True),dict(before=11),
                dict(limit=201),dict(session_id="r2"),dict(start_time=NOW,end_time=NOW-1))):
            with self.subTest(changes=changes):
                result = self.wire("bad-"+str(i),**changes)
                self.assertFalse(result["ok"])
                self.assertNotIn("data",result)
                self.assertIn(result["error"],("REVIEW_UNAVAILABLE","BAD_REQUEST"))
        self.s.catalog.rpc.assert_not_called()
        self.assertFalse(self.f.client.calls)

    def test_v5_extension_window_fields_and_date(self):
        result = self.call(start_time=NOW-600,end_time=NOW+600,limit=100,offset=0,before=3,after=3)
        self.assertEqual([i["rawid"] for i in result["items"]],self.refs[:3])
        day = datetime.fromtimestamp(NOW).date().isoformat()
        self.assertEqual(len(self.call(date=day,before=0,after=0)["items"]),1)
        with self.assertRaises(AlphaError):
            self.call(start_time=NOW+1)
        with self.assertRaises(AlphaError):
            self.call(date="2020-01-02")
        self.s.catalog.rpc.assert_not_called()

    def test_v5_extension_alternate_username_fields_never_hit_alpha(self):
        alias = self.args.pop("username")
        for field in ("session_id","conversation_id"):
            self.assertEqual(self.call(**{field:alias})["source"],"review")
        self.s.catalog.rpc.assert_not_called()

    def test_real_username_and_preupgrade_identifier_use_native_mcp(self):
        self.f.client._selected = Mock(return_value=self.f.client.account)
        fields = {name:dict(type="string") for name in ("account_id","username","anchor_id")}
        schema = dict(type="object",properties=fields,required=list(fields))
        self.s.catalog.rpc = Mock(side_effect=[
            dict(tools=[dict(name=NAME,inputSchema=schema)]),
            dict(structuredContent=dict(messages=[dict(id="local1",text="旧版历史")]))])
        result = self.call(username=ROOM,anchor_id="local1")
        self.assertEqual(result["messages"][0]["text"],"旧版历史")
        self.s.catalog.rpc.assert_called_with("tools/call",dict(name=NAME,
            arguments=dict(username=ROOM,anchor_id="local1",account_id=self.f.client.account)))

    def test_real_username_and_local_id_use_normal_v5_extension(self):
        self.s.catalog.rpc = Mock(return_value={"tools":[]})
        out = self.call(username=ROOM,anchor_id="local2",before=0,after=0,limit=100,
                        start_time=NOW-600,end_time=NOW+600)
        self.assertEqual(out["source"],"http_extension")
        self.assertEqual([i["id"] for i in out["items"]],["local2"])
        self.assertEqual(self.f.client.calls[0][1]["talker"],ROOM)

    def test_legacy_store_never_uses_anonymous_path(self):
        self.f.tray.verified_only = False
        with patch.object(self.s.router,"call",return_value=dict(found=False,items=[])) as native:
            self.assertFalse(self.call()["found"])
            native.assert_called_once_with(NAME,self.args)

    def test_legacy_numeric_message_id_does_not_resolve_as_local_ref(self):
        with patch.object(self.s.router,"call",return_value=dict(found=False,items=[])) as native:
            self.assertFalse(self.call(username=ROOM,anchor_id="1234567890123456789")["found"])
            native.assert_called_once_with(NAME,dict(username=ROOM,anchor_id="1234567890123456789"))

    def test_inflight_tampered_note_is_not_published(self):
        f = self.f
        original = f.view.read
        def changing():
            if f.view.read.call_count==2:
                with f.tray._db() as db:
                    db.execute("UPDATE notes SET text='已变更' WHERE rawid=?",(Digest._review_id(ROOM,"1"),))
            return original()
        with patch.object(f.view,"read",side_effect=changing),self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_inflight_owner_check_detects_account_switch(self):
        def owner():
            if self.verify.call_count==2:
                self.f.client.account = "different"
            return True
        self.verify.side_effect = owner
        with self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_revoke_neighbor_then_anchor_no_plaintext_fallback(self):
        self.f.tray.ingest(event(1,event="message.revoke"))
        self.assertEqual([r["rawid"] for r in self.call()["items"]],self.refs[1:3])
        self.f.d.ingest(event(2,event="message.revoke"))
        with self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_changed_excerpt_cannot_supply_context(self):
        for i in (1,2):
            with self.f.tray._db() as db:
                db.execute("UPDATE notes SET text='未核实内容' WHERE rawid=?",
                           (Digest._review_id(ROOM,str(i)),))
            if i==1:
                self.assertEqual([r["rawid"] for r in self.call()["items"]],self.refs[1:3])
            else:
                with self.assertRaises(AlphaError):
                    self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_unreviewed_redacted_unresolved_and_changed_permission(self):
        f = self.f
        for changes in (dict(reviewed=False),dict(redacted=True),dict(unresolved=True)):
            with patch.dict(f.db.value["rows"][self.refs[1]],changes),self.assertRaises(AlphaError):
                self.call()
        with patch.dict(f.config,since=NOW+1),self.assertRaises(AlphaError):
            self.call()
        with patch.object(f.view,"read",side_effect=AlphaError("REVIEW_UNAVAILABLE")),self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_reject_inflight_state_and_policy_change(self):
        f = self.f
        for after in ((dict(f.config,since=NOW+1),f.db.load()),
                      (f.config,dict(f.db.load(),seq=99)),(f.config,dict(f.db.load(),rows={})),
                      (f.config,dict(f.db.load(),binding="changed"))):
            with patch.object(f.view,"read",side_effect=[(f.config,f.db.load()),after]),self.assertRaises(AlphaError):
                self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_inflight_tray_revoke_before_journal_catches_up(self):
        f = self.f
        original = f.view.read
        def changing():
            if f.view.read.call_count==2:
                f.tray.ingest(event(2,event="message.revoke"))
            return original()
        with patch.object(f.view,"read",side_effect=changing),self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_account_change_or_negative_owner_check_cannot_return_context(self):
        with patch.object(self.f.client,"account","different"),self.assertRaises(AlphaError):
            self.call()
        for results in ([False],[True,False]):
            self.verify.side_effect = results
            with self.assertRaises(AlphaError):
                self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_journal_reopens_candidate_while_correction_pending(self):
        self.f.queue(5,text="已取消")
        with self.assertRaises(AlphaError):
            self.call()
        self.s.catalog.rpc.assert_not_called()

    def test_extension_uses_explicit_page_before_selecting_anchor(self):
        self.assertEqual([i["rawid"] for i in self.call(offset=1,limit=2)["items"]],self.refs[:2])
        with self.assertRaises(AlphaError):
            self.call(limit=1)
        self.s.catalog.rpc.assert_not_called()
