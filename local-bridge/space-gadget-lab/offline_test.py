"""Offline only. In-memory test messages drive the actual SDK dispatcher and V6 Desk."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch
import uuid


attempts = []


def audit(event, args):
    if event == "open" and any(s in str(args[0]).lower() for s in (
            ".dpapi", "notice.once", "session.lock", "revoked.flag")):
        attempts.append("private file")
        raise RuntimeError("private file not allowed")
    if event in {"socket.connect", "socket.bind", "socket.sendto", "socket.getaddrinfo",
                 "socket.gethostbyname", "socket.gethostbyaddr", "subprocess.Popen"}:
        # The Windows asyncio loop implements its wakeup socket with a local socketpair.
        if event in ("socket.bind", "socket.connect") and isinstance(args[1], tuple):
            parent = sys._getframe(1)
            if parent.f_code is getattr(socket.socketpair, "__code__", None):
                if event == "socket.bind" and args[1] == ("127.0.0.1", 0):
                    return
                if event == "socket.connect" and args[1] == parent.f_locals["lsock"].getsockname():
                    return
        attempts.append(event)
        raise RuntimeError("network and subprocesses forbidden")


sys.addaudithook(audit)
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parent)]
import fixture as f
import transport as tr

link, api = tr.v6_link.sdk()
record = dict(purpose="alpha-v6-simulation", node="gadget-"+"a"*6, vm="offline",
              access="synthetic-only", session=str(uuid.uuid4()))


def packet(grant, index):
    name, args = f.PLAN[index]
    return name, dict(args, grant=grant, step=str(index+1))


class Safety(unittest.TestCase):
    def setUp(self):
        self.grant = str(uuid.uuid4())
        self.now = 0
        self.owner = True
        self.trial = self.new_trial()
        self.expected = self.trial.arm()

    def new_trial(self):
        return f.Trial(f.sha(self.grant), owned=lambda: self.owner, clock=lambda: self.now)

    def tearDown(self):
        self.trial.close()
        self.assertFalse(attempts)

    def advance(self, count):
        results = []
        for i in range(count):
            result = self.trial.invoke(*packet(self.grant, i))
            self.assertTrue(result["ok"])
            results.append(result["payload"])
        return results

    def test_only_two_advertised(self):
        p = tr.describe(link, record["node"]).register_params()
        self.assertFalse(p["is_wakeup_supported"])
        self.assertEqual(p["platform"], "windows")
        self.assertEqual(set(p["commands_v2"]), {f.MARK, f.READ})
        for name, extra in ((f.MARK, {"ref", "mode"}), (f.READ, {"view"})):
            spec = p["commands_v2"][name]
            self.assertEqual(set(spec["required"]), extra | {"grant", "step"})
            self.assertEqual(spec["optional"], {})

    def test_real_v6_roundtrip(self):
        r = self.advance(6)
        self.assertEqual([r[0]["messages"], r[1]["messages"], r[2]["online"]], [2, 3, True])
        self.assertEqual(r[3:5], [{"ref": "A", "state": "done"}, {"ref": "B", "state": "cancelled"}])
        self.assertEqual(r[5]["items"], r[3:5])
        self.assertEqual(r[5]["code"], "23YDC")
        self.assertTrue(self.trial.match(r[5]))
        self.assertEqual(f.sha(f.sha(self.grant)+"|"+r[5]["receipt"]+"|23YDC"), self.expected)
        self.assertIsNone(self.trial.receipt)
        self.assertIsNone(self.trial.fixture)
        self.assertFalse(self.trial.invoke(*packet(self.grant, 5))["ok"])
        self.assertNotIn("receipt", json.dumps(r[:5]))

    def test_minimum_output(self):
        r = self.advance(6)
        txt = json.dumps(r, ensure_ascii=False)
        for secret in (self.grant, self.expected, "lab-", "timestamp", "content", "account", "topic",
                       *[m[1] for m in f.SAMPLES.values()]):
            self.assertNotIn(secret, txt)
        self.assertEqual(set(r[-1]), {"items", "messages", "code", "receipt"})
        self.assertEqual(set(r[2]), {"online", "unknown", "gaps"})

    def test_input_rejected(self):
        cmd, params = packet(self.grant, 0)
        for wrong in [None, [], {}, dict(params, fake=True), dict(params, grant=str(uuid.uuid4())),
                      dict(params, step=1), dict(params, step="01"), dict(params, step=False),
                      dict(params, view="history"), dict(params, grant=self.grant+" "),
                      dict(params, view=("x"*1024)), dict(params, task_id="synthetic"),
                      dict(params, step={"value": "1"}), dict(params, view="week")]:
            trial = self.new_trial()
            trial.arm()
            self.assertEqual(trial.invoke(cmd, wrong), {"ok": False, "error": "unavailable"})
            self.assertFalse(trial.invoke(cmd, params)["ok"])
            self.assertIsNone(trial.receipt)
            self.assertIsNone(trial.fixture)

    def test_no_arbitrary_commands(self):
        for name in ("alpha.history", "alpha.alerts", "alpha.ping", "device.guide", "lab.probe",
                     "alpha.context", "alpha.mark", "other", "", None):
            t = self.new_trial()
            t.arm()
            self.assertFalse(t.invoke(name, packet(self.grant, 0)[1])["ok"])
            self.assertEqual(t.progress, 0)

    def test_stage_order(self):
        for i in range(6):
            t = self.new_trial()
            t.arm()
            for j in range(i):
                self.assertTrue(t.invoke(*packet(self.grant, j))["ok"])
            self.assertFalse(t.invoke(*packet(self.grant, (i+1) % 6))["ok"])
            self.assertFalse(t.invoke(*packet(self.grant, i))["ok"])
            self.assertEqual(t.progress, i)

    def test_wrong_mark(self):
        for args in ({"ref": "B"}, {"ref": "C"}, {"mode": "cancelled"}, {"mode": "ignored"},
                     {"mode": "open"}, {"ref": "A\n"}, {"ref": "a"}):
            t = self.new_trial()
            t.arm()
            for i in range(3):
                self.assertTrue(t.invoke(*packet(self.grant, i))["ok"])
            name, p = packet(self.grant, 3)
            self.assertFalse(t.invoke(name, {**p, **args})["ok"])
            self.assertEqual(t.progress, 3)

    def test_repeat_mark_is_terminal(self):
        self.advance(4)
        self.assertFalse(self.trial.invoke(*packet(self.grant, 3))["ok"])
        self.assertEqual(self.trial.progress, 4)
        self.assertFalse(self.trial.invoke(*packet(self.grant, 4))["ok"])

    def test_parallel_double_click(self):
        self.advance(3)
        with ThreadPoolExecutor(4) as pool:
            outputs = list(pool.map(lambda _: self.trial.invoke(*packet(self.grant, 3)), range(4)))
        self.assertEqual(sum(r["ok"] for r in outputs), 1)
        self.assertEqual(self.trial.progress, 4)
        self.assertEqual(self.trial.terminal, "refused")

    def test_changed_result(self):
        r = self.advance(6)[-1]
        for record in (None, {}, dict(r, code="23YCD"), dict(r, receipt=str(uuid.uuid4())),
                       dict(r, raw="do not forward"), dict(r, messages=2.0), dict(r, items=[])):
            self.assertFalse(self.trial.match(record))
        self.grant = str(uuid.uuid4())
        next_trial = self.new_trial()
        next_trial.arm()
        for i in range(6):
            self.assertTrue(next_trial.invoke(*packet(self.grant, i))["ok"])
        self.assertFalse(next_trial.match(r))

    def test_deadline(self):
        self.advance(3)
        self.now = f.TTL
        self.assertFalse(self.trial.invoke(*packet(self.grant, 3))["ok"])
        self.assertIsNone(self.trial.fixture)

    def test_permissions_change(self):
        self.advance(4)
        self.owner = False
        self.assertFalse(self.trial.invoke(*packet(self.grant, 4))["ok"])
        self.assertIsNone(self.trial.fixture)

    def test_no_live_source(self):
        self.assertIsNone(self.trial.fixture.source.client)
        self.trial.fixture.source.client = object()
        self.assertFalse(self.trial.invoke(*packet(self.grant, 0))["ok"])

    def test_v6_approval_fails(self):
        self.advance(3)
        self.trial.fixture.tools.space_approve = lambda *a: False
        self.assertFalse(self.trial.invoke(*packet(self.grant, 3))["ok"])
        self.assertEqual(self.trial.progress, 3)

    def test_cannot_rearm(self):
        with self.assertRaises(ValueError):
            self.trial.arm()
        self.trial.close()
        with self.assertRaises(ValueError):
            self.trial.arm()
        for h in (None, "", "x"*64, "A"*64, "b"*63, "a"*64+"\n"):
            with self.assertRaises(ValueError):
                f.Trial(h, owned=lambda: True)

    def test_request_timeout(self):
        for limit in ("0", 0, -1, True):
            t = self.new_trial()
            t.arm()
            self.assertFalse(t.invoke(*packet(self.grant, 0), limit)["ok"])


class Delivery(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        self.assertFalse(attempts)

    async def exercise(self, mode):
        grant = str(uuid.uuid4())
        public, wire, jobs, current = [], [], [], []
        now = [0]

        async def fake_run(c, stop):
            current.append(c)
            c.registered.set()
            try:
                if mode == "unpaired":
                    c._on_unpaired()
                await stop.wait()
            finally:
                c.registered.clear()

        async def registered(c, timeout):
            await c.registered.wait()

        async def send(c, message):
            self.assertEqual(message["method"], "link.result")
            if mode == "lost" and len(wire) == 3:
                raise ConnectionError("private")
            wire.append(message)

        async def drive(c):
            if mode == "timeout":
                now[0] = f.TTL
                return
            if mode == "disconnect":
                c.registered.clear()
                return
            for n in range(6):
                cmd, params = packet(grant, n)
                frame = {"id": str(n+1), "method": "link.invoke", "command": cmd, "params": params}
                if mode == "bad_type":
                    frame["params"] = "not an object"
                if mode in ("meta", "mixed_origin"):
                    frame["taskId"] = "simulated-a" if mode == "meta" or n == 0 else "simulated-b"
                if mode == "fake_source":
                    frame.update(taskId="synthetic", source="synthetic")
                    frame["params"]["grant"] = str(uuid.uuid4())
                if mode == "concurrent":
                    c._handle(frame)
                c._handle(frame)
                await asyncio.gather(*list(c._tasks))
                if mode == "mixed_origin":
                    if n == 1:
                        return
                    continue
                if mode not in ("ok", "meta") and (mode != "lost" or n == 3):
                    return

        def ready(h):
            public.append(h)
            jobs.append(asyncio.create_task(drive(current[0])))

        with patch.object(link.LinkSession, "run", fake_run), \
                patch.object(link.LinkSession, "send", send), \
                patch.object(link.LinkSession, "wait_registered", registered), \
                patch.object(api, "fetch_vms_with_status", side_effect=AssertionError()), \
                patch.object(tr.vault, "load", side_effect=AssertionError()):
            try:
                stats = await asyncio.wait_for(tr.serve(link, record, "offline", f.sha(grant),
                                                        ready, allowed=lambda: True,
                                                        clock=lambda: now[0]), 3)
            finally:
                await asyncio.gather(*jobs)
                self.assertEqual(len(current), 1)
                self.assertFalse(current[0].registered.is_set())
        self.assertTrue(stats["closed"])
        self.assertEqual(len(public), 1)
        self.assertNotIn(grant, json.dumps(stats))
        self.assertNotIn(public[0], json.dumps(stats))
        self.assertEqual(len(wire), stats["sends"])
        return stats, wire, public[0], grant

    async def test_dispatch(self):
        s, wire, digest, grant = await self.exercise("ok")
        self.assertEqual((s["accepted"], s["sends"], s["marks"], s["reads"]), (6, 6, 2, 4))
        self.assertTrue(s["digest_checked"])
        self.assertEqual(s["task_field"], 0)
        result = wire[-1]["payload"]
        self.assertEqual(digest, f.sha(f.sha(grant)+"|"+result["receipt"]+"|"+result["code"]))

    async def test_transport_task_present(self):
        s, *_ = await self.exercise("meta")
        self.assertEqual(s["task_field"], 6)
        self.assertTrue(s["task_consistent"])
        self.assertNotIn("simulated-a", json.dumps(s))

    async def test_transport_task_changed(self):
        s, *_ = await self.exercise("mixed_origin")
        self.assertEqual((s["sends"], s["device"]), (1, "mixed_origin"))
        self.assertFalse(s["task_consistent"])

    async def test_lost_reply_on_mark(self):
        s, *_ = await self.exercise("lost")
        self.assertEqual((s["transport"], s["requests"], s["sends"], s["marks"]),
                         ("uncertain", 4, 3, 1))

    async def test_disconnect(self):
        s, *_ = await self.exercise("disconnect")
        self.assertEqual(s["accepted"], 0)

    async def test_timeout(self):
        s, *_ = await self.exercise("timeout")
        self.assertEqual((s["accepted"], s["device"]), (0, "expired"))

    async def test_unpaired(self):
        with self.assertRaises(ValueError):
            await self.exercise("unpaired")

    async def test_bad_input(self):
        for mode in ("concurrent", "bad_type", "fake_source"):
            s, *_ = await self.exercise(mode)
            self.assertEqual(s["sends"], 0)
            self.assertFalse(s["digest_checked"])
            if mode == "fake_source":
                self.assertEqual((s["task_field"], s["source_field"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
