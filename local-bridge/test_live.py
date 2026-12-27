import json
import time
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from live import Service, Digest, AlphaError


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api = Mock(account="fake")
        self.events = []
        self.svc = Service(self.api, Digest(self.root / "notes.db"), self.root,
                           Mock(), lambda kind, **kw:self.events.append(kind))
        self.svc.started -= 1

    def request(self,rid,op,**kw):
        doc = {"id":rid,"type":op,**kw}
        a=self.root / ("request-"+rid+".json")
        a.write_text(json.dumps(doc, ensure_ascii=False),encoding="utf8")
        b=a.with_suffix(".ready")
        b.touch()
        return a,b,self.root/("result-"+rid+".json")

    def ask(self,*args,**kw):
        _,_,result=self.request(*args,**kw)
        self.svc.scan()
        return json.loads(result.read_text(encoding="utf8"))

    def test_select(self):
        self.api.query.return_value={"items":[{"text":"模拟排课"}]}
        result=self.ask("id01","search",keyword="排课",limit=1)
        self.assertEqual(result["data"]["items"][0]["text"],"模拟排课")
        self.assertEqual(result["mode"],"live")
        self.svc.scan()
        self.api.query.assert_called_once_with("search",{"keyword":"排课","limit":1})

    def test_digest_status_only_published_file_replies_without_credentials(self):
        self.svc.store.query("daily",{})
        self.assertEqual(self.svc.status()["digestReads"],{})
        self.assertTrue(self.ask("notice111","alerts",after=0)["ok"])
        self.svc.scan()
        reads=self.svc.status()["digestReads"]
        self.assertEqual(reads["alerts"]["calls"],1)
        self.assertEqual(reads["alerts"]["count"],0)
        self.assertTrue(self.ask("day111","daily")["ok"])
        self.assertTrue(self.ask("memo111","memory",keyword="不应存储关键词")["ok"])
        self.assertFalse(self.ask("wrong111","alerts",after=-1)["ok"])
        latest=self.svc.status()["digestReads"]
        self.assertEqual(reads["alerts"]["calls"],1)
        self.assertEqual(latest["alerts"]["calls"],2)
        self.assertEqual(latest["alerts"]["success"],1)
        self.assertFalse(latest["alerts"]["ok"])
        self.assertEqual(latest["daily"]["total"],0)
        for value in ("不应存储关键词","notice111","day111","wrong111","check","after"):
            self.assertNotIn(value,str(latest))

    def test_reject(self):
        for key,op,fields in [("e1","sessions",dict(account="hijack")),("e2","send",{}),
                              ("e3","ping",dict(url="bad")),("e4","alerts",dict(after=-1))]:
            self.assertFalse(self.ask(key,op,**fields)["ok"])
        self.api.query.assert_not_called()

    def test_listener(self):
        self.svc.verify.side_effect=AlphaError("OWNER")
        self.assertEqual(self.ask("a","messages",talker="t")["error"],"OWNER")
        self.api.query.assert_not_called()
        self.assertTrue(self.ask("b","ping")["data"]["pong"])

    def test_order(self):
        a,b,result=self.request("j","sessions")
        os.utime(a,(1,1))
        self.svc.scan()
        self.assertFalse(result.exists())
        self.api.query.assert_not_called()

    def test_stream(self):
        def source(stop):
            yield {"event":"stream.ready"}
            d=dict(event="message.new",rawid="7",content="周五开会",sourceName="模拟组",
                sessionId="group1",timestamp=int(time.time()))
            yield dict(d,rawid="8",accountId="another")
            yield d
            yield d
            stop.set()
        self.api.stream.side_effect=source
        self.svc.stream()
        self.svc.stop.clear()
        self.assertEqual(self.events,["alert"])
        self.assertEqual(self.ask("b","daily")["data"]["important"],1)
        self.assertEqual(self.ask("c","memory",keyword="开会")["data"]["count"],1)
        self.assertEqual(self.ask("d","alerts",after=0)["data"]["count"],1)
        self.svc.store.ingest(dict(rawid="7",event="message.revoke"))
        self.assertEqual(self.ask("e","daily")["data"]["total"],0)

    def test_reconnect(self):
        self.svc.stop=Mock()
        self.svc.stop.is_set.return_value=False
        self.svc.stop.wait.side_effect=[False,True]
        self.api.stream.side_effect=AlphaError("OFFLINE")
        self.svc.stream()
        self.assertEqual(self.api.stream.call_count,2)
        self.assertEqual(self.svc.stream_state, "OFFLINE")

    def test_bad_payload(self):
        self.api.query.side_effect=RuntimeError("secret")
        self.assertEqual(self.ask("s","sessions")["error"], "LOCAL_ERROR")
        self.api.query.side_effect=None
        self.api.query.return_value={"text":"x"*110000}
        self.assertEqual(self.ask("r","sessions")["error"], "REDUCE_LIMIT")

    def test_temp(self):
        self.ask("temp","ping")
        p=self.root/"result-temp.json"
        os.utime(p,(1,1))
        self.svc.expire()
        self.assertFalse(p.exists())
        self.assertTrue((self.root/"request-temp.json").exists())


if __name__=="__main__":
    unittest.main()
