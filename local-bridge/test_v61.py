"""Synthetic V6.1 regression tests. No device, network, browser or personal data."""
import asyncio
import json
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock,AsyncMock,patch
from test_release6 import Memory
from release_policy import Desk,DAY,CN,key
from release_review import report,attach
from release_runtime import deliver
from release_source import Source,Tools
from release_events import evaluate_side

class Void:
    def load(self):
        return None
    def save(self,s):
        pass

def stamp(day=5,hour=10,minute=0):
    return int(datetime(2026,1,day,hour,minute,tzinfo=CN).timestamp())

class Scenarios(TestCase):
    def setUp(self):
        self.now=stamp()
        self.store=Memory()
        self.rooms={"fake-room-A":"priority","fake-room-B":"normal"}
        self.options={"details":True,"rotation":True}
        self.d=self.open()
        self.client=Mock(account="test")
        self.s=Source(self.d,self.client,lambda:True,recover=True)
        self.s.live=True
        self.tools=Tools(self.s)
        self.tools.online.set()
        self.n=0

    def open(self):
        return Desk("test",self.rooms,"bot",self.store,lambda:self.now,options=self.options)

    def add(self,text="紧急通知",room=0,raw=None,revoke=False):
        self.now+=1
        self.n+=1
        return self.d.ingest(dict(content=text,sessionId=list(self.rooms)[room],
            rawid=raw or self.n,accountId="test",timestamp=self.now,
            event="message.revoke" if revoke else "message.new"))

    def post(self,ack=None,allowed=lambda:True):
        fn=AsyncMock(return_value=ack if ack is not None else
                     dict(ok=True,status=202,response=dict(message_id="test-ack")))
        asyncio.run(deliver(Mock(send_chat=fn),self.d,"fixture-side",allowed))
        return fn

    def test_correspondence(self):
        self.add("明天下午三点开组会")
        self.add("周五五点前提交报告",1)
        a,b=self.d.items()
        self.assertEqual((a["topic"],a["room"],a["due"]),("seminar","r1",stamp(6,15)))
        self.assertEqual((b["topic"],b["room"],b["due"]),("report","r2",None))
        self.assertNotEqual(a["ref"],b["ref"])
        self.assertEqual(self.open().items(),[a,b])

    def test_secret_and_url(self):
        self.add("【紧急】请今晚23:59前提交作业 https://example.invalid/private?token=no")
        self.add("会议密码 123456 不应入库")
        self.add("验证码 123456")
        self.assertEqual(len(self.d.items()),1)
        self.assertEqual(self.d.items()[0]["due"],stamp(5,23,59))
        self.now+=65
        body=self.post().await_args.args[0]
        for secret in ("https","private","123456","fake-room","请今晚","验证码","token=no"):
            self.assertNotIn(secret,body+json.dumps(self.store.value,ensure_ascii=False))
        self.assertTrue(self.d.snapshot("daily")["partial"])

    def test_actions_and_time(self):
        for text in ("会议没取消","会议并未取消","组会没有取消"):
            self.add(text)
            self.assertEqual(self.d.items()[-1]["action"],"new")
        self.add("明天不用开会了")
        self.add("如果改到周五可以吗")
        self.add("作业已经提交了，不用再提醒")
        self.add("下周三下午三点半开组会")
        self.assertEqual([v["action"] for v in self.d.items()][-4:],["cancel","ask","done","new"])
        self.assertEqual(self.d.items()[-1]["due"],stamp(14,15,30))

    def test_mixed_clause(self):
        self.add("今晚交报告；明天的会议取消")
        a,b=self.d.items()
        self.assertIn("deadline",a["tags"])
        self.assertEqual(b["action"],"cancel")
        self.assertNotIn("previous",b)

    def test_chain_and_revoke(self):
        self.add("周五交报告")
        self.add("改到周六")
        self.add("改到周日")
        a,b,c=self.open().items()
        self.assertEqual(b["previous"],a["ref"])
        self.assertEqual(c["previous"],b["ref"])
        self.assertEqual(self.d.snapshot("daily")["possible_changes"][-1]["previous"],["周六"])
        self.add(raw=2,revoke=True)
        self.assertEqual(self.d.items()[-1]["previous"],a["ref"])

    def test_ambiguous(self):
        self.add("今晚开会")
        self.add("还要提交论文")
        self.add("改到明天")
        self.add("改到明天",1)
        for e in self.d.items()[-2:]:
            self.assertNotIn("previous",e)
            self.assertEqual(e["state"],"review")

    def test_quiet_feedback(self):
        self.add()
        ref=self.d.items()[0]["ref"]
        self.d.review(ref,"done")
        self.now+=60
        self.assertIsNone(self.open().take())
        self.d.review(ref,"snooze")
        self.now+=3500
        self.assertIsNone(self.d.take())
        self.now+=200
        self.assertEqual(self.d.take()["kind"],"fast")

    def test_stale_fast(self):
        self.add()
        self.now+=4*DAY
        self.assertIsNone(self.d.take())
        self.assertNotIn("紧急通知",str(self.d.state))

    def test_pause_blocks_history_and_stats(self):
        self.add()
        self.options["paused_rooms"]=["r1"]
        self.s.desk=self.d=self.open()
        self.assertFalse(self.add())
        self.assertEqual(self.d.snapshot("recent")["events"],0)
        self.assertEqual(self.d.items(),[])
        with self.assertRaises(ValueError):
            self.s.page("fake-room-A",0,self.now)
        self.client.query.assert_not_called()

    def test_group_pressure(self):
        self.store=Void()
        self.d=self.open()
        for _ in range(4096):
            self.add("聊天")
        self.assertTrue(self.add())
        self.assertEqual(self.d.snapshot("alerts")["events"],1)
        self.assertEqual(len(self.d.state["rows"]),4096)
        self.assertTrue(self.d.snapshot("daily")["partial"])
        self.now+=8*DAY
        self.d.prune()
        self.assertFalse(self.d.snapshot("daily")["partial"])

    def test_explicit_truncation(self):
        for n in range(10):
            self.add("明天开会")
        result=self.d.snapshot("daily")
        self.assertTrue(result["partial"])
        self.assertEqual(result["omitted_times"],4)
        self.assertEqual(len(report(self.d)["items"]),10)

    def test_no_send_releases(self):
        for _ in range(10):
            self.add()
        self.now+=90
        self.post(allowed=iter([True,False]).__next__).assert_not_awaited()
        self.assertEqual(self.d.state["sent"],{})
        self.assertEqual(self.d.state["unknown"],0)
        self.assertEqual(self.open().take()["events"],10)

    def test_recover_reservation(self):
        self.add()
        self.now+=60
        self.d.take(reserve=True)
        self.assertEqual(self.open().take()["events"],1)

    def test_empty_ack_requires_review(self):
        self.add()
        self.now+=60
        self.post(dict(ok=True,status=200,response={}))
        self.assertFalse(self.d.state["sent"])
        self.assertIsNone(self.open().take())
        batch=self.d.state["receipts"][-1]["batch"]
        self.d.resolve(batch,"retry")
        self.now+=60
        self.post().assert_awaited_once()
        self.assertEqual(self.d.state["unknown"],0)
        self.assertEqual(len(self.d.state["sent"]),1)
        with self.assertRaises(ValueError):
            self.d.resolve(batch,"retry")

    def test_wrong_session(self):
        self.add()
        self.now+=60
        self.post(dict(ok=True,status=200,response=dict(message_id="abc",session_id="wrong")))
        self.assertEqual(self.d.state["unknown"],1)

    def test_separate_query_budget(self):
        self.client.query.return_value={"items":[dict(server_id="1",timestamp=self.now,text="会议")]}
        t=Tools(self.s,lambda *args:False)
        t.online.set()
        for _ in range(6):
            self.assertFalse(t.invoke("alpha.history",dict(keyword="会议",room="r1"))["ok"])
            self.now+=130
        self.assertEqual(len(self.d.state["attempts"]),6)
        self.assertEqual(len(self.d.state["quota"]),0)
        self.assertNotIn("会议",str(self.d.state["audit"]))

    def test_source_cursor(self):
        self.client.query.return_value=dict(items=[dict(server_id="a",text="x",timestamp=self.now)],nextOffset=10)
        _,offset=self.s.page(list(self.rooms)[0],self.now-60,self.now)
        self.assertEqual(offset,10)
        for invalid in (True,0,-1,"2"):
            self.client.query.return_value["nextOffset"]=invalid
            with self.assertRaises(ValueError):
                self.s.page(list(self.rooms)[0],self.now-60,self.now)

    def test_failed_room_no_starvation(self):
        self.s.reconnect()
        self.now+=300
        self.s.reconnect()
        self.client.query.side_effect=[TimeoutError(),dict(items=[])]
        self.s.repair()
        self.assertEqual(list(self.d.state["water"]),[key("fake-room-A")])
        self.assertEqual(self.client.query.call_count,2)

    def test_attachment_feedback(self):
        for fmt in ("[图片]","[语音]","[文件]","[引用]"):
            self.add(fmt)
            ref=self.d.items()[-1]["ref"]
            with self.assertRaises(ValueError):
                attach(self.d,ref,"密码是123456")
            attach(self.d,ref,"明天下午四点开组会")
            self.assertEqual(self.d.items()[-1]["due"],stamp(6,16))
            self.assertNotIn("组会",str(self.d.state))
        self.assertEqual(report(self.d,7)["messages"],4)

    def test_night(self):
        self.options["quiet_nights"]=True
        self.d=self.open()
        self.now=stamp(5,23)
        self.add()
        self.now+=60
        self.assertIsNone(self.d.take())
        self.now=stamp(6,7)
        self.assertEqual(self.d.take()["kind"],"fast")

    def test_limited_to_outbound(self):
        self.add()
        self.assertNotIn("tasks",self.tools.invoke("alpha.daily",{})["payload"])
        self.now+=60
        self.assertIn("tasks",self.post().await_args.args[0])

    def test_rotation_opt_in_only(self):
        self.options={}
        self.s.desk=self.d=self.open()
        self.assertNotIn("alpha.context",Tools(self.s).names)
        self.add()
        self.now+=91
        self.d.state["chat"]=dict(count=80,chars=50000)
        call=self.post().await_args
        self.assertEqual(call.kwargs["session_id"],"fixture-side")
        self.assertNotIn("review_context",call.args[0])
        self.assertNotIn("tasks",call.args[0])

    def request(self):
        self.add("明天提交论文")
        self.now+=60
        self.d.state["chat"]=dict(count=24,chars=28000)
        self.post()
        return dict(ticket=self.d.state["chat"]["ticket"],choice="new")

    def test_rotation(self):
        p=self.request()
        for change in (dict(ticket="0"*32),dict(choice="redirect"),dict(session="test")):
            self.assertFalse(self.tools.invoke("alpha.context",dict(p,**change))["ok"])
        self.assertTrue(self.tools.invoke("alpha.context",p)["ok"])
        self.assertFalse(self.tools.invoke("alpha.context",p)["ok"])
        self.d=self.open()
        self.add()
        self.now+=61
        call=self.post().await_args
        target=call.kwargs["session_id"]
        self.assertNotEqual(target,"fixture-side")
        self.assertIn("handoff",call.args[0])
        self.assertNotIn(p["ticket"],call.args[0])
        self.d.state["chat"].update(count=40,switch=True)
        self.assertEqual(evaluate_side(self.d.state,self.now+200,"fixture-side",True)[0],target)
        self.assertEqual(self.open().state["chat"]["id"],target)

    def test_keep_or_expire(self):
        p=self.request()
        self.assertTrue(self.tools.invoke("alpha.context",dict(p,choice="keep"))["ok"])
        self.assertFalse(self.d.state["chat"]["switch"])
        p=self.request()
        self.now+=601
        self.assertFalse(self.tools.invoke("alpha.context",p)["ok"])

    def test_dry_scenario(self):
        import release_scenario, io
        with patch("sys.stdout",new_callable=io.StringIO) as stream:
            release_scenario.run()
        self.assertIn("下一批切换成功 True",stream.getvalue())

    def test_old_backlog_and_held_are_not_relayed(self):
        self.add("明天上午开会")
        self.add("明天提交论文")
        self.options["auto_since"]=self.now+1
        self.d=self.open()
        self.now+=650
        self.assertIsNone(self.d.take())
        self.add("紧急通知")
        self.now+=60
        msg=self.post().await_args.args[0]
        self.assertNotIn("meeting",msg)
        self.assertNotIn("paper",msg)

    def test_paused_room_not_in_handoff(self):
        self.add("明天早上开会",1)
        self.d.state["chat"]=dict(switch=True,count=30,chars=50000)
        self.d.save()
        self.options["paused_rooms"]=["r2"]
        self.d=self.open()
        self.add()
        self.now+=65
        msg=self.post().await_args.args[0]
        self.assertIn("handoff",msg)
        self.assertNotIn('"r2"',msg)
        self.assertNotIn("meeting",msg)

    def test_detail_opt_in_ignores_earlier_items(self):
        self.add("明天上午九点开会")
        self.options["details_since"]=self.now+1
        self.d=self.open()
        self.now+=700
        self.assertNotIn('"topic"',self.post().await_args.args[0])

    def test_restricted_room_independent(self):
        self.options.update(no_history=["r1"],no_repair=["r2"])
        self.s.desk=self.d=self.open()
        with self.assertRaises(ValueError):
            self.s.page("fake-room-A",self.now-1,self.now,keyword="会议")
        with self.assertRaises(ValueError):
            self.s.page("fake-room-B",self.now-1,self.now)
        self.client.query.assert_not_called()
        self.client.query.return_value={"items":[]}
        self.s.reconnect()
        self.s.reconnect()
        self.s.repair()
        self.client.query.assert_called_once()

    def test_incomplete_cjk_forms(self):
        self.add("如果取消请通知我？")
        self.assertEqual(self.d.items()[0]["action"],"ask")
        self.add("下周三下午三点半开组会，地点不变")
        self.assertEqual(self.d.items()[-1]["due"],stamp(14,15,30))
        self.add("今天上午九点交报告")
        self.assertEqual(self.d.items()[-1]["state"],"elapsed")

    def test_seven_day_cycle(self):
        self.store=Void()
        self.d=self.open()
        for day in range(7):
            self.now=stamp(day+5)
            for i in range(150):
                self.add("明天提交报告" if i%50==0 else "普通聊天")
            self.now=stamp(day+5,21)
            first=self.d.take()
            self.assertEqual(first["kind"],"fast")
            self.d.finish(True)
            daily=self.d.take()
            self.assertEqual(daily["events"],150)
            self.assertEqual(daily["kind"],"daily")
            self.d.finish(True)
            self.assertIsNone(self.d.take())
        self.assertEqual(report(self.d,7)["messages"],1050)
        self.assertEqual(report(self.d)["messages"],150)

    def test_local_manager_does_not_call_network(self):
        from release_review import manage
        from release_runtime import Sealed
        from test_release6 import profile
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from io import StringIO
        with TemporaryDirectory() as tmp,patch("sys.stdout",new_callable=StringIO) as stdout:
            dev=profile()
            root=Path(tmp)
            Sealed(root/"device.dpapi").save(dev)
            policy=Sealed(root/"policy.dpapi")
            policy.save(dict(account="test",rooms=self.rooms,bot="bot",history=False,auto=False,
                       owner=key(dev["node"],dev["session"],dev["vm"]),recover=False))
            with patch("builtins.input",side_effect=["status","today","week","set details on","YES",
                    "pause r1","limit r2 repair","set rotation on","YES","set rotation off",""]):
                manage(root)
            opt=policy.load()["options"]
            self.assertFalse(opt["rotation"])
            self.assertTrue(opt["details"])
            self.assertEqual(opt["paused_rooms"],["r1"])
            self.assertEqual(opt["no_repair"],["r2"])
            self.assertNotIn("fake-room",stdout.getvalue())
            self.assertNotIn(dev["access"],stdout.getvalue())

    def test_age_and_near_deadline(self):
        self.add("今天上午十点半前提交报告",1)
        self.now+=60
        self.assertEqual(self.d.take()["kind"],"fast")
        self.d.finish(True)
        self.add("今天上午九点提交报告",1)
        self.now+=650
        self.assertIsNone(self.d.take())

    def test_health_and_priority_override(self):
        from release_runtime import health
        self.options["levels"]={"r1":"quiet"}
        self.s.desk=self.d=self.open()
        self.add()
        self.now+=90
        self.assertIsNone(self.d.take())
        health_status=health(self.s,self.tools)
        self.assertTrue(health_status["alpha"])
        self.assertEqual(health_status["count"],1)
        self.assertNotIn("fake-room",str(health_status))
        self.assertNotIn("紧急",str(health_status))

    def test_stopped_right_before_send(self):
        self.add()
        self.now+=90
        self.post(allowed=iter([True,True,False]).__next__).assert_not_awaited()
        self.assertIsNone(self.d.state["pending"])
        self.assertIsNotNone(self.open().take())

    def test_bounded_compound(self):
        self.add("明天下午三点半开组会；"*40)
        result=self.d.snapshot("daily")
        self.assertTrue(result["partial"])
        self.assertLessEqual(len(self.d.items()),8)
        self.assertGreater(len(self.d.items()),0)

    def space(self,fn):
        self.options["space"]=True
        self.s.desk=self.d=self.open()
        t=Tools(self.s,space_approve=fn)
        t.online.set()
        return t

    def test_space_closed_and_no_command_injection(self):
        self.assertNotIn("alpha.space",self.tools.names)
        self.assertNotIn("alpha.mark",self.tools.names)
        fn=Mock(return_value=True)
        t=self.space(fn)
        for p in [dict(view="raw"),dict(view="week",url="test"),dict(view="today",command="ls")]:
            self.assertFalse(t.invoke("alpha.space",p)["ok"])
        self.assertFalse(t.invoke("alpha.mark",dict(ref="unknown",mode="open"))["ok"])
        fn.assert_not_called()

    def test_space_approval_and_action(self):
        approve=Mock(return_value=True)
        t=self.space(approve)
        self.add("某人的私人消息 明天下午三点开组会")
        for view in ("today","week","status"):
            data=t.invoke("alpha.space",dict(view=view))["payload"]
            self.assertNotIn("私人",str(data))
            self.assertNotIn("fake-room",str(data))
        ref=self.d.items()[0]["ref"]
        result=t.invoke("alpha.mark",dict(ref=ref,mode="done"))
        self.assertEqual(result["payload"],dict(ref=ref,state="done"))
        self.assertEqual(self.open().items()[0]["state"],"done")
        self.assertEqual(approve.call_count,4)
        self.assertFalse(t.invoke("alpha.mark",dict(ref=ref,mode="open"))["ok"])

    def test_space_denied_and_revoked(self):
        t=self.space(lambda *args:False)
        self.add("明天开会")
        p=dict(ref=self.d.items()[0]["ref"],mode="ignored")
        self.assertFalse(t.invoke("alpha.space",dict(view="today"))["ok"])
        self.assertFalse(t.invoke("alpha.mark",p)["ok"])
        self.assertEqual(self.d.items()[0]["state"],"pending")
        t.space_approve=lambda *args:self.add(raw=1,revoke=True) or True
        self.assertFalse(t.invoke("alpha.mark",p)["ok"])
        self.assertEqual(self.d.items(),[])

    def test_space_stale_connection(self):
        t=self.space(lambda *args:self.s.reconnect() or True)
        self.add()
        self.assertFalse(t.invoke("alpha.space",dict(view="week"))["ok"])
        self.s.live=False
        self.assertFalse(t.invoke("alpha.space",dict(view="status"))["ok"])

    def test_space_elapsed_request(self):
        ticks=[1]
        def approve(*a):
            ticks[0]=50
            return True
        t=self.space(approve)
        self.add()
        with patch("release_source.time.monotonic",side_effect=lambda:ticks[0]):
            self.assertFalse(t.invoke("alpha.mark",dict(ref=self.d.items()[0]["ref"],mode="cancelled"),500)["ok"])
        self.assertEqual(self.d.items()[0]["state"],"pending")
