import json
from pathlib import Path
import tempfile
import unittest
from bridge import reply, tick


class BridgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "request-test.json"
        self.marker = self.root / "request-test.ready"
        self.out = self.root / "result-test.json"
        self.ack = self.root / "ack-test.txt"
        self.receipt = self.root / "verified-test.json"

    def test_roundtrip(self):
        self.src.write_text('{"id":"test","type":"search","keyword":"开会"}', encoding="utf-8-sig")
        tick(self.root)
        self.assertFalse(self.out.exists())
        self.marker.touch()
        tick(self.root)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(result["data"]["count"], 1)
        self.assertIn("302", result["data"]["items"][0]["text"])
        self.assertEqual(result["mode"], "mock")
        self.ack.write_text("incorrect")
        tick(self.root)
        self.assertFalse(self.receipt.exists())
        self.ack.write_text(result["check"] + "\n")
        tick(self.root)
        self.assertTrue(json.loads(self.receipt.read_text())["matched"])
        self.assertEqual(result, json.loads(self.out.read_text(encoding="utf-8")))

    def test_out_of_order(self):
        self.marker.touch()
        tick(self.root)
        self.assertFalse(self.out.exists())
        self.src.write_text('{"id":"test","type":"ping"}')
        tick(self.root)
        self.assertTrue(json.loads(self.out.read_text())["data"]["pong"])

    def test_reject(self):
        for req in [None, {}, {"id":"bad","type":"ping"}, {"id":"test","type":"send"},
                    {"id":"test","type":"ping","url":"external"}, {"id":"test","type":[]},
                    {"id":"test","type":"search","keyword":" "}, {"id":"test","type":"messages"}]:
            with self.assertRaises(ValueError):
                reply(req, "test")

    def test_oversize_and_recovery(self):
        self.src.write_bytes(b"x" * 4097)
        self.marker.touch()
        (self.root / "request-ok.json").write_text('{"id":"ok","type":"ping"}')
        (self.root / "request-ok.ready").touch()
        tick(self.root)
        self.assertFalse(json.loads(self.out.read_text())["ok"])
        self.assertTrue(json.loads((self.root / "result-ok.json").read_text())["ok"])

    def test_filters(self):
        self.assertEqual(len(reply({"id":"x","type":"sessions"}, "x")["sessions"]), 2)
        self.assertEqual(reply({"id":"x","type":"messages","talker":"class"}, "x")["count"], 2)
        self.assertEqual(reply({"id":"x","type":"search","keyword":"missing"}, "x")["count"], 0)

    def test_invalid_name(self):
        (self.root / "request-..bad.ready").touch()
        (self.root / "request-..bad.json").write_text('{}')
        tick(self.root)
        self.assertFalse(list(self.root.glob("result*")))


if __name__ == "__main__":
    unittest.main()
