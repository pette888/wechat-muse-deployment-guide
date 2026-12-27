import base64
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from alpha_client import AlphaError
from media_bridge import MediaBridge, CHUNK


class MediaTest(unittest.TestCase):
    def setUp(self):
        self.client = SimpleNamespace(account="demo&test", _token="z"*32)
        self.verify = Mock(return_value=True)
        self.media = MediaBridge(self.client, self.verify)
        self.addCleanup(self.media.close)
        fake = patch("media_bridge.http.client.HTTPConnection")
        self.conn = fake.start()
        self.addCleanup(fake.stop)

    def body(self, data, status=200, size=None):
        self.raw = io.BytesIO(data)
        resp = self.conn.return_value.getresponse.return_value
        resp.status = status
        resp.read.side_effect = self.raw.read
        resp.getheader.side_effect = {"Content-Type":"video/mp4; a=b", "Content-Length":size}.get

    def test_pages(self):
        payload = b"a" * (CHUNK*2+12)
        self.body(payload, size=str(len(payload)))
        obj = {"rows":[{"mediaUrl":"http://localhost:5031/api/v1/media/movie?access_token=no",
                        "local_path":"sensitive","mediaLocalPath":"sensitive"}]}
        result = self.media.replace(obj)
        self.assertNotIn("sensitive",str(result))
        self.assertNotIn("access_token",str(result))
        ref = result["rows"][0]["mediaUrl"]
        args = {"ref":ref}
        page = self.media.fetch(args)
        self.assertEqual(page["total"],len(payload))
        self.assertEqual(page["mime"],"video/mp4")
        self.assertEqual(self.raw.tell(),CHUNK+1)
        self.assertEqual(page,self.media.fetch(args))
        with self.assertRaisesRegex(AlphaError,"MEDIA_OFFSET"):
            self.media.fetch(dict(args,offset=123))
        out = base64.b64decode(page["base64"])
        while page["hasMore"]:
            page = self.media.fetch(dict(args,offset=page["nextOffset"]))
            out += base64.b64decode(page["base64"])
        self.assertEqual(payload,out)
        self.verify.assert_called_once()
        self.conn.assert_called_once_with("127.0.0.1",5031,timeout=25)
        req = self.conn.return_value.request.call_args
        self.assertEqual(req.args,("GET","/api/v1/media/movie?account=demo%26test"))
        self.assertEqual(req.kwargs["headers"]["Authorization"],"Bearer "+self.client._token)
        self.conn.return_value.close.assert_called_once()

    def test_route(self):
        self.body(b"0"*CHUNK)
        for uri in ("/api/v1/media/by-md5/"+"0"*32, "/api/v1/media/proxy/xyz",
                    "http://127.0.0.1:5031/api/v1/media/MG_17-812="):
            ref = self.media.replace(uri)
            self.assertTrue(ref.startswith("alpha-media:"))
            self.raw.seek(0)
            page = self.media.fetch({"ref":ref})
            self.assertFalse(page["hasMore"])
            self.assertEqual(page["total"],CHUNK)
        self.raw.seek(0)
        self.media.fetch({"md5":"b"*32})
        self.assertIn("by-md5/"+"b"*32,self.conn.return_value.request.call_args.args[1])
        self.raw.seek(0)
        self.media.fetch({"ref":ref,"format":"wav"})
        self.assertIn("format=wav",self.conn.return_value.request.call_args.args[1])
        self.assertEqual(self.verify.call_count,5)

    def test_reject(self):
        for invalid in ("http://localhost:7777/api/v1/media/123",
                        "//example.com/api/v1/media/proxy/a","/api/v1/media/../abc",
                        "/api/v1/media/%2e%2e","/api/v1/media/proxy/x/y",
                        "/api/v1/media/a\r\nwww.evil.org","/api/v1/media/by-md5/abc",
                        r"C:\folder\file.png", "file:///etc/hosts"):
            self.assertEqual(self.media.replace(invalid),"[redacted]")
        for params in ({},{"url":"/api/v1/media/123"},{"md5":"z"*32},{"ref":1},
                       {"ref":"http://localhost:5031/api/v1/media/abc"},{"ref":"alpha-media:"+"e"*32},
                       {"md5":"0"*32,"offset":True},{"md5":"0"*32,"format":"wav"},
                       {"md5":"0"*32,"ref":"x"},{"md5":"0"*32,"offset":CHUNK}):
            with self.assertRaises(AlphaError):
                self.media.fetch(params)
        self.conn.assert_not_called()

    def test_errors(self):
        ref = self.media.replace("/api/v1/media/test")
        self.verify.return_value = False
        with self.assertRaisesRegex(AlphaError,"ALPHA_UNVERIFIED"):
            self.media.fetch({"ref":ref})
        self.conn.assert_not_called()
        self.verify.return_value = True
        self.body(b"secret",302)
        with self.assertRaisesRegex(AlphaError,"HTTP_302"):
            self.media.fetch({"ref":ref})
        self.conn.return_value.request.assert_called_once()
        self.body(b"ab",size="100")
        with self.assertRaisesRegex(AlphaError,"MEDIA_TRUNCATED"):
            self.media.fetch({"ref":ref})
        self.client.account = "another"
        with self.assertRaisesRegex(AlphaError,"ACCOUNT_MISMATCH"):
            self.media.fetch({"ref":ref})

    def test_inline_and_limits(self):
        with patch("media_bridge.MAX_REFS",2), patch("media_bridge.MAX_INLINE",10):
            ref = self.media.inline("YWJj","image/png")
            self.assertEqual(self.media.replace({"images":[ref]})["images"], [ref])
            self.assertEqual(self.media.replace("alpha-media:"+"1"*32),"[redacted]")
            with self.assertRaises(AlphaError):
                self.media.inline("not-url","text/html")
            with self.assertRaises(AlphaError):
                self.media.inline("a"*16,"image/png")
            self.assertEqual(self.media.fetch({"ref":ref})["base64"],"YWJj")
            self.media.replace("/api/v1/media/other")
            self.media.replace("/api/v1/media/extra")
            with self.assertRaisesRegex(AlphaError,"MEDIA_EXPIRED"):
                self.media.fetch({"ref":ref})
        self.conn.assert_not_called()

    def test_unknown_size_and_timeout(self):
        self.body(b"0"*(2*CHUNK))
        ref = self.media.replace("/api/v1/media/xyz")
        first = self.media.fetch({"ref":ref})
        self.assertIsNone(first["total"])
        with patch("media_bridge.IDLE",0):
            with self.assertRaisesRegex(AlphaError,"MEDIA_OFFSET"):
                self.media.fetch({"ref":ref,"offset":first["nextOffset"]})
        self.conn.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
