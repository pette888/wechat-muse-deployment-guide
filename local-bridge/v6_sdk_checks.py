"""Run separately in the pinned SDK venv. Network and phone are not required."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock,patch

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_v6 import profile,link,d


class SDK(unittest.IsolatedAsyncioTestCase):
    def test_register(self):
        l,a=link.sdk()
        p=link.describe(l,profile()["node"]).register_params()
        self.assertEqual(p["platform"],"windows")
        self.assertEqual(p["commands_v2"],d.specs())
        self.assertTrue(callable(l._connect_within_origin()))
        self.assertFalse(a.same_origin("https://api.muse.ai/","https://example.invalid/"))

    async def test_dispatch(self):
        l,_=link.sdk()
        s=d.sample()
        s.set_online(True)
        rec=profile()
        c=link.session_type(l)(noise_host=link.vault.HOST,vm_id=rec["vm"],vm_auth_token="example",
            device=link.describe(l,rec["node"]),run_command=s.invoke)
        c.returned=asyncio.Event()
        with patch.object(l.LinkSession,"send",new_callable=AsyncMock) as send:
            for params,expected in (({"query":"fixture"},False),([],False),({},True)):
                await c._invoke({"id":"example","command":"alpha.alerts","params":params})
                msg=send.await_args.args[0]
                self.assertEqual(msg["ok"],expected)
                self.assertEqual(c.returned.is_set(),expected)
                self.assertNotIn("fixture",str(msg))

    async def test_one_shot(self):
        l,_=link.sdk()
        rec=profile()
        async def run(c,stop):
            c.registered.set()
            c.registered_at=1
            c._registration_changed.set()
            await stop.wait()

        async def post(c,msg,session_id):
            self.assertEqual(session_id,rec["session"])
            self.assertIn("模拟测试",msg)
            await c._invoke({"id":"example","command":"alpha.alerts","params":{}})
            return {"ok":True,"status":200,"response":{}}

        with tempfile.TemporaryDirectory() as tmp, patch.object(l.LinkSession,"run",run), \
                patch.object(l.LinkSession,"send",new_callable=AsyncMock), \
                patch.object(l.LinkSession,"send_chat",post):
            s=d.sample()
            self.assertEqual(await link.exchange(rec,s,l,"test",Path(tmp)),"QUERY_RETURNED")
            self.assertFalse(s.invoke("alpha.ping",{})["ok"])
            self.assertEqual(await link.exchange(rec,s,l,"test",Path(tmp)),"LOCKED")

    async def test_delivery_unknown(self):
        l,_=link.sdk()
        async def run(c,stop):
            c.registered.set()
            c.registered_at=1
            c._registration_changed.set()
            await stop.wait()
        with tempfile.TemporaryDirectory() as tmp, patch.object(l.LinkSession,"run",run), \
                patch.object(l.LinkSession,"send_chat",side_effect=TimeoutError) as send:
            args=(profile(),d.sample(),l,"test",Path(tmp))
            self.assertEqual(await link.exchange(*args),"SEND_UNCONFIRMED")
            self.assertEqual(await link.exchange(*args),"LOCKED")
            self.assertEqual(send.await_count,1)

    async def test_revoked(self):
        l,_=link.sdk()
        async def run(c,stop):
            c._on_unpaired()
            c.registered.set()
            c.registered_at=1
            c._registration_changed.set()
        with tempfile.TemporaryDirectory() as tmp, patch.object(l.LinkSession,"run",run), \
                patch.object(l.LinkSession,"send_chat",new_callable=AsyncMock) as send:
            args=(profile(),d.sample(),l,"test",Path(tmp))
            self.assertEqual(await link.exchange(*args),"NOT_REGISTERED")
            self.assertEqual(await link.exchange(*args),"LOCKED")
            send.assert_not_called()


if __name__=="__main__":
    unittest.main()
