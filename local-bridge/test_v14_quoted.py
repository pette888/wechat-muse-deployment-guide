"""Short unpunctuated utterances still require an exact, verified model response."""
import unittest
from unittest.mock import Mock
from v14_privacy import Privacy,Unavailable


class Quoted(unittest.TestCase):
    def test_multiline_separator_loss_requires_a_verified_second_pass(self):
        text = "会议取消，请勿前往。\n新通知另发！"
        for char in ("\n","，","。","！"):
            wrapped = "内容为「"+text+"」。"
            worker = Mock(side_effect=[[(len(text),text.replace(char,"",1))],[(len(wrapped),wrapped)]])
            self.assertEqual(Privacy(worker)(text),text)
            self.assertEqual([c.args[0] for c in worker.call_args_list],[text,wrapped])

    def test_multiline_retry_cannot_rewrite_or_discard_a_mask(self):
        text = "请找小宁核对。\n答辩延期。"
        first = text.replace("\n","")
        for second in (first,text.replace("延期","照常"),"已隐藏",""):
            worker = Mock(side_effect=[[(len(text),first)],[(len(text)+6,"内容为「"+second+"」。")]])
            with self.assertRaises(Unavailable):
                Privacy(worker)(text)
            self.assertEqual(worker.call_count,2)
        masked = text.replace("小宁","[private_person_1]")
        worker = Mock(side_effect=[[(len(text),first)],[(len(text)+6,"内容为「"+masked+"」。")]])
        self.assertEqual(Privacy(worker)(text),masked)
        for wrong in (masked.replace("\n",""),text.replace("延",""),text.replace("。",""),""):
            worker = Mock(return_value=[(len(text),wrong)])
            with self.assertRaises(Unavailable):
                Privacy(worker)(text)
            worker.assert_called_once()

    def test_multiline_retry_keeps_deterministic_privacy(self):
        text = "口令是碧海星辰。\n明天不要来！"
        worker = Mock(side_effect=[[(len(text),text.replace("\n",""))],[(len(text)+6,"内容为「"+text+"」。")]])
        self.assertEqual(Privacy(worker)(text),"口令是[secret_1]。\n明天不要来！")

    def test_rewritten_chinese_retry_requires_exact_wrapper(self):
        for original,first in (("嗯嗯嗯","嗯嗯"),("明天组会取消别过来","明天组会取消别过去"),
                               ("刚才发的原通知已经改期了","刚才的原通知已经改期了")):
            template = "内容为「"+original+"」。"
            worker = Mock(side_effect=[[(len(original),first)],[(len(template),template)]])
            self.assertEqual(Privacy(worker)(original),original)
            self.assertEqual([c.args[0] for c in worker.call_args_list],[original,template])

    def test_recovered_masks_use_the_original_offsets(self):
        text = "答辩前找小程核对"
        worker = Mock(side_effect=[[(len(text),"答辩前找小陈核对")],
                          [(len(text)+6,"内容为「答辩前找[private_person_1]核对」。")]])
        self.assertEqual(Privacy(worker)(text),"答辩前找[private_person_1]核对")

    def test_damaged_or_rewritten_wrapper_stays_pending(self):
        text = "不用去了"
        for retry in ([(10,"照常去吧")],[(10,"内容为「需要去了」。")],
                      [(9,"内容为「不用去了」。")],[(10,"内容为「不用去了」")],
                      [(10,"内容为「[unknown_1]去了」。")],[(4,"内容为「"),(6,"不用去了」。")]):
            worker = Mock(side_effect=[[(4,"要去的")],retry])
            with self.assertRaises(Unavailable):
                Privacy(worker)(text)
            self.assertEqual(worker.call_count,2)

    def test_tagged_malformed_or_partial_answer_cannot_be_downgraded_by_a_retry(self):
        for first in ([(5,"和[private_person_1]聊天")],[(5,"找[unknown_1]回家")],
                      [(5,"[secret_1]和[secret_2]")],[(5,"")],[(5,None)],
                      [(3,"不全")],[(5,"已脱敏")],Unavailable("unfinished")):
            worker = Mock(side_effect=[first])
            with self.assertRaises(Unavailable):
                Privacy(worker)("甲和乙和丙")
            self.assertEqual(worker.call_count,1)

    def test_unchanged_or_already_masked_is_a_single_pass(self):
        for answer in ("请找小陈","请找[private_person_1]"):
            worker = Mock(return_value=[(4,answer)])
            self.assertEqual(Privacy(worker)("请找小陈"),answer)
            worker.assert_called_once_with("请找小陈")
