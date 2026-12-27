"""Isolated client tests. All socket calls must go through Fake HTTP connections."""
import io
import json
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

from alpha_client import Alpha, AlphaError

TEST_KEY = "x" * 35


class Response(io.BytesIO):
    status = 200

    def getheader(self, *args):
        return "text/event-stream; charset=utf-8"


class AlphaTests(unittest.TestCase):
    def setUp(self):
        hp = patch("alpha_client.http.client.HTTPConnection")
        self.http = hp.start()
        self.addCleanup(hp.stop)
        self.conn = self.http.return_value
        self.api = Alpha(TEST_KEY)
        self.api.account = "a&b"

    def answer(self, obj, status=200):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        r = Response(raw)
        r.status = status
        self.conn.getresponse.return_value = r
        return r

    def params(self, route):
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(self.http.call_args.args, ("127.0.0.1", 5031))
        self.assertNotIn(TEST_KEY, args[1])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TEST_KEY)
        url = urlsplit(args[1])
        self.assertEqual(url.path, "/api/v1/" + route)
        return parse_qs(url.query)

    def test_accounts(self):
        self.answer({"data": {"accounts": [{"accountId": "a", "displayName": "大号"},
                                            {"account_id": "b"}]}})
        self.assertEqual(self.api.accounts(), [{"id": "a", "name": "大号"}, {"id": "b", "name": "b"}])
        self.assertEqual(self.params("accounts"), {})
        self.answer({"accounts": [{"name":"missing"}]})
        with self.assertRaisesRegex(AlphaError, "BAD_RESPONSE"):
            self.api.accounts()

    def test_no_credential_or_account(self):
        for key in ["", "AA", "a"*257, TEST_KEY + "\r\n"]:
            with self.assertRaisesRegex(AlphaError, "INVALID_TOKEN"):
                Alpha(key)
        with self.assertRaisesRegex(AlphaError, "ACCOUNT_REQUIRED"):
            Alpha(TEST_KEY).query("sessions", {})
        self.http.assert_not_called()

    def test_no_send(self):
        for op, params in [
            ("send", {}), ("messages/send-text", {}), ("exports", {}),
            ("sessions", {"account":"b"}), ("messages", {"talker":"a", "media":"invalid"}),
            ("messages", {}), ("search", {"keyword":""}), ("contacts", {"limit":False}),
            ("members", {"talker":"a", "offset":-1}), ("sessions", {"order":"bad"}),
            ("messages", {"talker":"x", "start":"20260230"}),
            ("messages", {"talker":"x", "start":20261011, "end":20261010}),
            ("search", {"keyword": "x", "cursor": {"url": "http://localhost"}}),
        ]:
            with self.subTest(op=op, params=params), self.assertRaisesRegex(AlphaError, "BAD_REQUEST"):
                self.api.query(op, params)
        self.http.assert_not_called()

    def test_text_and_pagination(self):
        self.answer({"data":{"items":[{"localId":"45", "text":"中文", "access_token":"bad",
                       "mediaUrl":"/api/v1/media/opaque?access_token=private", "avatar":"photo", "content": TEST_KEY}]}, "nextOffset": 22})
        result = self.api.query("messages", {"talker":"a@chatroom", "start":"20260101",
                                            "end":20260101, "offset":2})
        self.assertEqual(result, {"items":[{"localId":"45", "text":"中文", "content":"[redacted]",
                                            "mediaUrl":"/api/v1/media/opaque", "avatar":"photo"}],
                                  "nextOffset":22})
        self.assertEqual(self.params("messages")["account"], ["a&b"])
        self.answer({"items":[], "next_cursor": "456"})
        self.assertEqual(self.api.query("search", {"keyword":"会议&account=bad", "cursor":"123"})["next_cursor"], "456")
        self.assertEqual(self.params("search")["keyword"], ["会议&account=bad"])
        self.answer({"members":[1,2,3]})
        r = self.api.query("members", {"talker":"x@chatroom", "limit":1, "offset":1})
        self.assertEqual(self.params("group-members")["chatroomId"], ["x@chatroom"])
        self.assertEqual((r["members"], r["nextOffset"]), ([2], 2))

    def test_status_codes(self):
        for status in (302, 401, 403, 409, 423, 504):
            r = self.answer({"error":TEST_KEY}, status)
            with self.assertRaisesRegex(AlphaError, "^HTTP_" + str(status) + "$"):
                self.api.accounts()
            self.assertTrue(r.closed)
        self.assertEqual(self.conn.request.call_count, 6)
        self.conn.request.side_effect = TimeoutError(TEST_KEY)
        with self.assertRaisesRegex(AlphaError, "^TIMEOUT$"):
            self.api.accounts()

    def test_invalid_and_large(self):
        for response in [b"{", b"null", b'{"ok":false}', b'{"data":NaN,"error":"bad"}']:
            self.answer(response)
            with self.assertRaisesRegex(AlphaError, "BAD_RESPONSE"):
                self.api.accounts()
        self.answer(b"1" * (32*1024*1024+1))
        with self.assertRaisesRegex(AlphaError, "TOO_LARGE"):
            self.api.accounts()

    def test_stream(self):
        r = self.answer(b": heartbeat\r\n\r\nevent: stream.ready\ndata: {}\n\n"
                        b'data: {"event":"message.new",\ndata: "rawid":"234","avatarUrl":"photo","token":"bad"}\n\n'
                        b'event: message.revoke\ndata: {"rawid":"234"}\n\n'
                        b'event: stream.error\ndata: {"code":"push.session_limit"}\n\n')
        s = self.api.stream(Event())
        self.assertEqual(next(s)["event"], "stream.ready")
        self.assertEqual(next(s), {"rawid":"234", "event":"message.new", "avatarUrl":"photo"})
        self.assertEqual(next(s)["event"], "message.revoke")
        self.assertEqual(next(s)["event"], "stream.error")
        with self.assertRaisesRegex(AlphaError, "STREAM_ERROR"):
            next(s)
        self.assertTrue(r.closed)
        self.assertEqual(self.params("push/messages"), {"accountId":["a&b"]})

    def test_wrong_account(self):
        self.answer(b'data: {"event":"message.new","accountId":"other"}\n\n')
        with self.assertRaisesRegex(AlphaError, "ACCOUNT_MISMATCH"):
            next(self.api.stream(Event()))


if __name__ == "__main__":
    unittest.main()
