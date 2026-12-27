"""Run only with synthetic records and an in-process SDK test transport."""
import asyncio
import contextlib
import io
import json
from pathlib import Path
import runpy
import socket
import sys
import unittest
from unittest.mock import AsyncMock, patch
import uuid

net=[]
def guard(event,args):
    if event in {"socket.connect","socket.bind","socket.sendto","socket.getaddrinfo","socket.gethostbyname","socket.gethostbyaddr"}:
        if event in ("socket.bind","socket.connect") and isinstance(args[1],tuple) and args[1][0]=="127.0.0.1" and sys._getframe(1).f_code is getattr(socket.socketpair,"__code__",None):
            if event=="socket.bind" and args[1][1]==0:return
            if event=="socket.connect" and args[1]==sys._getframe(1).f_locals["lsock"].getsockname():return
        net.append(event)
        raise RuntimeError('network forbidden')
sys.addaudithook(guard)

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
import gadget_probe as lab

link, api = lab.v6_link.sdk()
record = dict(purpose="alpha-v6-simulation", node="gadget-aaaaaa", vm="offline",
              access="synthetic-only", session=str(uuid.uuid4()))


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.time = 10
        self.p = lab.Probe(lambda: self.time)
        self.public = self.p.arm()
        self.args = {"request": self.public["request"]}

    def tearDown(self):
        self.assertEqual(net, [])

    def test_idle(self):
        with patch.object(sys, "argv", ["gadget_probe.py"]), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            runpy.run_path(str(here / "gadget_probe.py"), run_name="__main__")
        self.assertIn("OFFLINE", out.getvalue())

    def test_advertised(self):
        p = lab.describe(link, record["node"]).register_params()
        self.assertEqual(p["platform"], "windows")
        self.assertEqual(list(p["commands_v2"]), ["lab.probe"])
        self.assertEqual(list(p["commands_v2"]["lab.probe"]["required"]), ["request"])
        self.assertFalse(p["is_wakeup_supported"])

    def test_expiry_and_close(self):
        self.time += 120
        self.assertFalse(self.p.invoke(lab.COMMAND, self.args)["ok"])
        self.assertFalse(lab.Probe().invoke(lab.COMMAND, {})["ok"])
        self.p.close()
        self.assertIsNone(self.p.receipt)
        with self.assertRaises(RuntimeError):
            self.p.arm()

    def test_verifier(self):
        payload = self.p.invoke(lab.COMMAND, self.args)["payload"]
        self.assertTrue(lab.verify(self.public, payload))
        self.assertFalse(lab.verify(lab.Probe().arm(), payload))
        for bad in [None, {}, dict(payload, request=str(uuid.uuid4())),
                    dict(payload, receipt=str(uuid.uuid4())), dict(payload, text="private"),
                    dict(payload, receipt=10), dict(payload, receipt="bad")]:
            self.assertFalse(lab.verify(self.public, bad))
        self.assertFalse(self.p.invoke(lab.COMMAND, self.args)["ok"])
        self.assertNotIn(payload["receipt"], json.dumps(self.public))

    async def test_sdk_dispatch(self):
        c = link.LinkSession(noise_host="offline.invalid", vm_id="offline", vm_auth_token="fake",
                             device=lab.describe(link, record["node"]), run_command=self.p.invoke)
        c.send = AsyncMock()
        def route(n, params, command=lab.COMMAND):
            c._handle(dict(id=str(n), method="link.invoke", command=command, params=params))
        route(0, self.args, "alpha.alerts")
        route(1, dict(self.args, text="private"))
        route(2, {"request": "wrong"})
        route(3, [])
        route(4, self.args, "device.guide")
        for i in range(5, 15):
            route(i, self.args)
        await asyncio.gather(*list(c._tasks))
        replies = [a.args[0] for a in c.send.await_args_list]
        self.assertEqual(len(replies), 15)
        self.assertNotIn("private", json.dumps(replies))
        accepted = [m for m in replies if m["ok"]]
        self.assertEqual(len(accepted), 1)
        self.assertGreaterEqual(int(accepted[0]["id"]), 5)
        self.assertTrue(lab.verify(self.public, accepted[0]["payload"]))

    async def simulate(self, mode):
        meta = []
        async def fake_run(c, stop):
            if mode == "revoke":
                c._on_unpaired()
            c.registered.set()
            c._registration_changed.set()
            await stop.wait()

        async def fake_send(c, msg):
            if mode == "lost":
                raise ConnectionError("synthetic failure")
            self.reply = msg

        async def fake_registered(c, timeout):
            await c.registered.wait()
            def receive():
                if mode == "expire":
                    self.time += 120
                else:
                    c._handle(dict(id="synthetic", method="link.invoke", command=lab.COMMAND,
                                   params={"request": meta[0]["request"]}))
            if mode != "revoke":
                asyncio.get_running_loop().call_soon(receive)

        with patch.object(link.LinkSession, "run", fake_run), \
                patch.object(link.LinkSession, "send", fake_send), \
                patch.object(link.LinkSession, "wait_registered", fake_registered), \
                patch.object(link.LinkSession, "send_chat", new_callable=AsyncMock) as chat:
            answer = await asyncio.wait_for(lab.serve(link, record, "fake", meta.append,
                                            clock=lambda: self.time), 2)
            chat.assert_not_called()
        return answer, meta

    async def test_registered(self):
        status, meta = await self.simulate("ok")
        self.assertEqual(status, "RESULT_SENT_UNCONFIRMED")
        self.assertEqual(len(meta), 2)
        self.assertTrue(lab.verify(meta[0], self.reply["payload"]))
        self.assertNotIn(self.reply["payload"]["receipt"], json.dumps(meta))

    async def test_lost(self):
        result, meta = await self.simulate("lost")
        self.assertEqual(result, "UNCONFIRMED")
        self.assertEqual(len(meta), 1)

    async def test_revoked(self):
        self.assertEqual(await self.simulate("revoke"), ("NOT_REGISTERED", []))

    async def test_registered_expiry(self):
        result, meta = await self.simulate("expire")
        self.assertEqual(result, "NO_PROOF")
        self.assertEqual(len(meta), 1)

    async def test_bad_profile(self):
        with self.assertRaises(ValueError):
            await lab.serve(link, dict(record, purpose="other"), "fake", print)
        self.assertEqual(await lab.serve(link, record, "", print), "BLOCKED")
        self.assertEqual(await lab.serve(link, record, "fake", print, allowed=lambda:False), "BLOCKED")

    def test_preflight_blocks(self):
        for vms, status, expected in [([], 401, "AUTH_UNCONFIRMED"), ([], None, "AUTH_UNCONFIRMED"),
                                      ([dict(vm_id="offline")], 200, "NO_ROUTE")]:
            with patch.object(lab, "local_ok", return_value=True), \
                    patch.object(lab.vault, "load", return_value=record), \
                    patch.object(api, "fetch_vms_with_status", return_value=(vms, status)) as fetch:
                self.assertEqual(lab.run_once(), expected)
                fetch.assert_called_once_with(record["access"], lab.vault.API)


if __name__ == "__main__":
    with patch.object(lab.vault, "load", side_effect=AssertionError("vault forbidden")), \
            patch.object(lab, "local_ok", return_value=False):
        unittest.main(verbosity=2)
