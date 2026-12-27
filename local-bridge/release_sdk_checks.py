"""Run only with the pinned official SDK. All devices, events and connections are fake."""
import asyncio
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch,AsyncMock
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
import release_runtime as rt
from test_release6 import Memory, profile, Desk, Source, Tools


class LinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.link,_=rt.sdk()
        self.rec=dict(profile(),saved=int(time.time()))
        self.store=Memory(self.rec)
        self.d=Desk("fixture",{"room-example":"priority"},"bot",Memory(),
                    lambda:self.rec["saved"])
        self.d.ingest(dict(accountId="fixture",sessionId="room-example",rawid="1",
                           event="message.new",content="紧急通知 某某私人内容",timestamp=int(time.time())))
        self.rec["saved"]+=61
        self.src=Source(self.d,None,lambda:True)
        self.src.live=True
        self.tools=Tools(self.src)

    @staticmethod
    def register(c):
        c.registered.set()
        c.registered_at=1
        c._registration_changed.set()

    async def exercise(self,run,post,auto=True):
        with patch.object(self.link.LinkSession,"run",run), \
             patch.object(self.link.LinkSession,"send_chat",post), \
             patch.object(self.link.LinkSession,"send",new_callable=AsyncMock) as send:
            await asyncio.wait_for(rt.connected(self.link,self.rec,"fake",self.tools,self.store,
                                               auto,period=.005),3)
        self.assertFalse(self.tools.online.is_set())
        self.assertFalse(self.tools.invoke("alpha.ping",{})["ok"])
        return send

    async def test_direct(self):
        replies=[]
        async def run(c,stop):
            self.register(c)
            await stop.wait()
        async def post(c,msg,session_id):
            self.assertEqual(session_id,self.rec["session"])
            self.assertNotIn("私人",msg)
            self.assertNotIn("room-example",msg)
            for name,p in (("alpha.alerts",{}),("alpha.daily",[]),("shell.exec",{}),
                           ("alpha.history",{}),("alpha.alerts",{"extra":"invalid"})):
                await c._invoke(dict(id="id",command=name,params=p))
            replies.append(msg)
            self.src.stop.set()
            return {"ok":True,"status":202,"response":{"message_id":"test-ack"}}
        send=await self.exercise(run,post)
        self.assertEqual(len(replies),1)
        results=[c.args[0] for c in send.await_args_list]
        self.assertEqual([r["ok"] for r in results],[True,False,False,False,False])
        self.assertEqual(results[0]["payload"]["events"],1)
        self.assertNotIn("私人",str(results))
        self.assertEqual(self.d.state["unknown"],0)

    async def test_removal(self):
        async def run(c,stop):
            c._on_unpaired()
            self.register(c)
            return self.link.Outcome.UNPAIRED
        post=AsyncMock()
        await self.exercise(run,post)
        post.assert_not_called()
        self.assertTrue(self.store.load()["revoked"])
        self.assertNotIn("access",self.store.load())

    async def test_disabled(self):
        async def run(c,stop):
            self.register(c)
            await asyncio.to_thread(self.tools.online.wait,1)
            self.src.stop.set()
        post=AsyncMock()
        await self.exercise(run,post,False)
        post.assert_not_called()
        self.assertIsNotNone(self.d.take())

    def test_command_registration(self):
        for approval in (None,lambda *args:True):
            t=Tools(self.src,approval)
            params=rt.describe(self.link,self.rec,t).register_params()
            self.assertEqual(params["commands_v2"],t.names)
            self.assertEqual("alpha.history" in t.names,bool(approval))
            self.assertEqual(params["platform"],"windows")


if __name__=="__main__":
    unittest.main()
