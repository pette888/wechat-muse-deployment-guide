import json,unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import channel as ch


class Probe(unittest.TestCase):
    def test_technical_side_chat_cannot_request_device_mail(self):
        basic=dict(op=ch.ASK,test='logic')
        for test in ('mailbox','mail_result'):
            obj=dict(op=ch.ASK,test=test)
            for invalid in (obj,[basic,obj],dict(obj,receipt='a'*32),dict(obj,nonce='b'*16),dict(obj,question='x')):
                with self.assertRaises(ch.Blocked):ch.parse(json.dumps(invalid))
            with self.assertRaises(ch.Blocked):ch.prompt(dict(channel='tag'),obj,'a'*16)

    def test_fixed_simulation_and_every_builtin_are_text_only(self):
        state=dict(channel='c'*16,marker='a'*10)
        for cmd in [dict(op=ch.ASK,test=k) for k in ch.TESTS|{'welcome'}]+[dict(op=ch.ASK,question='示例')]:
            text=ch.prompt(state,cmd,'a'*16)
            for phrase in ('纯文本模拟','不调用工具或设备','不读取真实数据','不改设置或记忆','不向本旁聊以外发送'):
                self.assertIn(phrase,text)
            for term in ('alpha.codex','alpha.review','action=post','action=read'):
                self.assertNotIn(term,text)
        simulation=dict(op=ch.ASK,test='simulation')
        self.assertEqual(ch.parse(json.dumps(simulation)),[simulation])
        for field in ('question','event','topic','symptom','args','receipt'):
            with self.assertRaises(ch.Blocked):ch.parse(json.dumps(dict(simulation,**{field:'x'})))
        text=ch.prompt(state,simulation,'a'*16)
        self.assertEqual(text.count('R1 '+'a'*16),1)
        for code in '甲乙丙丁戊己庚辛壬癸':self.assertEqual(text.count('\n'+code+' '),1)


if __name__=='__main__':unittest.main()
