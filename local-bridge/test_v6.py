"""No network calls or actual accounts. All VM, message and device data are synthetic."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock
import uuid

import v6_direct as d
import v6_vault as vault
import v6_link as link
from digest import Digest


def profile():
    return dict(purpose="alpha-v6-simulation",node="gadget-123abc",vm="fake-vm",
                session=str(uuid.uuid4()),access="synthetic-example")


class Privacy(unittest.TestCase):
    def test_commands(self):
        self.assertEqual(set(d.specs()),{"alpha.ping","alpha.alerts","alpha.daily"})
        s=d.sample()
        self.assertFalse(s.invoke("alpha.daily",{})["ok"])
        self.assertIsNone(s.claim_notice())
        s.set_online(True)
        self.assertEqual(s.invoke("alpha.daily",{})["payload"]["flagged"],2)
        self.assertEqual(s.invoke("alpha.alerts",{})["payload"]["categories"],{"截止与提交":1,"会议与安排":1})
        self.assertTrue(s.claim_notice())
        self.assertIsNone(s.claim_notice())
        s.set_online(False)
        self.assertFalse(s.invoke("alpha.ping",{})["ok"])

    def test_deny_arguments(self):
        s=d.sample()
        s.set_online(True)
        for k,p in (("alpha.alerts",{"after":0}),("alpha.daily",None),("alpha.daily",[]),
                    ("alpha.alerts",{"account":"demo"}),("alpha.memory",{}),("file.read",{})):
            self.assertFalse(s.invoke(k,p)["ok"])
        self.assertFalse(s.invoke("alpha.ping",{},True)["ok"])
        self.assertFalse(s.queried.is_set())

    def test_rate(self):
        now=[0]
        s=d.Simulation(lambda:now[0])
        s.set_online(True)
        for _ in range(8):
            self.assertTrue(s.invoke("alpha.ping",{})["ok"])
        self.assertFalse(s.invoke("alpha.ping",{})["ok"])
        now[0]=60
        self.assertTrue(s.invoke("alpha.ping",{})["ok"])

    def test_projection(self):
        s=d.Simulation()
        s.snapshot([{"category":"secret"},{"category":[]},{"category":"紧急","sender":"secret"}]*20)
        s.set_online(True)
        self.assertEqual(s.invoke("alpha.alerts",{})["payload"]["categories"],{"紧急":6})
        self.assertNotIn("secret",s.claim_notice())

    def test_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            digest=Digest(Path(tmp)/"sample.sqlite")
            event={"event":"message.new","rawid":"fixture-id","sessionId":"fixture-room",
                   "sourceName":"fixture-user","timestamp":int(time.time()),"content":"会议 fixture-body"}
            self.assertTrue(digest.ingest(event))
            self.assertFalse(digest.ingest(event))
            self.assertFalse(digest.ingest(dict(event,rawid="other",content="会议 验证码 000000")))
            s=d.Simulation()
            s.set_online(True)
            s.snapshot(digest.query("alerts",{})["items"])
            self.assertEqual(s.invoke("alpha.daily",{})["payload"]["flagged"],1)
            self.assertNotIn("fixture",json.dumps([s.invoke(k,{}) for k in d.COMMANDS])+s.claim_notice())
            digest.ingest(dict(event,event="message.revoke"))
            self.assertFalse(digest.ingest(event))
            s.snapshot(digest.query("alerts",{})["items"])
            self.assertEqual(s.invoke("alpha.daily",{})["payload"]["flagged"],0)

    def test_wrong_profile(self):
        for field in ("purpose","node","vm","session","access","unexpected"):
            with self.assertRaises(ValueError):
                vault.validate(dict(profile(),**{field:" "}))
        entries=["a","b"]
        for preferred in ("","c"):
            with self.assertRaises(ValueError):
                vault.select(entries,preferred,str)
        self.assertEqual(vault.select(entries,"b",str),"b")

    def test_ack(self):
        r={"ok":True,"status":200,"response":{}}
        self.assertTrue(link.confirmed(r))
        for obj in (None,{},dict(r,status=401),dict(r,response=None),dict(r,ok=1)):
            self.assertFalse(link.confirmed(obj))

    def test_dpapi_local(self):
        if os.name!="nt":
            self.skipTest("Windows vault")
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"sample.dpapi"
            r=profile()
            vault.save(r,p)
            self.assertEqual(vault.load(p),r)
            self.assertNotIn(r["access"].encode(),p.read_bytes())
            with self.assertRaises(FileExistsError):
                vault.save(r,p)
            with self.assertRaises(ValueError):
                vault.protect(b"not a protected record",True)
