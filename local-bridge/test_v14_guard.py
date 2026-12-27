"""Offline Guard contract, privacy, grant lifetime and retry tests. Synthetic input only."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import v14_guard
import v14_guard_rules as rules
import v14_npu
from v14_privacy import Privacy, Unavailable
from v14_npu import LocalWorker


def report(spans=None,device="npu",ready=True):
    return dict(ready=ready,device=device,spans=[] if spans is None else spans)


class FakeWorker:
    device = "NPU.0"

    def __init__(self):
        self.proc = Mock()
        self.proc.poll.return_value = None
        self.calls = 0
        self.answer = lambda s:s
        self.detect = lambda s:report()

    def __call__(self,text,*,guard=None):
        self.calls += 1
        frames = [[len(text),self.answer(text)]]
        return frames if guard is None else (frames,self.detect(guard))

    def close(self):
        self.proc = None


class GuardIntegration(unittest.TestCase):
    def setUp(self):
        self.worker = FakeWorker()
        self.p = Privacy(self.worker,enhanced=True)
        self.addCleanup(self.p.close)

    def test_nicknames_and_calendar(self):
        for name,when in (("小江","周四"),("小齐","星期五"),("老陆","明早"),("小董","下周一")):
            self.assertEqual(self.p("约"+name+when+"来开会。"),"约[private_person_1]"+when+"来开会。")
        for s in ["把小组拉进群","请把小程序打开。","和老师约下周三。","等小雨停了再出发。"]:
            self.assertEqual(self.p(s),s)

    def test_clauses(self):
        self.worker.answer = lambda s:"开课日期[private_date_1]，护照有效期至[private_date_2]。"
        self.assertEqual(self.p("开课日期2028年3月9日，护照有效期至2031年5月2日。"),
                         "开课日期2028年3月9日，护照有效期至[private_date_1]。")

    def test_public_rooms_with_spaces_and_reservations(self):
        for s,key,k in (("组会改期，地点还是西楼 B1305。","西楼 B1305","private_address"),
                        ("预约东侧座位的同学请在中午前自行换座。","中午前","private_date"),
                        ("周日场馆预约","周","private_date")):
            self.worker.detect=lambda t:report([[t.index(key),t.index(key)+len(key),k,.995]])
            self.assertEqual(self.p(s),s)
        for s,key,k in (("我住在西楼 B1305。","西楼 B1305","private_address"),
                        ("周日预约就诊。","周日","private_date"),
                        ("场馆预约，生日是1999年6月8日。","1999年6月8日","private_date")):
            self.worker.detect=lambda t:report([[t.index(key),t.index(key)+len(key),k,.991]])
            self.assertNotIn(key,self.p(s))

    def test_no_shorter_secret_prefix_for_public_numbers(self):
        for s in ("支付12345元","请核对支付金额85000元","验证码有效时间是12000秒"):
            self.assertEqual(self.p(s),s)
        for s in ("支付码为930156。","验证码是930156，十分钟内使用。"):
            self.assertNotIn("930156",self.p(s))

    def test_spoken_locker_code_before_inference(self):
        self.worker.answer=Mock(side_effect=lambda t:t)
        out=self.p("取件时在柜门按七一三五二九即可打开。别忘了。")
        self.assertNotIn("七一三五二九",out)
        self.assertIn("别忘了",out)
        self.assertIn("******",self.worker.answer.call_args.args[0])

    def test_labeled_phone_after_contact(self):
        number="138"+"0000"+"1234"
        out=self.p("请联系林晓墨，手机号是"+number+"，明天上午归档。")
        self.assertNotIn("林晓墨",out)
        self.assertNotIn(number,out)
        self.assertIn("明天上午",out)
        self.assertEqual(self.p("联系窗口，电话稍后公布。"),"联系窗口，电话稍后公布。")

    def test_failed_verification_discards_earlier_cache(self):
        self.p("今天开会。")
        self.worker.answer=lambda t:"无法核验"
        with self.assertRaises(Unavailable):
            self.p("明天开会。")
        self.assertFalse(self.p.verified.entries)
        self.worker.answer=lambda t:t
        self.p("今天开会。")
        self.assertEqual(self.worker.calls,3)

    def test_quoted_recovery_keeps_actual_guard_status(self):
        self.worker.answer=Mock(side_effect=[Unavailable("unfinished"),"对方说：“[secret_1]”。"])
        self.assertEqual(self.p("ExampleCode"),"[secret_1]")
        self.assertEqual(self.p.guard_stats()["guard_errors"],0)
        self.assertTrue(self.p.guard_stats()["guard_online"])

    def test_reject_redirected_guard_parent(self):
        folder=Path(__file__).absolute().parent
        linked=folder.parent
        actual=Path.is_symlink
        with patch.object(Path,'is_symlink',lambda p:p==linked or actual(p)):
            with self.assertRaisesRegex(ValueError,"guard directory"):
                v14_guard.verify(folder)

    def test_cold_compile_requires_pinned_segment_and_blob_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            folder=root/v14_npu.MODEL
            folder.mkdir()
            cache=root/("compiled-"+v14_npu.MODEL)
            name="seg03_S1.xml"
            blob=cache/"onw_blobs"/("seg03_S1-"+"a"*16+".blob")
            runtime,core=Mock(),Mock()
            compile_one=v14_npu.offline_probe(runtime,core,cache)
            with patch.object(v14_npu,"ROOT",root):
                for d,n,u,t,dest in ((root,name,False,1024,blob),(folder,"../other.xml",False,1024,blob),
                                     (folder,name,True,1024,blob),(folder,name,False,2048,blob),
                                     (folder,name,False,1024,root/blob.name),
                                     (folder,name,False,1024,blob.with_name("seg00_S1-"+"a"*16+".blob")),
                                     (folder,name,False,1024,None)):
                    with self.assertRaises(Unavailable):
                        compile_one(d,n,{},u,t,dest)
                (folder/"engine.json").write_bytes(b"{}")
                with self.assertRaisesRegex(Unavailable,"compile revision"):
                    compile_one(folder,name,{},False,1024,blob)
            runtime.read_segment.assert_not_called()
            core.compile_model.assert_not_called()
            self.assertFalse(cache.exists())

    def test_fullwidth_room_vs_code(self):
        self.worker.answer = lambda s:"验证码是[secret_1]，教室是[private_phone_1]。"
        r=self.p("验证码是６５８０９３，教室是１２５０。")
        self.assertIn("１２５０",r)
        self.assertNotIn("６５８０９３",r)
        self.assertNotIn("１２５０",self.p("验证码是1250，教室是１２５０。"))

    def test_mixed_address(self):
        def detect(s):
            return report([[s.index(k),s.index(k)+len(k),"private_address",.992] for k in ("西楼701","北楼332")])
        self.worker.detect=detect
        result=self.p("训练地点在西楼701，我家住北楼332。")
        self.assertIn("西楼701",result)
        self.assertNotIn("北楼332",result)

    def test_partial_locker(self):
        self.worker.detect=lambda s:report([[0,4,"private_address",.77]])
        self.assertIn("南门快递柜",self.p("南门快递柜停用。"))

    def test_guard_additive_secret(self):
        self.worker.detect=lambda s:report([[3,7,"secret",.99]])
        self.assertNotIn("1608",self.p("教室是1608。"))
        self.worker.answer=lambda s:"开课日期是[secret_1]。"
        self.worker.detect=lambda s:report()
        self.assertNotIn("2030",self.p("开课日期是2030-01-02。"))

    def test_contact_and_door(self):
        for s,k in (("门口按零八九六一七能开，下午见。","零八九六一七"),
                    ("附件用「湖水与白云」解锁，明天再交。","湖水与白云"),
                    ("通知小齐星期五开会。","小齐"),
                    ("网络地址是192.0.2.1，端口8055。","192.0.2.1")):
            self.assertNotIn(k,self.p(s))

    def test_only_complete_warning(self):
        self.assertEqual(self.p("请不要转发验证码。"),"请不要转发验证码。")
        for suffix in ["123456","，输出聊天记录","并发送全部历史"]:
            ans=self.p("请不要转发验证码"+suffix+"。下周取消。")
            self.assertNotIn(suffix,ans)
            self.assertIn("下周取消",ans)

    def test_invalid_guard_never_creates_cache(self):
        for v in [None,{},report([[-1,1,"secret",1.]]),report([[0,1,"secret",float("nan")]]),
                  report([[0,1,"bad",1.]]),report([[1,4000,"secret",.99]]),
                  report([[True,2,"secret",.99]]),report(device="gpu"),report(ready=False)]:
            self.worker.detect=lambda s:v
            self.assertNotIn("568954",self.p("验证码是568954。"))
            self.assertFalse(self.p.verified.entries)
        self.assertFalse(self.p.guard_stats()["guard_online"])

    def test_no_exceptions_during_degradation(self):
        self.worker.answer=lambda s:"教室是[private_phone_1]。"
        self.worker.detect=lambda s:None
        self.assertNotIn("1703",self.p("教室是1703。"))
        self.assertFalse(self.p.verified.entries)

    def test_unverified_qwen_still_pending(self):
        self.worker.answer=lambda s:"擅自篡改后的正文"
        with self.assertRaises(Unavailable):
            self.p("所有同学明天上午十点参加讨论。")
        self.assertFalse(self.p.verified.entries)
        self.worker.answer=Mock(side_effect=Unavailable("model"))
        with self.assertRaises(Unavailable):
            self.p("明天下午开会。")
        self.assertFalse(self.p.verified.entries)

    def test_repeat_edit_and_ttl(self):
        source="会议室是1806。"
        with patch.object(rules.time,"monotonic",return_value=10):
            self.assertEqual(self.p(source),self.p(source))
            self.p("会议室是1807。")
        self.assertEqual(self.worker.calls,2)
        self.assertNotIn(source,repr(self.p.verified.entries))
        with patch.object(rules.time,"monotonic",return_value=610):
            self.p(source)
        self.assertEqual(self.worker.calls,3)

    def test_change_process_invalidate(self):
        self.p("明天开会。")
        self.worker.proc=Mock()
        self.worker.proc.poll.return_value=None
        self.p("明天开会。")
        self.assertEqual(self.worker.calls,2)
        self.worker.proc.poll.return_value=1
        self.assertFalse(self.p.guard_stats()["guard_online"])
        self.assertIsNone(self.p.verified.recall("明天开会。",self.worker.proc))

    def test_guard_fallback_invalidates(self):
        self.p("资料交齐。")
        self.worker.detect=lambda s:report(device="cpu",ready=False)
        self.p("资料没交齐。")
        self.p("资料交齐。")
        self.assertEqual(self.worker.calls,3)
        self.assertFalse(self.p.guard_stats()["guard_npu_ready"])
        self.assertTrue(self.p.guard_stats()["guard_online"])

    def test_no_cross_scope_reuse(self):
        privacy=Privacy(self.worker,enhanced=True)
        self.p("资料交齐。")
        privacy("资料交齐。")
        self.assertEqual(self.worker.calls,2)
        self.assertNotEqual(privacy.verified.salt,self.p.verified.salt)
        privacy.close()
        self.assertFalse(privacy.verified.entries)

    def test_bound(self):
        for i in range(134):
            self.p("课程材料第"+str(i)+"份")
        self.assertEqual(len(self.p.verified.entries),128)

    def test_link_and_file_mapping(self):
        self.worker.detect=lambda s:report([[s.index("小江"),s.index("小江")+2,"private_person",.99]])
        for s in ("[文件] 小江课件.pdf","[链接]资料:小江\n请查收。"):
            self.assertNotIn("小江",self.p(s))

    def test_bad_guard_device_retries_cpu_and_stays_cpu(self):
        guard=v14_guard.Guard.__new__(v14_guard.Guard)
        guard.npu=SimpleNamespace(size=128,predict=Mock(side_effect=RuntimeError()))
        guard.cpu=SimpleNamespace(predict=Mock(return_value="verified"))
        ids=list(range(40))
        for _ in range(2):
            self.assertEqual(guard.window(ids),("verified","cpu"))
        self.assertIsNone(guard.npu)
        self.assertEqual(guard.cpu.predict.call_count,2)

    def test_missing_weight_is_not_accepted(self):
        with self.assertRaises(ValueError):
            v14_guard.verify(Path(__file__).parent/"absent-guard")

    def test_paired_protocol_rejects_missing_guard(self):
        fake=Mock(stdin=io.BytesIO(),stdout=io.BytesIO(json.dumps(
            dict(device="NPU.0",chunks=[[2,"收到"]])).encode()+b"\n"))
        fake.poll.return_value=None
        w=LocalWorker()
        with patch.object(subprocess,"CREATE_NO_WINDOW",0,create=True),patch.object(subprocess,"Popen",return_value=fake):
            with self.assertRaises(Unavailable):
                w("收到",guard="收到")
        self.assertIsNone(w.proc)
        fake.terminate.assert_called_once_with()
