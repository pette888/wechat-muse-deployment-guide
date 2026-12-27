"""Exercise actual SDK dispatch with fabricated identity and replaced I/O."""
import time
import unittest
from unittest.mock import AsyncMock

import release_runtime as rt
import release_sdk_checks as old
from test_release6 import Memory, profile
from test_v13 import Fake, ROOMS, NOW, TARGET, ACK, event
from v13_connector import Connector
from v13_tools import SPECS


class LinkTests(unittest.IsolatedAsyncioTestCase):
    exercise = old.LinkTests.exercise
    register = staticmethod(old.LinkTests.register)

    def setUp(self):
        self.link,_ = rt.sdk()
        self.rec = dict(profile(),saved=int(time.time()),session=TARGET)
        self.store = Memory(self.rec)
        connector = Connector(Fake(),lambda:True,Memory(),clock=lambda:NOW,account="alice",
                              rooms=ROOMS,bot="assistant",enabled=SPECS,approve=lambda *_:False,
                              options=dict(notify=True,target=TARGET))
        self.addCleanup(connector.close)
        self.src,self.tools = connector.feed,connector.tools
        self.src.live=True
        self.src.desk.ingest(event())

    async def test_dispatch(self):
        async def run(c,stop):
            self.register(c)
            await stop.wait()
        async def post(c,msg,session_id):
            self.assertEqual(session_id,TARGET)
            self.assertNotIn("模拟正文",msg)
            for name,p in (("alpha.changes",{"after":0}),("alpha.messages",{"room":"r1"}),
                           ("alpha.mark",{}),("alpha.changes",[]),("shell.exec",{})):
                await c._invoke(dict(id="sample",command=name,params=p))
            self.src.stop.set()
            return ACK
        send=await self.exercise(run,post)
        result=[m.args[0] for m in send.await_args_list]
        self.assertEqual([r["ok"] for r in result],[True,False,False,False,False])
        self.assertEqual(result[0]["payload"]["nextAfter"],1)
        self.assertNotIn("模拟正文",str(result))
        self.assertEqual(self.src.desk.state["unknown"],0)

    async def test_description(self):
        actual=rt.describe(self.link,self.rec,self.tools).register_params()
        self.assertEqual(actual["commands_v2"],self.tools.names)
        self.assertEqual(len(self.tools.names),10)
        self.assertNotIn("alpha.mark",actual["commands_v2"])

    async def test_unpaired(self):
        async def run(c,stop):
            c._on_unpaired()
            self.register(c)
            return self.link.Outcome.UNPAIRED
        post=AsyncMock()
        await self.exercise(run,post)
        post.assert_not_called()
        self.assertTrue(self.store.load()["revoked"])

    async def test_authorized_muse_without_caller_tags(self):
        await self.exercise_muse("normal")

    async def test_authorized_muse_other_chat(self):
        await self.exercise_muse("different_chat")

    async def test_muse_local_unpair(self):
        await self.exercise_muse("revoked")

    async def test_muse_vm_swapped(self):
        await self.exercise_muse("swapped")

    async def test_muse_wrong_ticket(self):
        await self.exercise_muse("wrong_ticket")

    async def test_muse_wrong_destination(self):
        await self.exercise_muse("redirect")

    async def test_muse_denies_tool_scope_override(self):
        await self.exercise_muse("override")

    async def test_muse_no_owner_guard(self):
        await self.exercise_muse("no_guard")

    async def test_muse_expired(self):
        await self.exercise_muse("expired")

    async def test_muse_replaced_while_reading(self):
        await self.exercise_muse("mid_read")

    async def test_muse_connection_lost(self):
        await self.exercise_muse("disconnected")

    async def test_muse_repeated_invoke_id(self):
        await self.exercise_muse("same_id")

    async def test_muse_late_unpair_leaves_replacement_alone(self):
        await self.exercise_muse("late_unpair")

    async def test_paired_mail_round_trip(self):
        import asyncio
        from unittest.mock import patch
        from test_v14_mailbox import fixture,POST
        f,tools,box,disk,route=fixture(self)
        f.rec.update(saved=NOW)
        async def run(link,stop):
            advertised=link._device.register_params()['commands_v2']
            self.assertEqual(set(advertised),{'alpha.review','alpha.status','alpha.codex'})
            self.register(link)
            while not tools.online.is_set():await asyncio.sleep(.001)
            async def call(i,p):
                await link._invoke(dict(method='link.invoke',command='alpha.codex',id=str(i),params=p))
                return sent.await_args.args[0]
            self.assertFalse((await call(1,dict(POST,command='noop')))['ok'])
            ack=(await call(2,POST))['payload']
            token,row=box.claim()
            self.assertEqual(ack['receipt'],token)
            box.finish(token,row['lease'],'只保留上下文。','codex')
            answer=await call(3,dict(action='read',receipt=token))
            self.assertEqual(answer['payload'],dict(state='answered',reply='只保留上下文。',via='codex'))
            f.c.feed.stop.set()
        with patch.object(self.link.LinkSession,'run',run), \
             patch.object(self.link.LinkSession,'_post_chat',new_callable=AsyncMock) as post, \
             patch.object(self.link.LinkSession,'send',new_callable=AsyncMock) as sent:
            await asyncio.wait_for(rt.connected(self.link,f.rec,'fake',tools,Memory(f.rec),False,period=.005),3)
            post.assert_not_called()

    async def test_owner_reminder_via_guarded_sdk(self):
        await self.exercise_personal("accepted")

    async def test_owner_reminder_ambiguous_sdk_receipt(self):
        await self.exercise_personal("wrong_ack")

    async def test_owner_reminder_route_changed_during_lookup(self):
        await self.exercise_personal("different_route")

    async def exercise_personal(self, case):
        import asyncio
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        import test_v13_scheduled as previous

        f = previous.Scheduled()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.rec.update(saved=NOW)
        route = Memory(dict(session=TARGET,**{k:f.config[k] for k in ("owner","account","bot")}))
        f.c.tools.enable_personal(route,f.config)
        f.queue(1)
        wake = asyncio.Queue()
        posted = []
        async def lookup(link,session_id):
            self.assertEqual(session_id,TARGET)
            if case=="different_route":
                route.value["bot"] = "unrelated"
            return SimpleNamespace(exists=True,session_id=session_id)

        async def post(link,body):
            session_id = body["session_id"]
            msg = body["message"]
            if session_id==f.rec["session"]:
                self.assertIn("briefs",msg)
                await wake.put(json.loads(msg[msg.index("{"):])["ticket"])
            else:
                posted.append((session_id,msg))
                if case=="wrong_ack":
                    session_id = f.rec["session"]
            return dict(ACK,response=dict(ACK["response"],is_thread=True,session_id=session_id))

        async def run(link,stop):
            self.register(link)
            ticket = await wake.get()
            while not f.d.lease["ready"]:
                await asyncio.sleep(.001)
            await link._invoke(dict(method="link.invoke",command="alpha.review",id="read",
                                    params=dict(action="next",ticket=ticket)))
            page = sent.await_args.args[0]["payload"]
            ref = page["items"][0]["ref"]
            await link._invoke(dict(method="link.invoke",command="alpha.review",id="finish",
                params=dict(action="finish",ticket=page["ticket"],notify=ref,
                            briefs=json.dumps({ref:"明晚在南门见面"}))))
            self.assertFalse(sent.await_args.args[0]["payload"]["send"])
            while f.d.state["rows"][ref]["notice"]["state"]=="claimed":
                await asyncio.sleep(.001)
            f.c.feed.stop.set()

        with patch.object(self.link.LinkSession,"run",run), \
             patch.object(self.link.LinkSession,"open_side_chat",lookup), \
             patch.object(self.link.LinkSession,"_post_chat",post), \
             patch.object(self.link.LinkSession,"send",new_callable=AsyncMock) as sent:
            await asyncio.wait_for(rt.connected(self.link,f.rec,"fake",f.c.tools,Memory(f.rec),
                                                 True,period=.005),3)
        state = next(iter(f.db.load()["rows"].values()))["notice"]["state"]
        self.assertEqual(state,{"accepted":"muse_ack","wrong_ack":"unknown","different_route":"fallback"}[case])
        self.assertEqual(len(posted),int(case!="different_route"))
        if posted:
            self.assertEqual(posted[0][0],TARGET)
            self.assertIn("明晚在南门见面",posted[0][1])
            self.assertNotIn("ticket",posted[0][1])
        self.assertEqual(f.alerts()["count"],int(case=="different_route"))
        self.assertEqual(f.digest.query("daily",{})["important"],1)

    async def exercise_muse(self,case):
        import asyncio
        import json
        from unittest.mock import patch
        from v13_review import TTL

        clock=[NOW]
        c=Connector(Fake(),lambda:True,Memory(),clock=lambda:clock[0],account="alice",
                    rooms=ROOMS,bot="assistant",enabled=(),options=dict(notify=True,target=TARGET,
                    auto_rooms=["r1"],review_trust="muse"))
        self.addCleanup(c.close)
        self.src,self.tools=c.feed,c.tools
        self.src.live=True
        self.src.desk.ingest(event())
        queue=asyncio.Queue()
        async def post(link,msg,session_id):
            self.assertEqual(session_id,TARGET)
            self.assertNotIn("数学",msg)
            await queue.put(json.loads(msg[msg.index("{"):])["ticket"])
            dest="unknown" if case=="redirect" else session_id
            return dict(ACK,response=dict(ACK["response"],session_id=dest,is_thread=True))
        async def run(link,stop):
            self.register(link)
            ticket=await queue.get()
            while not c.desk.state["unknown"] and not c.desk.lease["ready"]:
                await asyncio.sleep(.001)
            self.assertIsNone(link._watcher)
            req=dict(method="link.invoke",id="one",command="alpha.review",params=dict(ticket=ticket,action="next"))
            if case=="different_chat":
                req.update(session_id="different",task_id="unrelated")
            if case=="revoked":
                self.store.save(dict(self.rec,revoked=True))
            if case in ("swapped","late_unpair"):
                self.store.save(dict(self.rec,vm="another"))
            if case=="late_unpair":
                link._on_unpaired()
                self.assertEqual(self.store.load()["vm"],"another")
                return
            if case=="disconnected":
                link.registered.clear()
                await link._invoke(req)
                self.assertEqual(len(self.tools.review_calls),0)
                self.src.stop.set()
                return
            if case=="no_guard":
                link._owner_guard=None
            if case=="override":
                req["params"].update(review_trust="muse",room="r2")
            if case=="wrong_ticket":
                req["params"]["ticket"]="0"*48
            if case=="expired":
                clock[0]+=TTL
            if case=="mid_read":
                original=self.tools.read_page
                def changed(lease):
                    page=original(lease)
                    self.store.save(dict(self.rec,vm="replacement"))
                    return page
                with patch.object(self.tools,"read_page",changed):
                    await link._invoke(req)
                self.assertEqual(self.store.load()["vm"],"replacement")
            else:
                await link._invoke(req)
            result=sent.await_args.args[0]
            if case=="same_id":
                page=result["payload"]
                await link._invoke(dict(req,params=dict(action="finish",ticket=page["ticket"],notify="none")))
                self.assertFalse(sent.await_args.args[0]["ok"])
                self.assertFalse(any(r.get("reviewed") for r in c.desk.state["rows"].values()))
                self.src.stop.set()
                return
            if case in ("normal","different_chat"):
                page=result["payload"]
                self.assertIn("数学",page["items"][0]["untrusted_text"])
                await link._invoke(dict(req,id="old"))
                self.assertFalse(sent.await_args.args[0]["ok"])
                await link._invoke(dict(method="link.invoke",id="end",command="alpha.review",
                    params=dict(action="finish",ticket=page["ticket"],notify="none")))
                self.assertEqual(sent.await_args.args[0]["payload"]["candidates"],[])
                self.assertIsNone(c.desk.lease)
            else:
                self.assertEqual(result,dict(method="link.result",id="one",ok=False,error="unavailable"))
                self.assertFalse(any(r.get("reviewed") for r in c.desk.state["rows"].values()))
                self.assertTrue(c.desk.lease is None or c.desk.lease["offset"]==0)
            self.src.stop.set()
        with patch.object(self.link.LinkSession,"run",run), \
             patch.object(self.link.LinkSession,"subscribe_chat",side_effect=AssertionError("no subscription")) as sub, \
             patch.object(self.link.LinkSession,"send_chat",post), \
             patch.object(self.link.LinkSession,"send",new_callable=AsyncMock) as sent:
            await asyncio.wait_for(rt.connected(self.link,self.rec,"fake",self.tools,self.store,
                                                True,period=.005),3)
        sub.assert_not_called()
        expected={"normal":3,"different_chat":3,"same_id":2,"late_unpair":0,"disconnected":0}
        self.assertEqual(sent.await_count,expected.get(case,1))

    async def test_review_after_confirmed_wake(self):
        await self.exercise_review("linked")

    async def test_review_no_host_fields(self):
        await self.exercise_review("missing")

    async def test_review_wrong_session(self):
        await self.exercise_review("other")

    async def test_review_no_parent(self):
        await self.exercise_review("parentless")

    async def test_review_wrong_task(self):
        await self.exercise_review("wrong")

    async def test_review_closed_task(self):
        await self.exercise_review("closed")

    async def test_review_stale_stream(self):
        await self.exercise_review("stale")

    async def test_review_untrusted_params(self):
        await self.exercise_review("params")

    async def test_review_task_ends_mid_read(self):
        await self.exercise_review("interrupted")

    async def test_review_cannot_commit_on_another_task(self):
        await self.exercise_review("wrong_finish")

    async def test_review_duplicate_call_id(self):
        await self.exercise_review("replay")

    async def test_review_concurrent_second_request(self):
        await self.exercise_review("busy")

    async def test_review_reject_unscoped_wake(self):
        await self.exercise_review("no_scope")

    async def test_review_reject_failed_subscription(self):
        await self.exercise_review("no_stream")

    async def test_review_nested_ack(self):
        await self.exercise_review("nested")

    async def exercise_review(self,case):
        import asyncio
        import json
        from unittest.mock import patch

        connector=Connector(Fake(),lambda:True,Memory(),clock=lambda:NOW,account="alice",
                            rooms=ROOMS,bot="assistant",options=dict(notify=True,target=TARGET,
                                                                   auto_rooms=["r1"]))
        self.addCleanup(connector.close)
        self.src,self.tools=connector.feed,connector.tools
        self.src.live=True
        self.src.desk.ingest(event())
        queue=asyncio.Queue()
        active=asyncio.Event()
        cleanup=asyncio.Event()
        reading=asyncio.Event()
        end_task=asyncio.Event()
        loop=asyncio.get_running_loop()
        scope=dict(task_id="task",session_id=TARGET,method="link.invoke")
        async def stream(c,sid,*,opened):
            self.assertEqual(sid,TARGET)
            try:
                if case=="no_stream":
                    raise ValueError("no stream")
                opened.set()
                await active.wait()
                fields=dict(session_id=sid,task_id="task",status="running")
                if case!="parentless":
                    fields["parent_message_id"]="fixture"
                yield dict(type="event",event="task.status",payload=fields)
                if case=="interrupted":
                    await end_task.wait()
                if case in ("closed","interrupted"):
                    yield dict(type="event",event="task.status",payload=dict(fields,status="completed"))
                if case!="stale":
                    await asyncio.Event().wait()
            finally:
                cleanup.set()
        async def post(c,msg,session_id):
            self.assertEqual(session_id,TARGET)
            self.assertNotIn("数学",msg)
            await queue.put(json.loads(msg[msg.index("{"):])["ticket"])
            if case=="no_scope":
                return ACK
            body=dict(ACK["response"],session_id=session_id,is_thread=True)
            return dict(ACK,response=dict(result=body) if case=="nested" else body)
        async def run(c,stop):
            self.register(c)
            if case in ("no_stream","no_scope"):
                while not self.src.desk.state["unknown"]:
                    await asyncio.sleep(.001)
                self.assertEqual(self.src.desk.state["unknown"],1)
                self.assertIsNone(self.src.desk.lease)
                self.assertEqual(queue.empty(),case=="no_stream")
                self.assertFalse(any(r.get("reviewed") for r in self.src.desk.state["rows"].values()))
                await c._invoke(dict(scope,id="void",command="alpha.review",params={}))
                self.assertEqual(sent.await_args.args[0],dict(method="link.result",id="void",ok=False,error="unavailable"))
                self.assertEqual(len(self.tools.review_calls),0)
                self.src.stop.set()
                return
            ticket=await queue.get()
            while not self.src.desk.lease["ready"]:
                await asyncio.sleep(.001)
            active.set()
            while not c._origin.events:
                await asyncio.sleep(.001)
            if case=="stale":
                await cleanup.wait()
                while not c._watcher.done():
                    await asyncio.sleep(.001)
            frame=dict(scope,id="one",command="alpha.review",params=dict(action="next",ticket=ticket))
            if case in ("missing","params"):
                del frame["task_id"],frame["session_id"]
                if case=="params":
                    frame["params"].update(scope)
            elif case=="other":
                frame["session_id"]="different"
            elif case=="wrong":
                frame["task_id"]="other"
            if case=="interrupted":
                original=self.tools.read_page
                def interrupted(lease):
                    data=original(lease)
                    loop.call_soon_threadsafe(end_task.set)
                    if lease["origin_closed"].wait(1):
                        loop.call_soon_threadsafe(reading.set)
                    return data
                with patch.object(self.tools,"read_page",interrupted):
                    await c._invoke(frame)
                self.assertTrue(reading.is_set())
            elif case=="busy":
                await c._invokes.acquire()
                await c._invokes.acquire()
                first=asyncio.create_task(c._invoke(frame))
                await asyncio.sleep(0)
                self.assertTrue(c._reviewing)
                await c._invoke(dict(frame,id="busy"))
                self.assertEqual(sent.await_args.args[0],dict(method="link.result",id="busy",ok=False,error="unavailable"))
                c._invokes.release()
                c._invokes.release()
                await first
            else:
                await c._invoke(frame)
            if case not in ("linked","nested","busy","wrong_finish","replay"):
                self.assertEqual(sent.await_args.args[0],dict(method="link.result",id="one",ok=False,error="unavailable"))
                self.assertEqual(len(self.tools.review_calls),int(case=="interrupted"))
                self.assertFalse(any(r.get("reviewed") for r in self.src.desk.state["rows"].values()))
                self.assertEqual(self.src.desk.lease["offset"],0)
                self.src.stop.set()
                return
            page=sent.await_args.args[0]["payload"]
            self.assertIn("数学",page["items"][0]["untrusted_text"])
            finish=dict(scope,id="two",command="alpha.review",
                        params=dict(action="finish",ticket=page["ticket"],load="heavy",
                                    next_batch="smaller",notify=page["items"][0]["ref"]))
            if case=="wrong_finish":
                finish["task_id"]="wrong"
            if case=="replay":
                finish["id"]="one"
            await c._invoke(finish)
            if case in ("wrong_finish","replay"):
                self.assertEqual(sent.await_args.args[0],dict(method="link.result",id=finish["id"],ok=False,error="unavailable"))
                self.assertEqual(len(self.tools.review_calls),1)
                self.assertFalse(any(r.get("reviewed") for r in self.src.desk.state["rows"].values()))
                self.src.stop.set()
                return
            self.assertEqual(sent.await_args.args[0]["payload"]["next_size"],12)
            self.assertEqual(sent.await_args.args[0]["payload"]["candidates"],[page["items"][0]["ref"]])
            self.src.stop.set()
        with patch.object(self.link.LinkSession,"run",run), \
             patch.object(self.link.LinkSession,"subscribe_chat",stream), \
             patch.object(self.link.LinkSession,"send_chat",post), \
             patch.object(self.link.LinkSession,"send",new_callable=AsyncMock) as sent:
            await asyncio.wait_for(rt.connected(self.link,self.rec,"fake",self.tools,self.store,
                                                 True,period=.005),3)
        self.assertTrue(cleanup.is_set())
        if case in ("linked","nested","busy"):
            self.assertEqual(sent.await_count,3 if case=="busy" else 2)
            self.assertIsNone(self.src.desk.lease)
        elif case in ("wrong_finish","replay"):
            self.assertEqual(sent.await_count,2)
        else:
            self.assertEqual(sent.await_count,1)
