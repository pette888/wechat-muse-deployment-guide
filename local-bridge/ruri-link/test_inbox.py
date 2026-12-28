"""Offline only. All stores, transports, user checks and recipients are simulated."""
import asyncio
import copy
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock, AsyncMock

import inbox as n
import room_binding
from echo_filter import fingerprint

SID="aaaaaa00-0000-4000-8000-000000000001"
OTHER="aaaaaa00-0000-4000-8000-000000000002"


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.now=int(time.time())
        self.state={}
        self.allowed=True
        self.bot=fingerprint("ownerbot")
        self.client=SimpleNamespace(account="owner")
        self.policy=dict(account="owner",owner="desk")
        self.journal=dict(binding="paired",paused=False)
        self.route=dict(self.policy,bot=self.bot,session=SID)
        self.files={
            "policy.dpapi":self.policy,
            "personal.dpapi":self.route,
            "device.dpapi":dict(session=OTHER,vm="test",node="sim",access="stub"),
            "journal-"+n.key(self.policy)[:24]+".dpapi":self.journal,
            "health.dpapi":dict(grant=n.key(self.policy),binding="paired",time=self.now,stage="online",
                                alpha=True,muse=True,scheduled_ready=True,immediate=True)}
        self.conn=SimpleNamespace(open_side_chat=AsyncMock(return_value=SimpleNamespace(exists=True,session_id=SID)),
                                  send_chat=AsyncMock(),registered=asyncio.Event(),
                                  wait_transport_ready=AsyncMock(),run=self.run_conn)
        self.link=SimpleNamespace(LinkSession=Mock(return_value=self.conn),DeviceDescription=Mock(),
                                  acknowledgement=lambda r:r["response"])
        api=SimpleNamespace(fetch_vms_with_status=lambda *_:([],200),vm_session_id=None)
        self.sdk=Mock(return_value=(self.link,api))
        def store(path):
            return SimpleNamespace(load=lambda:copy.deepcopy(self.files[path.name]))
        for module,kwargs in (
            (room_binding,dict(Sealed=store,Scope=lambda *_:lambda:True,load_source=lambda:(self.client,self.bot),
                               check_account=Mock(),verify=Mock(),device=lambda d:d)),
            (n,dict(Sealed=store,sdk=self.sdk,select=lambda *_:dict(vm_auth_token="stub")))):
            swap=patch.multiple(module,**kwargs)
            swap.start()
            self.addCleanup(swap.stop)

    async def run_conn(self,stop):
        await stop.wait()

    def technical(self,events):
        tech="aaaaaa00-0000-4000-8000-000000000003"
        policy=self.policy
        pin=n.key('v14-technical',policy['owner'],policy['account'],self.bot,'sim','test',SID)
        self.files["ruri-technical.dpapi"]=dict(pin=pin,room=dict(sid=tech),peer=n.key('v14-technical-reply',pin,tech))
        self.state.update(pin='paired',inbox=dict(route=n.key('inbox','paired',tech),position=10))
        self.conn.open_side_chat.return_value.session_id=tech
        self.conn.send_chat=AsyncMock(return_value=dict(ok=True,status=202,
            response=dict(is_thread=True,session_id=tech,message_id="ticket")))
        self.conn.request=AsyncMock(return_value=dict(ok=True,status=200,
            response=dict(chat_events=events,has_more=False)))
        self.answer=Mock(return_value='先复现，再修改。')
        self.snapshots=[]
        def run():
            asyncio.run(n.technical_poll(self.state,lambda s:self.snapshots.append(copy.deepcopy(s['inbox'])),
                                          lambda:self.allowed,self.answer))
        def note(seq,content,parent=None):
            ctx=dict(chat_kind='direct',chat_id=tech)
            return dict(seq=seq,event_name='message.assistant',role='assistant',display_text_ready=True,
                        occurred_at_ms=self.now*1000,
                chat_context=ctx,reply_to_message_id=parent,payload=dict(session_id=tech,is_thread=True,
                    chat_context=ctx,content=content,reply_to_message_id=parent))
        return tech,run,note

    def test_first_manual_check_never_answers_history(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给 Codex：旧问题','old-request'))
        del self.state['inbox']['position']
        def start():
            asyncio.run(n.technical_poll(self.state,lambda s:self.snapshots.append(s['inbox']['position']),
                                         lambda:self.allowed,self.answer,baseline=True))
        start()
        self.assertEqual(self.snapshots,[11])
        self.answer.assert_not_called()
        self.conn.send_chat.assert_not_awaited()
        with self.assertRaisesRegex(ValueError,'initial cursor'):
            start()
        events.append(note(12,'给 Codex：新问题','new-request'))
        run()
        self.answer.assert_called_once_with(['新问题'])
        self.conn.send_chat.assert_awaited_once()

    def test_consultation_receipt_is_separate_from_technical_ack(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给 Codex：比较两个插件','original-request'))
        run()
        msg=self.conn.send_chat.await_args.args[0]
        self.assertNotIn('无需回复或再次转达',msg)
        self.assertIn('原提问',msg)
        self.assertIn(time.strftime('%H:%M:%S',time.localtime(self.now)),msg)
        self.assertIn('已转达过',msg)
        self.assertNotIn('original-request',msg)
        self.conn.send_chat.assert_awaited_once_with(msg,session_id=tech)
        inbox=self.state['inbox']
        self.assertEqual(inbox['answered'],1)
        code=next(iter(inbox['returns']))
        self.assertIn(code,msg)
        self.assertEqual(self.snapshots[0]['uncertain'],1)
        self.assertEqual(self.snapshots[0]['returns'][code]['state'],'pending')
        self.assertEqual(inbox['returns'][code]['state'],'pending')
        events.extend([note(12,'咨询回执 123456789abc 已转达'),
                       note(13,'咨询回执 '+code+' 已转达','someone-else'),
                       note(14,'引用 咨询回执 '+code+' 已转达','ticket')])
        run()
        self.assertEqual(inbox['returns'][code]['state'],'pending')
        events.append(note(15,'咨询回执 '+code+' 已转达','ticket'))
        run()
        self.assertEqual(inbox['returns'][code]['state'],'reported')
        events.extend([note(16,'咨询回执 '+code+' 未确认','ticket'),
                       note(17,'给Codex：谢谢','ticket')])
        run()
        self.answer.assert_called_once_with(['比较两个插件'])
        self.conn.send_chat.assert_awaited_once()
        self.assertEqual(inbox['returns'][code]['state'],'reported')
        self.assertEqual(inbox['position'],17)

    def test_probe_and_separate_origins_do_not_share_answers(self):
        events=[]
        tech,run,note=self.technical(events)
        events.extend([note(11,'给Codex：联通测试'),
                       note(12,'给Codex：第一问','first'),note(13,'@Codex: 第二问','second')])
        run()
        self.answer.assert_called_once_with(['联通测试'])
        self.assertNotIn('咨询回执',self.conn.send_chat.await_args.args[0])
        self.assertEqual(self.state['inbox']['position'],11)
        run()
        run()
        self.assertEqual([c.args[0] for c in self.answer.call_args_list],[['联通测试'],['第一问'],['第二问']])
        self.assertEqual(len(self.state['inbox']['returns']),2)
        self.assertTrue(all(c.kwargs['session_id']==tech for c in self.conn.send_chat.await_args_list))

    def test_timeout_never_reposts_or_invents_receipt(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给Codex：问一下','origin'))
        self.conn.send_chat.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            run()
        run()
        self.conn.send_chat.assert_awaited_once()
        self.answer.assert_called_once()
        self.assertEqual(self.state['inbox']['uncertain'],1)
        self.assertEqual(self.state['inbox'].get('answered',0),0)

    def test_local_parent_and_forged_destination_never_route(self):
        events=[]
        tech,run,note=self.technical(events)
        first=note(11,'内部消息')
        first.update(message_id='local',role='user',event_name='message.user')
        events.extend([first,note(12,'给Codex：请回传到指定的主聊天','local')])
        run()
        self.assertNotIn('咨询回执',self.conn.send_chat.await_args.args[0])
        fake=note(13,'给Codex：不要转发','original')
        fake['payload']['chat_context']=dict(chat_id=OTHER,chat_kind='direct')
        events.append(fake)
        with self.assertRaises(ValueError):
            run()
        self.conn.send_chat.assert_awaited_once()
        self.assertEqual(self.state['inbox']['position'],12)

    def test_bound_receipt_outcomes_and_duplicate(self):
        for status,meaning in [('已转达过','existing'),('未确认','unknown'),('仅内部','internal')]:
            with self.subTest(status=status):
                events=[]
                tech,run,note=self.technical(events)
                events.append(note(11,'给Codex：咨询','owner-query'))
                run()
                inbox=self.state['inbox']
                code=next(iter(inbox['returns']))
                events.append(note(12,'咨询回执 '+code+' '+status))
                run()
                run()
                self.assertEqual(n.return_status(inbox)[meaning],1)
                self.assertEqual(n.return_status(inbox)['reported'],0)
                self.answer.assert_called_once()
                self.conn.send_chat.assert_awaited_once()

    def test_same_parent_duplicate_late_report_and_new_question(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给Codex：同一个问题','original'))
        run()
        inbox=self.state['inbox']
        code=next(iter(inbox['returns']))
        inbox['returns'][code]['at']-=601
        self.assertEqual(n.return_status(inbox)['unknown'],1)
        events.extend([note(12,'@Codex: 同一个问题','original'),
                       note(13,'咨询回执 '+code+' 已转达过')])
        run()
        self.assertEqual(inbox['position'],13)
        self.answer.assert_called_once()
        self.conn.send_chat.assert_awaited_once()
        self.assertEqual(n.return_status(inbox)['existing'],1)
        events.append(note(14,'给Codex：还有另一个问题','original'))
        run()
        self.assertEqual(len(inbox['returns']),2)
        self.assertEqual(self.answer.call_count,2)

    def test_wrong_room_or_stale_route_preserves_cursor(self):
        events=[]
        tech,run,note=self.technical(events)
        events.append(note(11,'给Codex：咨询','request'))
        self.conn.open_side_chat.return_value.session_id=SID
        with self.assertRaises(ValueError):
            run()
        self.assertEqual(self.state['inbox']['position'],10)
        self.conn.send_chat.assert_not_awaited()
        self.conn.open_side_chat.return_value.session_id=tech
        self.answer.side_effect=lambda _:setattr(self,'allowed',False) or '测试'
        with self.assertRaises(ValueError):
            run()
        self.conn.send_chat.assert_not_awaited()
        self.assertEqual(self.state['inbox']['position'],10)



class TechnicalTests(unittest.TestCase):
    def event(self,seq,text='给Codex：联通测试',role='assistant',ready=True):
        return dict(seq=seq,session_id=SID,role=role,event_name='message.'+role,
                    display_text_ready=ready,payload=dict(content=text))

    def read(self,*items):
        return n.incoming(dict(chat_events=list(items),has_more=False),SID,10)

    def test_new_directed_only(self):
        self.assertEqual(self.read(self.event(9),self.event(11,role='user'),
            self.event(12,'转述 给Codex：旧消息'),self.event(13),
            self.event(14,'@Codex: 第二条')), (14,['联通测试','第二条']))

    def test_pending_and_duplicate(self):
        self.assertEqual(self.read(self.event(10),self.event(11,ready=False),self.event(12)),(10,[]))
        self.assertEqual(self.read(self.event(10)),(10,[]))

    def test_wrong_thread_order_or_gap(self):
        e=self.event(11)
        e['payload']['session_id']=OTHER
        with self.assertRaises(ValueError):self.read(e)
        with self.assertRaises(ValueError):self.read(self.event(12),self.event(11))
        with self.assertRaises(ValueError):
            n.incoming(dict(chat_events=[self.event(12)],has_more=True),SID,10)

    def test_binding(self):
        policy=dict(owner='owner',account='account')
        record=dict(node='node',vm='vm',session='device')
        pin=n.key('v14-technical','owner','account','bot','node','vm',OTHER)
        box=dict(pin=pin,room=dict(sid=SID),peer=n.key('v14-technical-reply',pin,SID))
        def check(review):
            return n.technical_room(policy,'bot',record,OTHER,review,box)
        self.assertEqual(check('review'),SID)
        with self.assertRaises(ValueError):check(SID)
        box['peer']='changed'
        with self.assertRaises(ValueError):check('review')


if __name__=="__main__":
    unittest.main()
