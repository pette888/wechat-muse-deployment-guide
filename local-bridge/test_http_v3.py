"""HTTP V3 contract tests. No network connection, personal data or live token."""
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from alpha_client import Alpha, AlphaError, HTTP_OPS, _clean
from test_alpha_client import Response, TEST_KEY


class HttpV3Tests(unittest.TestCase):
    def setUp(self):
        factory = patch("alpha_client.http.client.HTTPConnection")
        self.http = factory.start()
        self.addCleanup(factory.stop)
        self.conn = self.http.return_value
        self.api = Alpha(TEST_KEY)
        self.api.account = "local"

    def request(self, op, params, expected_path, response=None):
        self.conn.getresponse.return_value = Response(json.dumps(response or {"ok":True}).encode())
        result = self.api.query(op, params)
        self.http.assert_called_with("127.0.0.1", 5031, timeout=155)
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args[0], "GET")
        url = urlsplit(args[1])
        self.assertEqual(url.path, "/api/v1/" + expected_path)
        self.assertNotIn(TEST_KEY, args[1])
        self.assertEqual("Authorization" in kwargs["headers"], op != "health")
        self.assertIn(op, HTTP_OPS)
        return result, {k:v[0] for k,v in parse_qs(url.query).items()}

    def test_extended_queries(self):
        for op, params, route, fields in [
                ("health", {}, "health", {}),
                ("export_formats", {}, "exports/formats", {}),
                ("push_status", {}, "push/status", {"accountId":"local"}),
                ("sns_usernames", {}, "sns/usernames", {"account":"local"}),
                ("sns_stats", {"start":20260101}, "sns/export/stats", {"start":"20260101"}),
                ("sns_timeline", {"usernames":["x","y"], "media":1, "limit":200},
                 "sns/timeline", {"media":"1","usernames":"x,y","limit":"200"}),
                ("sessions", {"limit":200}, "sessions", {"limit":"200"}),
                ("contacts", {"usernames":"a,b"}, "contacts", {"usernames":"a,b"}),
                ("messages", {"username":"x", "media":True, "limit":10000},
                 "messages", {"media":"true", "limit":"10000", "talker":"x"}),
                ("messages", {"session_id":"x", "keyword":"通知", "media":True, "limit":128},
                 "messages", {"keyword":"通知", "limit":"128"}),
                ("members", {"talker":"a", "includeMessageCounts":True},
                 "group-members", {"chatroomId":"a", "includeMessageCounts":"true"}),
                ("search", {"query":"x", "group_by_conversation":True, "cursor":"123"},
                 "search", {"keyword":"x", "group_by_conversation":"true", "cursor":"123"})]:
            with self.subTest(op=op):
                _, actual = self.request(op, params, route)
                for key, value in fields.items():
                    self.assertEqual(actual[key], value)

    def test_chatlab_pagination(self):
        page = {"hasMore":True, "nextCursor":"opaque"}
        rows, params = self.request("chatlab_sessions", {"limit":10000,"cursor":"prior"},
                                    "sessions", {"page":page})
        self.assertEqual(params["format"], "chatlab")
        self.assertEqual(params["cursor"], "prior")
        self.assertEqual(rows["page"], page)
        sync = {"hasMore":True,"nextSince":1800000000}
        rows, params = self.request("chatlab_messages", {"session_id":"a@chatroom", "limit":5000,
                                    "since":0,"end":1800000000}, "sessions/a%40chatroom/messages",
                                    {"sync":sync})
        self.assertEqual(params["since"], "0")
        self.assertEqual(rows["sync"], sync)

    def test_batch(self):
        names = ["wxid_%04d" % n for n in range(2000)]
        self.conn.getresponse.return_value = Response(b"[]")
        self.api.query("contacts", {"usernames":names})
        args, kw = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/api/v1/contacts"))
        self.assertEqual(json.loads(kw["body"])["usernames"], names)

    def test_forbidden_and_bounds(self):
        for op, p in [("sns_export",{}), ("media_proxy",{}), ("exports",{}),
                      ("push_status",{"accountId":"x"}), ("chatlab_sessions",{"limit":10001}),
                      ("chatlab_messages",{"talker":"../accounts"}),
                      ("chatlab_messages",{"talker":"%2e%2faccounts"}),
                      ("chatlab_messages",{"talker":"x", "since":20, "end":19}),
                      ("chatlab_messages",{"talker":"x", "limit":5001}),
                      ("messages",{"talker":"x","media":True,"keyword":"a","limit":129}),
                      ("messages",{"talker":"x","username":"y"}),
                      ("messages",{"talker":"x","limit":10001}),
                      ("sessions",{"limit":201}), ("search",{"keyword":"ab","query":"ab"}),
                      ("contacts",{"usernames":["a"]*2001}),
                      ("sns_timeline",{"usernames":["a"]*101}),
                      ("sns_timeline",{"media":3}), ("sns_timeline",{"limit":201}),
                      ("sns_stats",{"outputDir":"D:/"}), ("members",{"talker":"x","includeMessageCounts":[]})]:
            with self.subTest(op=op), self.assertRaisesRegex(AlphaError, "BAD_REQUEST"):
                self.api.query(op, p)
        self.http.assert_not_called()

    def test_keep_business_fields(self):
        row = {"raw":"<xml><title>test?</title></xml>", "rawContent":"hello?",
               "quote":{"url":"https://example.test/a?x=123&y=5", "fileName":"a.md"},
               "media":[{"url":"/api/v1/media/opaque?format=wav"}], "avatarUrl":"portrait"}
        self.assertEqual(_clean(row, TEST_KEY), row)

    def test_private(self):
        key = TEST_KEY + "/?"
        row = {"debug":quote(key, safe=""), "debug2":key,
               "credentials":{"session":"bad"}, "aes_key":"bad", "access_token":"bad",
               "rawXml":'<img cdnthumbAesKey="bad"/>', "text":'&lt;key&gt;bad&lt;/key&gt;',
               "raw":'<node><clientSecret>bad</clientSecret></node>', "data":"bearer bad",
               "token":"bad", "nested":[{"cookie":"bad", "mediaKey":"bad"}],
               "mediaUrl":"/api/v1/media/x?access_token=bad&format=wav&token=bad",
               "link":"https://example.test/?query=1&access%5Ftoken=bad"}
        result = _clean(row, key)
        self.assertEqual(result["mediaUrl"], "/api/v1/media/x?format=wav")
        self.assertEqual(result["link"], "https://example.test/?query=1")
        self.assertNotIn("bad", str(result))
        self.assertNotIn(TEST_KEY, str(result))

    def test_headers_and_embedded_query(self):
        headers = ["Authorization: Basic bad", "Authorization:\tBearer\tbad",
                   "Cookie: a=bad; b=bad", "Bearer\tbad", '<img snsKey="bad"/>',
                   "&#60;secret&#62;bad&#60;/secret&#62;"]
        self.assertNotIn("bad", str(_clean(headers, TEST_KEY)))
        text = "https://example.test/?token=bad&x=1&sig=bad#frag ok?"
        self.assertEqual(_clean(text, TEST_KEY), "https://example.test/?x=1#frag ok?")


if __name__ == "__main__":
    unittest.main()
