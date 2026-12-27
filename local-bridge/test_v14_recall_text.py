"""Synthetic Alpha withdrawal notices received as ordinary message.new records."""
import unittest
from v14_privacy import Privacy, Unavailable


class TestRecallText(unittest.TestCase):
    def test_remove_display_name_before_inference(self):
        example_phone = "139" + "0" * 8
        for label in ("示例甲-QZ0000000-" + example_phone, "示例乙", "昵称附带测试口令"):
            with self.subTest(label=label):
                queries = []
                def model(text):
                    queries.append(text)
                    return [(len(text), text)]
                self.assertEqual(Privacy(model)('"'+label+'" 撤回了一条消息'), "有人撤回了一条消息")
                self.assertEqual(queries, ["有人撤回了一条消息"])

    def test_no_guess_about_quoted_changes(self):
        privacy = Privacy(lambda s: [(len(s), s)])
        for text in ('"示例甲" 撤回了一条消息，会议仍在南楼1203',
                     '更正，"示例甲" 撤回了一条消息',
                     '"示例甲" 撤回了一条消息\n明天按原计划上课',
                     '"明天改为十点" 是前一条消息',
                     '"甲"和"乙" 撤回了一条消息',
                     '"明天开会\n已取消" 撤回了一条消息'):
            with self.subTest(text=text):
                self.assertEqual(privacy(text), text)

    def test_recall_cannot_change_meaning_or_skip_model_failure(self):
        message = '"虚构同学" 撤回了一条消息'
        def unavailable(text):
            raise Unavailable("unfinished")
        for worker in (unavailable, lambda s: [(len(s), "明天会议取消")]):
            with self.assertRaises(Unavailable):
                Privacy(worker)(message)
