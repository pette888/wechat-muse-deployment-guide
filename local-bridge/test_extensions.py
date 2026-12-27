"""Synthetic compatibility fixtures only. No network, account store or file access."""
from datetime import datetime
import unittest
from unittest.mock import Mock

from alpha_client import AlphaError, _params
from alpha_mcp import READ
from extensions import Extensions


class Fixture:
    account = "self"

    def __init__(self):
        self.log = []
        self.host = {"username": "self", "isSelf": True}
        self.contact = {"username": "room@chatroom", "avatarUrl": "https://example.org/avatar"}
        self.session = {"username": "room@chatroom", "sessionType": "group", "unreadCount": 2}
        self.media = "/api/v1/media/test1"
        self.messages = [{"id": str(i), "serverId": 100+i, "sender_id": "s", "text": "/api/v1/media/not-media",
                          "createTime": int(datetime(2024, 2, 29, 13, i).timestamp())}
                         for i in range(5, 0, -1)]
        self.messages[0].update(emojiUrl=self.media, videoThumbUrl=self.media,
                                appMessage={"title": "example"}, chatHistory=[{"text": "item"}])
        self.results = {
            "contacts": {"contacts": [self.contact]},
            "sessions": {"sessions": [self.session, {"username": "b", "sessionType": "official"}], "total": 42},
            "search": {"items": [{"conversation_id": "room@chatroom", "sender_id": "s"},
                                  {"conversation_id": "b", "sender_id": "q"}], "next_cursor": "more"},
            "messages": {"messages": self.messages, "hasMore": True, "nextOffset": 5},
            "sns_stats": {"count": 3},
            "sns_usernames": {"users": [self.host, "room"]},
            "sns_timeline": {"posts": [{"postId": 88, "articleThumbUrl": self.media,
                                        "media": [{"idx": 7, "type": "video", "url": self.media}]}]},
        }

    def verify(self):
        self.log.append("verify")

    def query(self, op, params):
        assert self.log[-1] == "verify"
        self.log.append((op, _params(op, params)))
        return self.results[op]


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.client = Fixture()
        self.ext = Extensions(self.client, self.client.verify)
        self.chat = {"username": "room@chatroom"}

    def run_tool(self, tool, **args):
        result = self.ext.call("wechat."+tool, args)
        self.assertEqual(result["source"], "http_extension")
        self.assertTrue(result["scope"])
        return result

    def test_schema_and_no_override(self):
        self.assertTrue(self.ext.names() <= READ)
        self.assertEqual(sum(".mobile." in n for n in self.ext.names()), 11)
        for name in self.ext.names():
            schema = self.ext.schema(name)["inputSchema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertTrue(set(schema["required"]) <= schema["properties"].keys())
            for field in ("account", "filepath", "url", "headers", "token", "command"):
                with self.assertRaisesRegex(AlphaError, "^BAD_REQUEST$"):
                    self.ext.call(name, {field: "x"})
        self.assertEqual(self.client.log, [])

    def test_invalid(self):
        for name, args in [
                ("chat.search_messages", {"query": "q", "offset": 2}),
                ("chat.search_messages", {"query": "q", "session_id": "s", "cursor": "c"}),
                ("chat.search_messages", {"query": "q", "keyword": "q"}),
                ("mobile.search_chat", {"query": "", "limit": 200}),
                ("mobile.get_overview", {"limit": True}),
                ("mobile.get_overview", {"limit": 201}),
                ("mobile.resolve_target", {"query": "q", "limit": 21}),
                ("moments.search_moments", {"usernames": ["a,b"]}),
                ("moments.search_moments", {"usernames": [{"account": "x"}]}),
                ("moments.search_moments", {"date": "2026-02-29"}),
                ("moments.search_moments", {"start_time": 101, "end_time": 100}),
                ("moments.search_moments", {"date": "2024-02-29", "start_time": 100}),
                ("moments.search_moments", {}),
                ("mobile.get_analytics", {"metric": "messages"}),
                ("mobile.get_analytics", {"metric": "sessions", **self.chat}),
                ("mobile.get_media_links", {"message_id": 1}),
                ("mobile.get_media_links", {"username": "file://local"}),
                ("mobile.get_media_links", {"username": "D:\\private"}),
                ("mobile.get_chat_context", {**self.chat, "before": 3}),
                ("chat.get_message_around", {**self.chat, "anchor_id": 1, "after": 51}),
                ("chat.get_message_raw", {**self.chat, "message_id": 2, "server_id": 10}),
                ("chat.get_message_raw", {**self.chat, "message_id": {}})]:
            with self.subTest(who=name, params=args), self.assertRaisesRegex(AlphaError, "^BAD_REQUEST$"):
                self.run_tool(name, **args)
        with self.assertRaisesRegex(AlphaError, "^UNSUPPORTED$"):
            self.run_tool("chat.send_text")
        self.assertEqual(self.client.log, [])

    def test_verify_and_scope(self):
        self.ext.verify = Mock(return_value=False)
        with self.assertRaisesRegex(AlphaError, "^VERIFY_FAILED$"):
            self.run_tool("mobile.get_overview")
        self.ext.verify = self.client.verify
        self.client.account = "other"
        with self.assertRaisesRegex(AlphaError, "^ACCOUNT_MISMATCH$"):
            self.run_tool("mobile.get_home_snapshot")
        self.assertEqual(self.client.log, ["verify"])

    def test_overview_and_lookup(self):
        overview = self.run_tool("mobile.get_overview")
        self.assertEqual(overview["sampleSize"], 2)
        self.assertEqual(overview["upstream"]["total"], 42)
        self.assertEqual((overview["unreadKnown"], overview["unreadUnknown"]), (2, 1))
        self.assertNotIn("sessions", overview)
        self.assertEqual(self.run_tool("mobile.get_home_snapshot")["sessions"][0], self.client.session)
        targets = self.run_tool("mobile.resolve_target", query="room")
        self.assertEqual(targets["publishers"], ["room"])
        self.assertEqual(targets["officials"][0]["username"], "b")
        self.assertTrue(self.run_tool("contacts.get_contact_profile", **self.chat)["found"])
        self.assertFalse(self.run_tool("contacts.get_contact_profile", username="unknown")["found"])
        self.assertTrue(self.run_tool("moments.get_self_info")["found"])
        self.client.results["sns_usernames"] = {"users": ["other"]}
        self.assertFalse(self.run_tool("moments.get_self_info")["found"])

    def test_search_and_enrichment(self):
        r = self.run_tool("mobile.search_context", query="a", cursor="b", session_type="group")
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["sampleSize"], 2)
        self.assertEqual(r["upstream"]["next_cursor"], "more")
        self.assertEqual(r["contacts"], [self.client.contact])
        self.assertEqual(r["sessions"], [self.client.session])
        self.assertEqual(self.client.log[1], ("search", {"keyword": "a", "cursor": "b", "limit": 20}))
        self.assertEqual(self.run_tool("chat.search_messages", query="a", sender_id="q")["count"], 1)
        self.assertEqual(self.run_tool("chat.list_search_senders", query="a")["bySender"], {"q": 1, "s": 1})
        r = self.run_tool("mobile.search_chat", session_id="u", keyword="a", offset=4)
        self.assertEqual(r["count"], 5)
        self.assertEqual(self.client.log[-1][0], "messages")
        self.assertEqual(self.client.log[-1][1]["talker"], "u")

    def test_unknown_types_are_not_private(self):
        self.client.results["sessions"]["sessions"].append({"username": "x", "sessionType": "private"})
        self.client.results["search"]["items"].extend([{"conversation_id": "x"}, {"conversation_id": "unknown"}])
        r = self.run_tool("chat.search_messages", query="x", session_type="private")
        self.assertEqual(r["items"], [{"conversation_id": "x"}])
        self.assertEqual(r["sampleSize"], 4)

    def test_nearby_and_missing(self):
        res = self.run_tool("mobile.get_chat_context", **self.chat, date="2024-02-29",
                            anchor_id=3, before=1, after=2)
        self.assertEqual([m["id"] for m in res["items"]], ["2", "3", "4", "5"])
        self.assertEqual(self.client.log[-1][1]["start"], "20240229")
        self.assertEqual(res["upstream"]["nextOffset"], 5)
        missing = self.run_tool("chat.get_message_around", **self.chat, anchor_id="unknown")
        self.assertFalse(missing["found"])
        self.assertFalse(missing["items"])
        bundle = self.run_tool("mobile.get_session_bundle", **self.chat, include_stats=True)
        self.assertEqual(bundle["stats"]["bySender"], {"s": 5})
        self.assertEqual(bundle["session"], self.client.session)
        self.assertEqual(bundle["profile"], self.client.contact)

    def test_stats_sample(self):
        self.client.messages.append({})
        r = self.run_tool("chat.get_daily_message_counts", **self.chat, month="2024-02")
        self.assertEqual(r["stats"], {"byDay": {"2024-02-29": 5}, "unknownTime": 1})
        self.assertEqual(self.client.log[-1][1]["end"], "20240229")
        self.assertTrue(r["upstream"]["hasMore"])
        m = self.run_tool("mobile.get_analytics", **self.chat, metric="messages")
        self.assertEqual(m["stats"]["unknownSender"], 1)
        self.assertEqual(self.run_tool("mobile.get_analytics", metric="moments")["stats"]["count"], 3)
        self.assertEqual(self.run_tool("mobile.get_analytics", metric="sessions")["sampleSize"], 2)

    def test_exact_messages(self):
        r = self.run_tool("chat.get_message_raw", **self.chat, message_id=1)
        self.assertEqual(r["message"]["id"], "1")
        for name in ("resolve_app_message", "resolve_chat_history"):
            result = self.run_tool("chat."+name, **self.chat, server_id=105)
            self.assertTrue(result["found"])
            self.assertFalse(self.run_tool("chat."+name, **self.chat, server_id=1)["found"])
        self.client.messages.append(self.client.messages[0])
        with self.assertRaisesRegex(AlphaError, "AMBIGUOUS_MATCH"):
            self.run_tool("chat.get_message_raw", **self.chat, server_id=105)

    def test_chat_media(self):
        for name in ("mobile.get_media_links", "media.get_avatar_url"):
            self.assertEqual(self.run_tool(name, **self.chat)["links"], [self.client.contact["avatarUrl"]])
        for name in ("mobile.get_media_links", "mobile.get_message_media_bundle",
                     "media.get_chat_emoji_url", "media.get_chat_video_thumb_url"):
            self.assertIn(self.client.media, self.run_tool(name, **self.chat, message_id=5)["links"])
            self.assertFalse(self.run_tool(name, **self.chat, server_id=104)["found"])
            self.assertEqual(self.client.log[-1][1]["media"], "true")

    def test_moments(self):
        for name in ("mobile.search_moments", "moments.search_moments"):
            self.assertEqual(len(self.run_tool(name, query="a", usernames=["x"])["items"]), 1)
            self.assertEqual(self.client.log[-1][1]["media"], "1")
        for name in ("mobile.get_media_links", "moments.get_media_url", "moments.get_remote_video_url"):
            self.assertEqual(self.run_tool(name, post_id="88", idx=7)["links"], [self.client.media])
            self.assertFalse(self.run_tool(name, post_id=88, idx=0)["found"])
            self.assertFalse(self.run_tool(name, post_id=87)["postMatched"])
        self.assertTrue(self.run_tool("moments.get_article_thumb_url", post_id=88)["found"])
        self.assertEqual(self.run_tool("moments.get_remote_video_url", post_id=88)["links"], [self.client.media])


if __name__ == "__main__":
    unittest.main()
